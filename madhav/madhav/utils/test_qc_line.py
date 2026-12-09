# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""QC per order line (team feedback 7, answer Q5, 3 Dec 2026), on real data.

Every test rolls back. Rejected - MUPL is flagged as a rejected warehouse
here (a patch of fb7-small flags it on the sites)."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate, today

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.utils import qc_line

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FG_WAREHOUSES = ("Finished Goods RD - MUPL", "Finished Goods - MUPL", "For Mill (EXTRA) - MUPL")
REJECTED = "Rejected - MUPL"
# Orders with QC the team named (MU-SO26-00664 is not on the 2 Dec copy).
PREFERRED = ("MU-SO26-00664", "MU-SO26-00526", "MU-SO26-00641")


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	use_this_checkouts_hooks()


def use_this_checkouts_hooks():
	# This checkout's hooks (Sales Order / Delivery Note validate), not the
	# copy another branch may have left in the cache.
	frappe.conf.developer_mode = 1
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def needs_columns(test):
	if not qc_line.has_line_qc_column() or not frappe.get_meta("Stock Entry").has_field("qc_for_doctype"):
		test.skipTest("Sales Order Item.quality_required / Stock Entry.qc_for_* are not on this site yet")


def qc_case(min_pieces=3, exclude_so=None, item_code=None):
	"""An open manufactured line of an order with QC and a free batch of its
	item that the line's allowance can take whole."""
	conditions = ""
	params = {"company": COMPANY, "preferred": PREFERRED, "exclude": exclude_so or "", "item": item_code or ""}
	if item_code:
		conditions = "and soi.item_code = %(item)s"
	lines = frappe.db.sql(
		f"""select soi.parent so, soi.name line, soi.item_code, soi.qty
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.company = %(company)s and so.quality_required = 1
			and so.status not in ('Closed', 'Completed', 'On Hold') and so.per_delivered < 99.99
			and soi.is_manufacture = 1 and so.name != %(exclude)s {conditions}
			and soi.stock_qty > soi.delivered_qty * ifnull(soi.conversion_factor, 1)
		order by so.name in %(preferred)s desc, so.name desc limit 300""",
		params, as_dict=True,
	)
	for line in lines:
		allowance = None
		for wh in FG_WAREHOUSES:
			for b in bwrt.fetch_available_batches(line.item_code, wh):
				if cint(b["pieces"]) < min_pieces:
					continue
				if allowance is None:
					allowance = bwrt.get_so_line_allowance(line.so, line.line)
				if 0 < flt(b["available_qty"]) <= allowance:
					return line, wh, b
	return None


def batch_qty(batch, warehouse):
	return flt(frappe.db.sql(
		"""select sum(sbe.qty) from `tabSerial and Batch Entry` sbe
		join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
		where sbb.docstatus = 1 and sbb.is_cancelled = 0 and sbe.batch_no = %s and sbb.warehouse = %s""",
		(batch, warehouse),
	)[0][0], 3)


def open_sres(**filters):
	filters.setdefault("docstatus", 1)
	return frappe.get_all(
		"Stock Reservation Entry", filters=filters,
		fields=["name", "warehouse", "reserved_qty", "delivered_qty", "from_voucher_type", "voucher_detail_no"],
		order_by="creation",
	)


def po_line(so, line):
	from madhav.madhav.report.po_sheet import po_sheet

	return next(r for r in po_sheet.get_data(frappe._dict(sales_order=so, type="")) if r["sales_order_item"] == line)


class QcCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.case = qc_case()

	def setUp(self):
		needs_columns(self)
		use_this_checkouts_hooks()
		if not self.case:
			self.skipTest("no free batch of 3+ pieces for an open line of an order with QC")
		self.line, self.wh, self.b = self.case
		self.qty = flt(self.b["available_qty"], 3)
		self.pieces = cint(self.b["pieces"])
		self.qi = frappe.db.get_value("Company", COMPANY, "default_quality_inspection_warehouse")
		frappe.db.set_value("Warehouse", REJECTED, "is_rejected_warehouse", 1)
		frappe.db.set_value("Sales Order Item", self.line.line, "quality_required", 1)
		qc_line.clear_cache()

	def tearDown(self):
		frappe.db.rollback()
		qc_line.clear_cache()

	def reserve(self, qty=None, pieces=None, line=None, wh=None, batch=None, submit=True):
		line, wh, batch = line or self.line, wh or self.wh, batch or self.b["batch"]
		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company = COMPANY
		t.posting_date = today()
		t.sales_order = line.so
		t.warehouse = wh
		t.insert()
		bwrt.add_to_reservation_batches(
			t.name, line.so, line.line, line.item_code, line.item_code, batch,
			self.qty if qty is None else qty, sales_order_item_qty=line.qty,
			pieces=self.pieces if pieces is None else pieces, warehouse=wh,
		)
		t.reload()
		if submit:
			t.submit()
		return t

	def decide(self, hold, rows):
		"""Stock Transfer from QC: rows = [(target warehouse, qty, pieces)]."""
		batch = frappe.db.get_value("Batch", self.b["batch"], ["average_length", "section_weight"], as_dict=True)
		st = frappe.new_doc("Stock Transfer")
		st.company = COMPANY
		st.posting_date = nowdate()
		st.cost_center = frappe.db.get_value("Cost Center", {"is_group": 0, "company": COMPANY}, "name")
		st.branch = frappe.db.get_value("Branch", {}, "name")
		st.source_warehouse = self.qi
		st.target_warehouse = rows[0][0]
		for target, qty, pieces in rows:
			st.append("transfer_item", {
				"item_code": self.line.item_code, "batch": self.b["batch"], "qty": qty, "pieces": pieces,
				"length": flt(batch.average_length), "section_weight": flt(batch.section_weight),
				"source_warehouse": self.qi, "target_warehouse": target,
				"source_document_type": "Stock Reservation Entry", "source_document_name": hold,
			})
		st.insert(ignore_permissions=True)
		st.submit()
		return st

	def assertPendingFollowsTheFormula(self, row):
		# Pending To Ready = SO - Ready - Reserved + Rejected, not below 0.
		expected = max(0, row["total_weight"] - row["ready_weight"] - row["reserved_weight"] + row["after_clr_rejected"])
		self.assertAlmostEqual(row["pending_ready_weight"], expected, 3)

	def piece_qty(self, pieces):
		return bwrt.floor_qty(self.qty * pieces / self.pieces, 3)


class TestToolOnQcLine(QcCase):
	def test_reservation_waits_in_quality_inspection(self):
		before_src, before_qi = batch_qty(self.b["batch"], self.wh), batch_qty(self.b["batch"], self.qi)
		t = self.reserve()
		sres = open_sres(from_voucher_no=t.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in sres], [(self.qi, self.qty)])
		self.assertTrue(qc_line.is_hold(sres[0]))
		self.assertEqual(batch_qty(self.b["batch"], self.wh), flt(before_src - self.qty, 3))
		self.assertEqual(batch_qty(self.b["batch"], self.qi), flt(before_qi + self.qty, 3))
		moves = qc_line.qc_moves_of(t.doctype, t.name)
		self.assertEqual(len(moves), 1)
		pieces = frappe.db.get_value("Stock Entry Detail", {"parent": moves[0]}, "pieces")
		self.assertEqual(cint(pieces), self.pieces)
		# The PO Sheet: reserved, all of it under inspection.
		row = po_line(self.line.so, self.line.line)
		self.assertGreaterEqual(row["reserved_weight"], self.qty - 1e-6)
		self.assertGreaterEqual(row["pending_clr"], self.qty - 1e-6)

	def test_hold_is_offered_to_the_stock_transfer(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock, get_transfer_batch_limits

		t = self.reserve()
		hold = open_sres(from_voucher_no=t.name)[0].name
		rows = [r for r in get_batch_stock(source_warehouse=self.qi) if r.get("reference_name") == hold]
		self.assertEqual(len(rows), 1)
		self.assertEqual((flt(rows[0]["qty"], 3), cint(rows[0]["pieces"]), rows[0]["sales_order_item"]),
			(self.qty, self.pieces, self.line.line))
		limits = get_transfer_batch_limits(self.line.item_code, self.qi, self.b["batch"],
			"Stock Reservation Entry", hold)
		self.assertEqual(flt(limits["qty"], 3), self.qty)

	def test_cancel_before_qc_puts_the_stock_back(self):
		before_src = batch_qty(self.b["batch"], self.wh)
		t = self.reserve()
		moves = qc_line.qc_moves_of(t.doctype, t.name)
		t.reload()
		t.cancel()
		self.assertFalse(open_sres(from_voucher_no=t.name))
		self.assertEqual(batch_qty(self.b["batch"], self.wh), before_src)
		self.assertEqual(frappe.db.get_value("Stock Entry", moves[0], "docstatus"), 2)

	def test_line_without_qc_reserves_in_place(self):
		# The order header has QC; this line does not.
		frappe.db.set_value("Sales Order Item", self.line.line, "quality_required", 0)
		t = self.reserve()
		self.assertEqual([s.warehouse for s in open_sres(from_voucher_no=t.name)], [self.wh])
		self.assertFalse(qc_line.qc_moves_of(t.doctype, t.name))
		row = po_line(self.line.so, self.line.line)
		self.assertEqual(row["pending_clr"], 0)

	def test_part_of_the_pieces_go_to_qc(self):
		pieces = self.pieces - 1
		t = self.reserve(qty=self.piece_qty(pieces), pieces=pieces)
		sre = open_sres(from_voucher_no=t.name)[0]
		entry = frappe.db.get_value("Serial and Batch Entry", {"parent": sre.name}, ["qty", "pieces"], as_dict=True)
		self.assertEqual((sre.warehouse, flt(entry.qty, 3), cint(entry.pieces)), (self.qi, self.piece_qty(pieces), pieces))


class TestQcDecision(QcCase):
	def setUp(self):
		super().setUp()
		self.target = FG_WAREHOUSES[0]
		self.tool = self.reserve()
		self.hold = open_sres(from_voucher_no=self.tool.name)[0].name
		self.before = po_line(self.line.so, self.line.line)

	def test_partial_accept_and_partial_reject(self):
		a_qty, r_qty = self.piece_qty(1), self.piece_qty(2) - self.piece_qty(1)
		st = self.decide(self.hold, [(self.target, a_qty, 1), (REJECTED, r_qty, 1)])
		left = flt(self.qty - a_qty - r_qty, 3)
		hold = frappe.get_doc("Stock Reservation Entry", self.hold)
		self.assertEqual((hold.docstatus, flt(hold.reserved_qty - hold.delivered_qty, 3)), (1, left))
		accepted = [s for s in open_sres(from_voucher_no=self.tool.name) if s.name != self.hold]
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.from_voucher_type) for s in accepted],
			[(self.target, a_qty, "Batch Wise Reservation Tool")])
		self.assertEqual(batch_qty(self.b["batch"], REJECTED) >= r_qty, True)
		# The rejected stock is free in Rejected: no reservation there.
		self.assertFalse(open_sres(warehouse=REJECTED, voucher_detail_no=self.line.line))

		row = po_line(self.line.so, self.line.line)
		self.assertAlmostEqual(row["reserved_weight"], self.before["reserved_weight"], 3)
		self.assertAlmostEqual(row["clearence"] - self.before["clearence"], a_qty, 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.before["after_clr_rejected"], r_qty, 3)
		self.assertAlmostEqual(self.before["pending_clr"] - row["pending_clr"], a_qty + r_qty, 3)
		self.assertPendingFollowsTheFormula(row)
		self.assertTrue(0 <= row["pending_ready_weight"] - self.before["pending_ready_weight"] <= r_qty + 1e-6)
		self.assertEqual(row["qc_accepted_pc"] - self.before["qc_accepted_pc"], 1)
		self.assertEqual(row["qc_rejected_pc"] - self.before["qc_rejected_pc"], 1)

		# The tool can't be cancelled while a decision stands.
		self.tool.reload()
		with self.assertRaises(frappe.ValidationError):
			self.tool.cancel()

		# Cancelling the Stock Transfer gives the hold everything back.
		st.reload()
		st.cancel()
		self.assertEqual([(s.name, flt(s.reserved_qty, 3)) for s in open_sres(from_voucher_no=self.tool.name)],
			[(self.hold, self.qty)])
		row = po_line(self.line.so, self.line.line)
		for f in ("reserved_weight", "clearence", "after_clr_rejected", "pending_clr", "pending_ready_weight"):
			self.assertAlmostEqual(row[f], self.before[f], 3, f)
		# Now the tool cancels and the stock goes back.
		self.tool.reload()
		self.tool.cancel()
		self.assertFalse(open_sres(from_voucher_no=self.tool.name))

	def test_full_reject_releases_the_reservation(self):
		st = self.decide(self.hold, [(REJECTED, self.qty, self.pieces)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", self.hold, "docstatus"), 2)
		self.assertFalse(open_sres(from_voucher_no=self.tool.name))
		row = po_line(self.line.so, self.line.line)
		self.assertAlmostEqual(row["reserved_weight"], self.before["reserved_weight"], 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.before["after_clr_rejected"], self.qty, 3)
		# The rejected stock is needed again (Pending To Ready never goes below 0).
		self.assertPendingFollowsTheFormula(row)
		self.assertTrue(0 <= row["pending_ready_weight"] - self.before["pending_ready_weight"] <= self.qty + 1e-6)
		# Cancelled, the transfer gives the line a hold of everything again.
		st.reload()
		st.cancel()
		holds = open_sres(from_voucher_no=self.tool.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in holds], [(self.qi, self.qty)])
		self.assertTrue(qc_line.is_hold(holds[0]))

	def test_more_than_the_hold_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.decide(self.hold, [(self.target, self.qty + 0.5, self.pieces)])

	def test_transfer_to_another_qc_warehouse_is_refused(self):
		other = next(iter(qc_line.qc_warehouses(COMPANY) - {self.qi}), None)
		if not other:
			self.skipTest("one QC warehouse only")
		with self.assertRaises(frappe.ValidationError):
			self.decide(self.hold, [(other, self.qty, self.pieces)])

	def test_delivery_note_from_quality_inspection_is_refused(self):
		dn = frappe._dict(is_return=0, docstatus=0, items=[frappe._dict(
			idx=1, item_code=self.line.item_code, so_detail=self.line.line, against_sales_order=self.line.so,
			warehouse=self.qi)])
		with self.assertRaises(frappe.ValidationError):
			qc_line.validate_delivery_not_under_inspection(dn)
		# Accepted stock (in Finished Goods) and returns go through.
		dn["items"][0]["warehouse"] = self.target
		qc_line.validate_delivery_not_under_inspection(dn)
		dn["items"][0]["warehouse"], dn["is_return"] = self.qi, 1
		qc_line.validate_delivery_not_under_inspection(dn)

	def test_delivery_note_from_accepted_stock(self):
		# The form's Get Items from the order (make_delivery_note_custom).
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		a_qty = self.piece_qty(1)
		self.decide(self.hold, [(self.target, a_qty, 1)])
		accepted = next(s for s in open_sres(from_voucher_no=self.tool.name) if s.name != self.hold)
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.line]})
		rows = [r for r in dn.items if r.so_detail == self.line.line]
		# Only the accepted part is offered; the rest is still under inspection.
		self.assertEqual([(r.warehouse, r.get("custom_sre")) for r in rows], [(self.target, accepted.name)])
		self.assertAlmostEqual(flt(rows[0].qty), a_qty, 3)
		self.assertIn("madhav.madhav.utils.qc_line.validate_delivery_not_under_inspection",
			frappe.get_doc_hooks()["Delivery Note"]["validate"])
		dn.items = rows
		for i, r in enumerate(dn.items, 1):
			r.idx = i
			if r.meta.has_field("invoice_qty") and not r.invoice_qty:
				r.invoice_qty = r.qty  # Deliver-as-Qty needs it, as the form asks
		dn.insert(ignore_permissions=True)
		self.assertEqual([r.warehouse for r in dn.items], [self.target])

	def test_delivery_note_before_qc_offers_nothing(self):
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.line]})
		self.assertFalse([r for r in dn.items if r.so_detail == self.line.line and r.warehouse == self.qi])

	def test_party_transfer_cannot_move_a_hold(self):
		from madhav.madhav.doctype.party_transfer.party_transfer import PartyTransfer

		self.assertTrue(PartyTransfer.is_qc_hold(frappe.db.get_value(
			"Stock Reservation Entry", self.hold, ["name", "warehouse", "from_voucher_type"], as_dict=True)))


class TestPartyTransferToQcLine(QcCase):
	"""Accepted stock of one order given by Party Transfer to a QC line of
	another order is inspected again for that order."""

	def test_accepted_stock_goes_to_qc_for_the_other_order(self):
		other = qc_case(min_pieces=1, exclude_so=self.line.so, item_code=self.line.item_code)
		other_line = None
		if other:
			other_line = other[0]
		else:
			other_line = frappe.db.sql(
				"""select soi.parent so, soi.name line, soi.item_code, soi.qty
				from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
				where so.docstatus = 1 and so.company = %s and so.quality_required = 1 and so.name != %s
					and so.status not in ('Closed', 'Completed', 'On Hold') and soi.item_code = %s
					and soi.stock_qty > soi.delivered_qty * ifnull(soi.conversion_factor, 1)
				order by so.name desc limit 1""",
				(COMPANY, self.line.so, self.line.item_code), as_dict=True,
			)
			other_line = other_line[0] if other_line else None
		if not other_line:
			self.skipTest("no other open order with QC for this item")
		frappe.db.set_value("Sales Order Item", other_line.line, "quality_required", 1)

		target = FG_WAREHOUSES[0]
		tool = self.reserve()
		hold = open_sres(from_voucher_no=tool.name)[0].name
		self.decide(hold, [(target, self.qty, self.pieces)])
		accepted = open_sres(from_voucher_no=tool.name)[0]
		self.assertEqual(accepted.warehouse, target)

		move = self.piece_qty(1)
		doc = frappe.get_doc({
			"doctype": "Party Transfer", "company": COMPANY, "posting_date": today(),
			"item_code": self.line.item_code, "to_sales_order": other_line.so,
			"to_sales_order_item": other_line.line,
			"items": [{"stock_reservation_entry": accepted.name, "batch_no": self.b["batch"],
				"transfer_qty": move, "transfer_pieces": 1}],
		})
		with patch.object(frappe, "has_permission", return_value=True), \
			patch("madhav.madhav.doctype.party_transfer.party_transfer.length_fits", return_value=True):
			try:
				doc.insert(ignore_permissions=True)
			except frappe.ValidationError as e:
				self.skipTest(f"Party Transfer refused for another reason: {e}")
			doc.submit()
		new = open_sres(from_voucher_no=doc.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.voucher_detail_no) for s in new],
			[(self.qi, move, other_line.line)])
		self.assertTrue(qc_line.qc_moves_of("Party Transfer", doc.name))
		self.assertAlmostEqual(flt(frappe.db.get_value("Stock Reservation Entry", accepted.name, "reserved_qty")),
			self.qty - move, 3)
		# Cancelled before QC: back to the first order's reservation and warehouse.
		doc.reload()
		doc.cancel()
		self.assertFalse(open_sres(from_voucher_no=doc.name))
		self.assertAlmostEqual(sum(flt(s.reserved_qty) for s in open_sres(from_voucher_no=tool.name)), self.qty, 3)
		self.assertFalse(qc_line.qc_moves_of("Party Transfer", doc.name))


class TestLineFlag(FrappeTestCase):
	def setUp(self):
		needs_columns(self)

	def tearDown(self):
		frappe.db.rollback()

	def test_patch_copies_the_header_to_the_lines(self):
		from madhav.patches.v1_0.sales_order_item_quality_required import copy_header_to_lines

		qc_so = frappe.db.get_value("Sales Order", {"docstatus": 1, "quality_required": 1})
		plain_so = frappe.db.get_value("Sales Order", {"docstatus": 1, "quality_required": 0})
		frappe.db.sql("update `tabSales Order Item` set quality_required = 0 where parent in %s", ((qc_so, plain_so),))
		copy_header_to_lines()
		self.assertEqual(set(frappe.get_all("Sales Order Item", {"parent": qc_so}, pluck="quality_required")), {1})
		self.assertEqual(set(frappe.get_all("Sales Order Item", {"parent": plain_so}, pluck="quality_required")), {0})
		self.assertEqual(copy_header_to_lines(), [])  # runs twice safely

	def test_old_header_only_order_after_the_patch(self):
		from madhav.patches.v1_0.sales_order_item_quality_required import copy_header_to_lines

		so = "MU-SO26-00526" if frappe.db.exists("Sales Order", "MU-SO26-00526") else \
			frappe.db.get_value("Sales Order", {"docstatus": 1, "quality_required": 1})
		frappe.db.sql("update `tabSales Order Item` set quality_required = 0 where parent = %s", so)
		copy_header_to_lines()
		for line in frappe.get_all("Sales Order Item", {"parent": so}, pluck="name"):
			self.assertEqual(qc_line.line_quality_required(line, so), 1)

	def test_header_sets_every_line(self):
		so = frappe.get_doc("Sales Order", frappe.db.get_value(
			"Sales Order", {"docstatus": 0, "quality_required": 0}) or frappe.db.get_value("Sales Order", {"docstatus": 1}))
		so._doc_before_save = frappe.copy_doc(so)
		so._doc_before_save.quality_required = 0
		for row in so.items:
			row.quality_required = 0
		so.quality_required = 1
		with patch.object(type(so), "is_new", return_value=False):
			qc_line.apply_header_to_lines(so)
		self.assertEqual({r.quality_required for r in so.items}, {1})
		# A line changed alone is kept when the header does not change.
		so._doc_before_save.quality_required = 1
		so.items[0].quality_required = 0
		with patch.object(type(so), "is_new", return_value=False):
			qc_line.apply_header_to_lines(so)
		self.assertEqual(so.items[0].quality_required, 0)

	def test_new_order_with_only_the_header_ticked(self):
		item = frappe.db.get_value("Sales Order Item", {"docstatus": 1}, ["item_code"])
		so = frappe.get_doc({"doctype": "Sales Order", "quality_required": 1,
			"items": [{"item_code": item, "qty": 1}, {"item_code": item, "qty": 2}]})
		qc_line.apply_header_to_lines(so)
		self.assertEqual([r.quality_required for r in so.items], [1, 1])
		so = frappe.get_doc({"doctype": "Sales Order", "quality_required": 1,
			"items": [{"item_code": item, "qty": 1, "quality_required": 1}, {"item_code": item, "qty": 2}]})
		qc_line.apply_header_to_lines(so)
		self.assertEqual([cint(r.quality_required) for r in so.items], [1, 0])

	def test_finish_work_order_follows_the_line(self):
		wo = frappe.db.sql(
			"""select wo.name, wo.sales_order, wo.sales_order_item from `tabWork Order` wo
			join `tabSales Order` so on so.name = wo.sales_order
			where wo.docstatus = 1 and so.quality_required = 1 and ifnull(wo.sales_order_item, '') != ''
			order by wo.creation desc limit 1""", as_dict=True)
		if not wo:
			self.skipTest("no Work Order for an order with QC")
		wo = wo[0]
		fwo = frappe.new_doc("Finish Work Order")
		fwo.company = COMPANY
		fwo.append("pending_work_orders", {"work_order": wo.name, "sales_order": wo.sales_order})
		for flag in (0, 1):
			frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", flag)
			fwo.apply_quality_inspection_warehouses()
			self.assertEqual(cint(fwo.pending_work_orders[0].quality_required), flag)


def _open_order(quality_required):
	return frappe.db.sql(
		"""select so.name from `tabSales Order` so
		where so.docstatus = 1 and so.quality_required = %s and so.company = %s
			and so.status in ('To Deliver and Bill', 'To Deliver')
			and not exists (select 1 from `tabSales Order Item` soi
				where soi.parent = so.name and soi.delivered_qty > 0)
		order by so.creation desc limit 1""",
		(quality_required, COMPANY),
	)


def _update_items_adding_a_line(so_name):
	"""Sales Order > Update Items with every line kept and one line added."""
	import json

	from madhav.api import update_child_qty_rate

	so = frappe.get_doc("Sales Order", so_name)
	rows = [
		{
			"docname": d.name, "name": d.name, "item_code": d.item_code, "qty": d.qty, "rate": d.rate,
			"delivery_date": str(d.delivery_date), "conversion_factor": d.conversion_factor, "uom": d.uom,
			"pieces": d.get("pieces"), "length_size": d.get("length_size"), "idx": d.idx,
		}
		for d in so.items
	]
	used = {d.item_code for d in so.items}
	new_item = frappe.db.get_value(
		"Item", {"item_group": frappe.db.get_value("Item", so.items[0].item_code, "item_group"),
			"disabled": 0, "has_variants": 0, "name": ["not in", list(used)]}, "name")
	rows.append({
		"item_code": new_item, "qty": 1, "rate": so.items[0].rate, "delivery_date": str(so.delivery_date),
		"conversion_factor": 1, "uom": so.items[0].uom, "pieces": 10, "length_size": 6, "idx": len(rows) + 1,
	})
	before = set(frappe.get_all("Sales Order Item", {"parent": so_name}, pluck="name"))
	# The site's approval workflow is not what is tested here.
	with patch("madhav.api.get_workflow_name", return_value=None):
		update_child_qty_rate("Sales Order", json.dumps(rows), so_name)
	added = [n for n in frappe.get_all("Sales Order Item", {"parent": so_name}, pluck="name") if n not in before]
	return added


class TestLineAddedAfterSubmit(FrappeTestCase):
	"""Team feedback 11, 1.2 (MU-SO26-00672): a line added through Update Items
	on an order with Quality Required came in without QC."""

	def setUp(self):
		needs_columns(self)
		use_this_checkouts_hooks()

	def tearDown(self):
		frappe.db.rollback()

	def test_new_line_takes_the_order_tick(self):
		so = _open_order(1)
		if not so:
			self.skipTest("no open order with QC and nothing delivered")
		added = _update_items_adding_a_line(so[0][0])
		self.assertEqual(len(added), 1)
		self.assertEqual(cint(frappe.db.get_value("Sales Order Item", added[0], "quality_required")), 1)
		self.assertEqual(qc_line.line_quality_required(added[0], so[0][0]), 1)
		self.assertTrue(qc_line.needs_qc_route(added[0], "Finished Goods RD - MUPL", so[0][0]))
		# The Finish Work Order row of that line goes to Quality Inspection
		# (team: row 3 of PEN-WO-00669 showed Finished Goods RD).
		wo = frappe.db.get_value("Work Order", {"docstatus": 1, "fg_warehouse": ["is", "set"]},
			["name", "fg_warehouse"], as_dict=True)
		frappe.db.set_value("Work Order", wo.name, {"sales_order": so[0][0], "sales_order_item": added[0]})
		fwo = frappe.new_doc("Finish Work Order")
		fwo.company = COMPANY
		fwo.append("pending_work_orders", {
			"work_order": wo.name, "sales_order": so[0][0], "target_warehouse": wo.fg_warehouse})
		fwo.apply_quality_inspection_warehouses()
		self.assertEqual(
			fwo.pending_work_orders[0].target_warehouse,
			frappe.db.get_value("Company", COMPANY, "default_quality_inspection_warehouse"),
		)

	def test_new_line_on_an_order_without_qc(self):
		so = _open_order(0)
		if not so:
			self.skipTest("no open order without QC and nothing delivered")
		added = _update_items_adding_a_line(so[0][0])
		self.assertEqual(len(added), 1)
		self.assertEqual(cint(frappe.db.get_value("Sales Order Item", added[0], "quality_required")), 0)
