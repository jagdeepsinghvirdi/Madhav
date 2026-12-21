# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""QC per order line (team feedback 7, answer Q5, 3 Dec 2026), on real data.

MAD-134 (team feedback 11, 1.5): on a QC line the tool and Party Transfer
hold the stock in QC for the line; it is reserved only after QC acceptance.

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

	def run(self, result=None):
		# A failing setUp skips tearDown: roll back anyway, so one failure
		# does not leave a reservation behind for the next test.
		try:
			return super().run(result)
		finally:
			frappe.db.rollback()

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

	def hold_of(self, doctype, name):
		"""The pending hold (move to QC) of a tool / Party Transfer, decided ones too."""
		moves = qc_line.qc_moves_of(doctype, name)
		holds = qc_line.pending_holds(stock_entries=moves, include_closed=True) if moves else []
		self.assertEqual(len(holds), 1, holds)
		return holds[0]

	def open_held(self, move):
		return flt(sum(h.open_qty for h in qc_line.pending_holds(stock_entries=[move])), 3)

	def decide(self, hold, rows, source_type="Stock Entry"):
		"""Stock Transfer from QC: rows = [(target warehouse, qty, pieces)].
		hold: the move to QC (MAD-134), or a QC hold reservation (source_type)."""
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
				"source_document_type": source_type, "source_document_name": hold,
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

	def material_transfer_out_of_qc(self, qty, purpose="Material Transfer"):
		se = frappe.new_doc("Stock Entry")
		se.stock_entry_type = purpose
		se.purpose = purpose
		se.company = COMPANY
		se.append("items", {
			"item_code": self.line.item_code, "qty": qty, "s_warehouse": self.qi,
			"t_warehouse": self.wh if purpose == "Material Transfer" else None,
			"batch_no": self.b["batch"], "use_serial_batch_fields": 1,
			"cost_center": frappe.db.get_value("Cost Center", {"is_group": 0, "company": COMPANY}, "name"),
		})
		se.insert(ignore_permissions=True)
		se.submit()
		return se


class TestToolOnQcLine(QcCase):
	"""MAD-134 (team feedback 11, 1.5): on a QC line the tool moves the stock to
	Quality Inspection and holds it there for the line; it is reserved only
	when a Stock Transfer accepts it."""

	def test_stock_waits_in_quality_inspection_without_a_reservation(self):
		before_src, before_qi = batch_qty(self.b["batch"], self.wh), batch_qty(self.b["batch"], self.qi)
		before = po_line(self.line.so, self.line.line)
		t = self.reserve()
		# No reservation at all: not in QC, not anywhere.
		self.assertFalse(open_sres(from_voucher_no=t.name))
		self.assertFalse(frappe.get_all("Stock Reservation Entry", {"from_voucher_no": t.name, "docstatus": ["<", 2]}))
		self.assertEqual(batch_qty(self.b["batch"], self.wh), flt(before_src - self.qty, 3))
		self.assertEqual(batch_qty(self.b["batch"], self.qi), flt(before_qi + self.qty, 3))
		moves = qc_line.qc_moves_of(t.doctype, t.name)
		self.assertEqual(len(moves), 1)
		move = frappe.get_doc("Stock Entry", moves[0])
		self.assertEqual((move.qc_for_doctype, move.qc_for_name, move.qc_for_detail),
			(t.doctype, t.name, t.reservation_batches[0].name))
		hold = self.hold_of(t.doctype, t.name)
		self.assertEqual((hold.sales_order_item, hold.warehouse, flt(hold.open_qty, 3), hold.open_pieces),
			(self.line.line, self.qi, self.qty, self.pieces))
		# The PO Sheet: reserved for the line, all of it under inspection.
		row = po_line(self.line.so, self.line.line)
		self.assertAlmostEqual(row["reserved_weight"] - before["reserved_weight"], self.qty, 3)
		self.assertAlmostEqual(row["pending_clr"] - before["pending_clr"], self.qty, 3)
		self.assertEqual(row["reserved_pc"] - before["reserved_pc"], self.pieces)
		self.assertAlmostEqual(row["clearence"], before["clearence"], 3)
		self.assertPendingFollowsTheFormula(row)
		# The tool's Reserved Batches says it is not reserved yet.
		shown = bwrt.get_reserved_batches(t.name)
		self.assertEqual([(r["batch_no"], r["status"], flt(r["reserved_qty"], 3)) for r in shown],
			[(self.b["batch"], "Under Inspection", self.qty)])

	def test_held_stock_counts_for_the_line(self):
		from madhav.madhav.override.production_plan import get_already_reserved_qty

		allowance = bwrt.get_so_line_allowance(self.line.so, self.line.line)
		base = bwrt.get_base_reserved_qty(self.line.line)
		order_room = bwrt.get_auto_reserve_available_qty(self.line.so)
		planned_cover = get_already_reserved_qty(self.line.line)
		pieces = bwrt.get_reserved_pieces_map([self.line.line]).get(self.line.line, 0)
		self.reserve()
		self.assertAlmostEqual(bwrt.get_base_reserved_qty(self.line.line) - base, self.qty, 3)
		self.assertAlmostEqual(allowance - bwrt.get_so_line_allowance(self.line.so, self.line.line), self.qty, 2)
		self.assertAlmostEqual(order_room - bwrt.get_auto_reserve_available_qty(self.line.so), self.qty, 3)
		self.assertAlmostEqual(get_already_reserved_qty(self.line.line) - planned_cover, self.qty, 3)
		self.assertEqual(bwrt.get_reserved_pieces_map([self.line.line]).get(self.line.line, 0) - pieces, self.pieces)

	def test_held_stock_cannot_be_taken_by_anything_else(self):
		from madhav.madhav.doctype.party_transfer.party_transfer import get_available_reservations
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock, get_transfer_batch_limits

		free_before = bwrt.get_batch_available_qty(self.line.item_code, self.qi, self.b["batch"])
		t = self.reserve()
		move = qc_line.qc_moves_of(t.doctype, t.name)[0]
		# Not free for the tool in Quality Inspection.
		self.assertAlmostEqual(bwrt.get_batch_available_qty(self.line.item_code, self.qi, self.b["batch"]), free_before, 3)
		self.assertFalse([b for b in bwrt.fetch_available_batches(self.line.item_code, self.qi)
			if b["batch"] == self.b["batch"] and flt(b["available_qty"]) > free_before + 0.0005])
		# Stock Transfer: offered only as the hold, never as free stock.
		rows = [r for r in get_batch_stock(source_warehouse=self.qi) if r.get("batch_no") == self.b["batch"]]
		self.assertEqual([(r.get("reference_doctype"), r.get("reference_name")) for r in rows if r.get("qc_hold")],
			[("Stock Entry", move)])
		self.assertFalse([r for r in rows if not r.get("qc_hold") and flt(r["qty"]) > free_before + 0.0005])
		limits = get_transfer_batch_limits(self.line.item_code, self.qi, self.b["batch"])
		self.assertLessEqual(flt(limits["qty"]), free_before + 0.0005)
		# Party Transfer lists reservations only: the held stock is not one.
		self.assertFalse([r for r in get_available_reservations(self.line.so, self.line.line) if r["batch_no"] == self.b["batch"]
			and r["warehouse"] == self.qi])
		# A Material Transfer or Issue out of QC is refused.
		with self.assertRaises(frappe.ValidationError) as e:
			self.material_transfer_out_of_qc(flt(free_before + self.qty, 3))
		self.assertIn("Under Inspection", str(e.exception))
		with self.assertRaises(frappe.ValidationError) as e:
			self.material_transfer_out_of_qc(flt(free_before + self.piece_qty(1), 3), purpose="Material Issue")
		self.assertIn("Under Inspection", str(e.exception))
		# A Delivery Note row from QC for another (non-QC) line is refused too.
		dn = frappe._dict(doctype="Delivery Note", is_return=0, docstatus=0, items=[frappe._dict(
			idx=1, item_code=self.line.item_code, warehouse=self.qi, batch_no=self.b["batch"],
			stock_qty=free_before + self.piece_qty(1))])
		with self.assertRaises(frappe.ValidationError):
			qc_line.validate_held_stock_not_taken(dn)
		self.assertIn("madhav.madhav.utils.qc_line.validate_held_stock_not_taken",
			frappe.get_doc_hooks()["Stock Entry"]["before_submit"])

	def test_hold_is_offered_to_the_stock_transfer(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock, get_transfer_batch_limits

		t = self.reserve()
		move = qc_line.qc_moves_of(t.doctype, t.name)[0]
		rows = [r for r in get_batch_stock(source_warehouse=self.qi) if r.get("reference_name") == move]
		self.assertEqual(len(rows), 1)
		self.assertEqual((flt(rows[0]["qty"], 3), cint(rows[0]["pieces"]), rows[0]["sales_order_item"]),
			(self.qty, self.pieces, self.line.line))
		self.assertEqual(rows[0]["customer"], frappe.db.get_value("Sales Order", self.line.so, "customer"))
		limits = get_transfer_batch_limits(self.line.item_code, self.qi, self.b["batch"], "Stock Entry", move)
		self.assertEqual((flt(limits["qty"], 3), cint(limits["pieces"])), (self.qty, self.pieces))

	def test_cancel_before_qc_puts_the_stock_back(self):
		before_src = batch_qty(self.b["batch"], self.wh)
		before = po_line(self.line.so, self.line.line)
		t = self.reserve()
		moves = qc_line.qc_moves_of(t.doctype, t.name)
		t.reload()
		t.cancel()
		self.assertFalse(open_sres(from_voucher_no=t.name))
		self.assertEqual(batch_qty(self.b["batch"], self.wh), before_src)
		self.assertEqual(frappe.db.get_value("Stock Entry", moves[0], "docstatus"), 2)
		self.assertFalse(qc_line.pending_holds(stock_entries=moves, include_closed=True))
		# QC-9 (fb12): the cancelled tool's Reserved Batches has nothing left.
		self.assertEqual(bwrt.get_reserved_batches(t.name), [])
		row = po_line(self.line.so, self.line.line)
		for f in ("reserved_weight", "pending_clr", "pending_ready_weight"):
			self.assertAlmostEqual(row[f], before[f], 3, f)

	def test_line_without_qc_reserves_in_place(self):
		# The order header has QC; this line does not.
		frappe.db.set_value("Sales Order Item", self.line.line, "quality_required", 0)
		t = self.reserve()
		# MAD-255: from For Mill (EXTRA) it is moved to Finished Goods RD and
		# reserved there; from any other warehouse it is reserved in place.
		for_mill = self.wh == "For Mill (EXTRA) - MUPL"
		expected = "Finished Goods RD - MUPL" if for_mill else self.wh
		self.assertEqual([s.warehouse for s in open_sres(from_voucher_no=t.name)], [expected])
		moves = qc_line.qc_moves_of(t.doctype, t.name)
		self.assertEqual(len(moves), 1 if for_mill else 0)
		self.assertFalse(qc_line.pending_holds(stock_entries=moves, include_closed=True) if moves else [])
		row = po_line(self.line.so, self.line.line)
		self.assertEqual(row["pending_clr"], 0)

	def test_part_of_the_pieces_go_to_qc(self):
		pieces = self.pieces - 1
		t = self.reserve(qty=self.piece_qty(pieces), pieces=pieces)
		self.assertFalse(open_sres(from_voucher_no=t.name))
		hold = self.hold_of(t.doctype, t.name)
		self.assertEqual((hold.warehouse, flt(hold.open_qty, 3), hold.open_pieces), (self.qi, self.piece_qty(pieces), pieces))

	def test_qc_line_from_a_qc_warehouse_is_refused(self):
		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company = COMPANY
		t.sales_order = self.line.so
		t.warehouse = self.qi
		t.append("reservation_batches", {"sales_order": self.line.so, "sales_order_item": self.line.line,
			"item_code": self.line.item_code, "batch_no": self.b["batch"], "source_warehouse": self.qi,
			"reserved_qty": 1})
		with self.assertRaises(frappe.ValidationError) as e:
			t._validate_qc_lines_not_from_qc_warehouse()
		self.assertIn("reserved only after QC acceptance", str(e.exception))
		# Not on a line without QC, nor from Finished Goods.
		frappe.db.set_value("Sales Order Item", self.line.line, "quality_required", 0)
		t._validate_qc_lines_not_from_qc_warehouse()
		frappe.db.set_value("Sales Order Item", self.line.line, "quality_required", 1)
		t.reservation_batches[0].source_warehouse = self.wh
		t._validate_qc_lines_not_from_qc_warehouse()


class TestQcDecision(QcCase):
	def setUp(self):
		super().setUp()
		self.target = FG_WAREHOUSES[0]
		self.before = po_line(self.line.so, self.line.line)
		self.tool = self.reserve()
		self.move = qc_line.qc_moves_of(self.tool.doctype, self.tool.name)[0]
		self.after_hold = po_line(self.line.so, self.line.line)

	def accepted(self):
		return open_sres(from_voucher_no=self.tool.name)

	def test_partial_accept_and_partial_reject(self):
		a_qty, r_qty = self.piece_qty(1), self.piece_qty(2) - self.piece_qty(1)
		st = self.decide(self.move, [(self.target, a_qty, 1), (REJECTED, r_qty, 1)])
		left = flt(self.qty - a_qty - r_qty, 3)
		self.assertAlmostEqual(self.open_held(self.move), left, 3)
		hold = self.hold_of(self.tool.doctype, self.tool.name)
		self.assertEqual((hold.open_pieces, hold.accepted_pieces, hold.rejected_pieces), (self.pieces - 2, 1, 1))
		# Reserved now: the accepted part only, in Finished Goods, for the tool's row.
		sres = self.accepted()
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.from_voucher_type, s.voucher_detail_no) for s in sres],
			[(self.target, a_qty, "Batch Wise Reservation Tool", self.line.line)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", sres[0].name, "from_voucher_detail_no"),
			self.tool.reservation_batches[0].name)
		entry = frappe.db.get_value("Serial and Batch Entry", {"parent": sres[0].name}, ["batch_no", "pieces"], as_dict=True)
		self.assertEqual((entry.batch_no, cint(entry.pieces)), (self.b["batch"], 1))
		self.assertFalse(open_sres(warehouse=self.qi, voucher_detail_no=self.line.line))
		# The rejected stock is free in Rejected: no reservation there.
		self.assertGreaterEqual(batch_qty(self.b["batch"], REJECTED), r_qty)
		self.assertFalse(open_sres(warehouse=REJECTED, voucher_detail_no=self.line.line))

		row = po_line(self.line.so, self.line.line)
		self.assertAlmostEqual(row["reserved_weight"], self.after_hold["reserved_weight"], 3)
		self.assertAlmostEqual(row["clearence"] - self.after_hold["clearence"], a_qty, 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.after_hold["after_clr_rejected"], r_qty, 3)
		self.assertAlmostEqual(self.after_hold["pending_clr"] - row["pending_clr"], a_qty + r_qty, 3)
		self.assertPendingFollowsTheFormula(row)
		self.assertTrue(0 <= row["pending_ready_weight"] - self.after_hold["pending_ready_weight"] <= r_qty + 1e-6)
		self.assertEqual(row["qc_accepted_pc"] - self.after_hold["qc_accepted_pc"], 1)
		self.assertEqual(row["qc_rejected_pc"] - self.after_hold["qc_rejected_pc"], 1)

		# The tool can't be cancelled while a decision stands.
		self.tool.reload()
		with self.assertRaises(frappe.ValidationError) as e:
			self.tool.cancel()
		self.assertIn(st.name, str(e.exception))

		# Cancelling the Stock Transfer: the reservation goes, the stock is held again.
		st.reload()
		st.cancel()
		self.assertFalse(self.accepted())
		self.assertAlmostEqual(self.open_held(self.move), self.qty, 3)
		row = po_line(self.line.so, self.line.line)
		for f in ("reserved_weight", "clearence", "after_clr_rejected", "pending_clr", "pending_ready_weight"):
			self.assertAlmostEqual(row[f], self.after_hold[f], 3, f)
		# Now the tool cancels and the stock goes back.
		self.tool.reload()
		self.tool.cancel()
		self.assertFalse(qc_line.pending_holds(stock_entries=[self.move], include_closed=True))
		row = po_line(self.line.so, self.line.line)
		for f in ("reserved_weight", "pending_clr", "pending_ready_weight"):
			self.assertAlmostEqual(row[f], self.before[f], 3, f)

	def test_full_accept_reserves_the_line(self):
		st = self.decide(self.move, [(self.target, self.qty, self.pieces)])
		self.assertEqual(self.open_held(self.move), 0)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in self.accepted()], [(self.target, self.qty)])
		# Fetch Details no longer offers it from QC.
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock

		self.assertFalse([r for r in get_batch_stock(source_warehouse=self.qi) if r.get("reference_name") == self.move])
		row = po_line(self.line.so, self.line.line)
		self.assertAlmostEqual(row["reserved_weight"], self.after_hold["reserved_weight"], 3)
		self.assertAlmostEqual(row["clearence"] - self.after_hold["clearence"], self.qty, 3)
		self.assertAlmostEqual(self.after_hold["pending_clr"] - row["pending_clr"], self.qty, 3)
		# Cancel after acceptance: refused until the Stock Transfer is cancelled.
		self.tool.reload()
		with self.assertRaises(frappe.ValidationError):
			self.tool.cancel()
		st.reload()
		st.cancel()
		self.assertFalse(self.accepted())
		self.assertAlmostEqual(self.open_held(self.move), self.qty, 3)
		self.tool.reload()
		self.tool.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", self.move, "docstatus"), 2)

	def test_full_reject_leaves_nothing_reserved(self):
		st = self.decide(self.move, [(REJECTED, self.qty, self.pieces)])
		self.assertFalse(frappe.get_all("Stock Reservation Entry", {"from_voucher_no": self.tool.name}))
		self.assertEqual(self.open_held(self.move), 0)
		row = po_line(self.line.so, self.line.line)
		self.assertAlmostEqual(row["reserved_weight"], self.after_hold["reserved_weight"], 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.after_hold["after_clr_rejected"], self.qty, 3)
		self.assertAlmostEqual(row["pending_clr"], self.before["pending_clr"], 3)
		# The rejected stock is needed again (Pending To Ready never goes below 0).
		self.assertPendingFollowsTheFormula(row)
		# The line's room is given back.
		self.assertAlmostEqual(bwrt.get_base_reserved_qty(self.line.line),
			bwrt.get_base_reserved_qty(self.line.line, exclude_sre=None), 3)
		self.assertAlmostEqual(qc_line.held_qty(sales_order_item=self.line.line), 0, 3)
		# Cancelled, the transfer gives the line the hold back.
		st.reload()
		st.cancel()
		self.assertAlmostEqual(self.open_held(self.move), self.qty, 3)
		self.assertFalse(open_sres(from_voucher_no=self.tool.name))

	def test_more_than_the_hold_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.decide(self.move, [(self.target, self.qty + 0.5, self.pieces)])
		with self.assertRaises(frappe.ValidationError):
			self.decide(self.move, [(self.target, self.piece_qty(1), self.pieces + 1)])

	def test_transfer_to_another_qc_warehouse_is_refused(self):
		other = next(iter(qc_line.qc_warehouses(COMPANY) - {self.qi}), None)
		if not other:
			self.skipTest("one QC warehouse only")
		with self.assertRaises(frappe.ValidationError):
			self.decide(self.move, [(other, self.qty, self.pieces)])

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
		self.decide(self.move, [(self.target, a_qty, 1)])
		accepted = self.accepted()[0]
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.line]})
		rows = [r for r in dn.items if r.so_detail == self.line.line]
		# Only the accepted part is offered; the rest is still under inspection.
		self.assertEqual([(r.warehouse, r.get("custom_sre")) for r in rows], [(self.target, accepted.name)])
		self.assertAlmostEqual(flt(rows[0].qty), a_qty, 3)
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


class TestHoldMadeBeforeMad134(QcCase):
	"""Holds made while the tool reserved in QC (6-9 Dec) keep working."""

	def test_reservation_in_qc_is_still_a_qc_hold(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock
		from madhav.madhav.override.stock_reservation_entry import StockReservationEntry

		tool = self.reserve()
		move = qc_line.qc_moves_of(tool.doctype, tool.name)[0]
		hold = self.hold_of(tool.doctype, tool.name)
		# What the old code made: a reservation in QC for the tool's row.
		with patch.object(StockReservationEntry, "validate_with_allowed_qty", lambda self, qty: None):
			legacy = qc_line.accept_pending_hold(hold, self.qty, self.pieces, 0, 0, self.qi)
		self.assertTrue(qc_line.is_hold(frappe.db.get_value(
			"Stock Reservation Entry", legacy, ["warehouse", "from_voucher_type"], as_dict=True)))
		# Its move is no longer a pending hold: counted once, as the reservation.
		self.assertFalse(qc_line.pending_holds(stock_entries=[move], include_closed=True))
		self.assertEqual(qc_line.held_qty(sales_order_item=self.line.line), 0)
		rows = [r for r in get_batch_stock(source_warehouse=self.qi) if r.get("batch_no") == self.b["batch"] and r.get("qc_hold")]
		self.assertEqual([(r["reference_doctype"], r["reference_name"]) for r in rows], [("Stock Reservation Entry", legacy)])
		# Accept it as before: the reservation moves to Finished Goods.
		target = FG_WAREHOUSES[0]
		st = self.decide(legacy, [(target, self.qty, self.pieces)], source_type="Stock Reservation Entry")
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in open_sres(from_voucher_no=tool.name)],
			[(target, self.qty)])
		st.reload()
		st.cancel()
		holds = open_sres(from_voucher_no=tool.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in holds], [(self.qi, self.qty)])
		self.assertTrue(qc_line.is_hold(holds[0]))
		self.assertFalse(qc_line.pending_holds(stock_entries=[move], include_closed=True))


class TestPartyTransferToQcLine(QcCase):
	"""Accepted stock of one order given by Party Transfer to a QC line of
	another order is inspected again for that order, and reserved for it only
	after QC acceptance (MAD-134)."""

	def other_line(self):
		other = qc_case(min_pieces=1, exclude_so=self.line.so, item_code=self.line.item_code)
		if other:
			return other[0]
		rows = frappe.db.sql(
			"""select soi.parent so, soi.name line, soi.item_code, soi.qty
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and so.company = %s and so.name != %s
				and so.status not in ('Closed', 'Completed', 'On Hold') and soi.item_code = %s
				and soi.stock_qty > soi.delivered_qty * ifnull(soi.conversion_factor, 1)
			order by so.name desc limit 1""",
			(COMPANY, self.line.so, self.line.item_code), as_dict=True,
		)
		return rows[0] if rows else None

	def give(self, accepted, other_line, move):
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
		return doc

	def accepted_stock(self):
		target = FG_WAREHOUSES[0]
		tool = self.reserve()
		self.decide(qc_line.qc_moves_of(tool.doctype, tool.name)[0], [(target, self.qty, self.pieces)])
		accepted = open_sres(from_voucher_no=tool.name)[0]
		self.assertEqual(accepted.warehouse, target)
		return tool, accepted, target

	def test_between_two_qc_lines(self):
		other_line = self.other_line()
		if not other_line:
			self.skipTest("no other open order for this item")
		frappe.db.set_value("Sales Order Item", other_line.line, "quality_required", 1)
		tool, accepted, target = self.accepted_stock()
		before_b = po_line(other_line.so, other_line.line)

		move = self.piece_qty(1)
		doc = self.give(accepted, other_line, move)
		# B gets no reservation: the stock is held in QC for it.
		self.assertFalse(frappe.get_all("Stock Reservation Entry", {"from_voucher_no": doc.name}))
		hold = self.hold_of("Party Transfer", doc.name)
		self.assertEqual((hold.sales_order_item, hold.warehouse, flt(hold.open_qty, 3), hold.open_pieces),
			(other_line.line, self.qi, move, 1))
		self.assertAlmostEqual(flt(frappe.db.get_value("Stock Reservation Entry", accepted.name, "reserved_qty")),
			self.qty - move, 3)
		row_b = po_line(other_line.so, other_line.line)
		self.assertAlmostEqual(row_b["pending_clr"] - before_b["pending_clr"], move, 3)
		self.assertAlmostEqual(row_b["reserved_weight"] - before_b["reserved_weight"], move, 3)

		# QC accepts it for B: reserved for B now, from the Party Transfer row.
		st = self.decide(hold.stock_entry, [(target, move, 1)])
		sres = open_sres(from_voucher_no=doc.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.voucher_detail_no, s.from_voucher_type) for s in sres],
			[(target, move, other_line.line, "Party Transfer")])
		doc.reload()
		with self.assertRaises(frappe.ValidationError):
			doc.cancel()
		st.reload()
		st.cancel()
		self.assertFalse(open_sres(from_voucher_no=doc.name))
		# Cancelled before QC: back to the first order's reservation and warehouse.
		doc.reload()
		doc.cancel()
		self.assertFalse(qc_line.qc_moves_of("Party Transfer", doc.name))
		self.assertAlmostEqual(sum(flt(s.reserved_qty) for s in open_sres(from_voucher_no=tool.name)), self.qty, 3)
		row_b = po_line(other_line.so, other_line.line)
		for f in ("reserved_weight", "pending_clr"):
			self.assertAlmostEqual(row_b[f], before_b[f], 3, f)

	def test_to_a_line_without_qc_reserves_at_once(self):
		other_line = self.other_line()
		if not other_line:
			self.skipTest("no other open order for this item")
		frappe.db.set_value("Sales Order Item", other_line.line, "quality_required", 0)
		tool, accepted, target = self.accepted_stock()
		move = self.piece_qty(1)
		doc = self.give(accepted, other_line, move)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.voucher_detail_no) for s in open_sres(from_voucher_no=doc.name)],
			[(target, move, other_line.line)])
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


class TestLineAddedLaterRealCase(FrappeTestCase):
	"""Audit 12 Dec 2026, gap 5 (MAD-205): MU-SO26-00695 (STP00239, Quality Required) got lines
	11-13 for FG001681 through Update Items on 10 Dec, all three with QC off. The rule of
	team feedback 11, 1.2 (46979d8, on demo, not yet on live on 10 Dec) gives such a line the
	order's QC. Same line again on the 12 Dec copy, rolled back."""

	SO = "MU-SO26-00695"

	def setUp(self):
		needs_columns(self)
		use_this_checkouts_hooks()
		if not frappe.db.exists("Sales Order", {"name": self.SO, "docstatus": 1, "quality_required": 1}):
			self.skipTest(f"{self.SO} not on this site")

	def tearDown(self):
		frappe.db.rollback()

	def _rows(self):
		so = frappe.get_doc("Sales Order", self.SO)
		return [
			{
				"docname": d.name, "name": d.name, "item_code": d.item_code, "qty": d.qty, "rate": d.rate,
				"delivery_date": str(d.delivery_date), "conversion_factor": d.conversion_factor, "uom": d.uom,
				"pieces": d.get("pieces"), "length_size": d.get("length_size"), "idx": d.idx,
			}
			for d in so.items
		], so

	def _update_items(self, rows):
		import json

		from madhav.api import update_child_qty_rate

		with patch("madhav.api.get_workflow_name", return_value=None):
			update_child_qty_rate("Sales Order", json.dumps(rows), self.SO)

	def test_fg001681_line_added_after_submit_gets_qc(self):
		rows, so = self._rows()
		before = {d.name for d in so.items}
		# What the team typed for line 12 on 10 Dec: FG001681, 2 t, 2 pcs of 10.45 m.
		rows.append({
			"item_code": "FG001681", "qty": 2, "rate": 69700, "delivery_date": str(so.delivery_date),
			"conversion_factor": 1, "uom": so.items[0].uom, "pieces": 2, "length_size": 10.45,
			"idx": len(rows) + 1,
		})
		self._update_items(rows)
		added = [d for d in frappe.get_all("Sales Order Item", {"parent": self.SO},
			["name", "item_code", "quality_required"]) if d.name not in before]
		self.assertEqual([(d.item_code, cint(d.quality_required)) for d in added], [("FG001681", 1)])
		self.assertTrue(qc_line.needs_qc_route(added[0].name, "Finished Goods RD - MUPL", self.SO))
		# Lines 1-10 keep their QC; lines 11-13 are left as they are (no data change here).
		got = dict(frappe.get_all("Sales Order Item", {"parent": self.SO, "name": ["in", list(before)]},
			["idx", "quality_required"], as_list=True))
		self.assertEqual({i: cint(got[i]) for i in range(1, 11)}, {i: 1 for i in range(1, 11)})
		self.assertEqual({i: cint(got[i]) for i in (11, 12, 13)}, {11: 0, 12: 0, 13: 0})

	def test_editing_an_existing_line_keeps_its_qc(self):
		rows, so = self._rows()
		first = next(r for r in rows if r["idx"] == 1)
		first["qty"] = flt(first["qty"]) + 0.5
		self._update_items(rows)
		self.assertEqual(cint(frappe.db.get_value("Sales Order Item", first["docname"], "quality_required")), 1)
		line_11 = next(r for r in rows if r["idx"] == 11)
		self.assertEqual(cint(frappe.db.get_value("Sales Order Item", line_11["docname"], "quality_required")), 0)
