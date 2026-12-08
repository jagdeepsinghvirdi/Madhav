# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-147 (9 Dec 2026): Stock Upload and the Sales Order's Reserve button on
an order line with Quality Required (a QC line).

The team's rule (feedback 7, Q5 point 4, 3 Dec 2026): every reservation on a
QC line goes to QC first. The Batch Wise Reservation Tool and Party Transfer
did; Stock Upload and Reserve reserved in place.

- Stock Upload: the row comes in to its warehouse, then moves to the line's
  QC warehouse (one Material Transfer, QC Route For = the upload) and is
  reserved there: a QC hold, accepted or rejected by Stock Transfer like the
  tool's. A row already in a QC warehouse is held where it is. Cancel undoes
  the move; refused once a Stock Transfer decided.
- Reserve: refused on a QC line, pointing to the reservation tool.

Real data on the local site, every test rolls back. Rejected - MUPL is
flagged a rejected warehouse here (fb7-small's patch does it on the sites).
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate, today

from madhav.madhav.doctype.stock_upload import stock_upload as su
from madhav.madhav.doctype.stock_upload.test_stock_upload import (
	COMPANY,
	FG,
	line_row,
	new_upload,
	open_order_line,
)
from madhav.madhav.utils import qc_line
from madhav.madhav.utils.test_qc_line import _reset_hooks, batch_qty, open_sres, po_line, use_this_checkouts_hooks

REJECTED = "Rejected - MUPL"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	use_this_checkouts_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def needs_columns(test):
	if not qc_line.has_line_qc_column() or not frappe.get_meta("Stock Entry").has_field("qc_for_doctype"):
		test.skipTest("Sales Order Item.quality_required / Stock Entry.qc_for_* are not on this site yet")


class UploadQcCase(FrappeTestCase):
	"""An open QC line; the upload brings in a 2 t batch of 8 bars for it."""

	QTY, PIECES = 2.0, 8

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.found = open_order_line(qc=True)

	def setUp(self):
		frappe.set_user("Administrator")
		needs_columns(self)
		use_this_checkouts_hooks()
		if not self.found:
			self.skipTest("no open QC order line with 2 t to deliver on this site")
		self.line = self.found
		frappe.db.set_value("Warehouse", REJECTED, "is_rejected_warehouse", 1)
		qc_line.clear_cache()
		self.qi = qc_line.qc_warehouse_for_line(COMPANY, self.line.name)

	def tearDown(self):
		frappe.db.rollback()
		qc_line.clear_cache()

	def upload(self, submit=True, **extra):
		d = new_upload([line_row(self.line, self.QTY, pieces=self.PIECES, **extra)])
		d.insert()
		if submit:
			d.submit()
			d.reload()
		return d

	def hold_of(self, d):
		sres = open_sres(from_voucher_type="Stock Upload", from_voucher_no=d.name)
		self.assertEqual(len(sres), 1, sres)
		return sres[0]

	def piece_qty(self, pieces):
		return flt(self.QTY * pieces / self.PIECES, 3)

	def decide(self, d, hold, rows):
		"""Stock Transfer from QC: rows = [(target warehouse, qty, pieces)]."""
		batch_no = d.items[0].batch_no
		batch = frappe.db.get_value("Batch", batch_no, ["average_length", "section_weight"], as_dict=True)
		st = frappe.new_doc("Stock Transfer")
		st.company = COMPANY
		st.posting_date = nowdate()
		st.cost_center = "Rolling Division - MUPL"
		st.branch = "Rolling Division"
		st.source_warehouse = self.qi
		st.target_warehouse = rows[0][0]
		for target, qty, pieces in rows:
			st.append("transfer_item", {
				"item_code": self.line.item_code, "batch": batch_no, "qty": qty, "pieces": pieces,
				"length": flt(batch.average_length), "section_weight": flt(batch.section_weight),
				"source_warehouse": self.qi, "target_warehouse": target,
				"source_document_type": "Stock Reservation Entry", "source_document_name": hold,
			})
		st.insert(ignore_permissions=True)
		st.submit()
		return st


class TestUploadRowOnQcLine(UploadQcCase):
	def test_preview_says_the_row_goes_to_quality_inspection(self):
		d = self.upload(submit=False)
		r = d.items[0]
		self.assertEqual(r.sales_order_item, self.line.name, r.result)
		self.assertIn(f"QC line: goes on to Quality Inspection ({self.qi})", r.result)
		self.assertFalse(d.error_rows)

	def test_company_without_a_qc_warehouse_is_a_row_error(self):
		with patch.object(qc_line, "_company_qc_warehouses", return_value={}):
			d = self.upload(submit=False)
		self.assertTrue(d.items[0].result.startswith("Error"), d.items[0].result)
		self.assertIn("Quality Inspection warehouse", d.items[0].result)
		self.assertEqual(d.error_rows, 1)

	def test_row_moves_to_qc_and_is_held_there(self):
		before = po_line(self.line.so, self.line.name)
		d = self.upload()
		r = d.items[0]
		hold = self.hold_of(d)
		self.assertEqual((hold.warehouse, flt(hold.reserved_qty, 3), hold.voucher_detail_no),
			(self.qi, self.QTY, self.line.name))
		self.assertTrue(qc_line.is_hold(hold))
		self.assertEqual(r.stock_reservation_entry, hold.name)
		# In through the row's warehouse, on to QC.
		self.assertEqual(batch_qty(r.batch_no, FG), 0)
		self.assertEqual(batch_qty(r.batch_no, self.qi), self.QTY)
		moves = qc_line.qc_moves_of("Stock Upload", d.name)
		self.assertEqual(len(moves), 1)
		move = frappe.get_doc("Stock Entry", moves[0])
		self.assertEqual((move.purpose, move.qc_for_doctype, move.qc_for_name, str(move.posting_date)),
			("Material Transfer", "Stock Upload", d.name, str(d.posting_date)))
		self.assertEqual([(i.s_warehouse, i.t_warehouse, flt(i.qty, 3), cint(i.pieces), i.batch_no) for i in move.items],
			[(FG, self.qi, self.QTY, self.PIECES, r.batch_no)])
		self.assertTrue(all(i.cost_center for i in move.items))
		entry = frappe.db.get_value("Serial and Batch Entry", {"parent": hold.name}, ["pieces", "batch_no"], as_dict=True)
		self.assertEqual((cint(entry.pieces), entry.batch_no), (self.PIECES, r.batch_no))
		# PO Sheet: reserved, all of it Under Inspection.
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"] - before["reserved_weight"], self.QTY, 3)
		self.assertAlmostEqual(row["pending_clr"] - before["pending_clr"], self.QTY, 3)
		self.assertAlmostEqual(row["clearence"], before["clearence"], 3)
		self.assertEqual(row["under_inspection_pc"] - before["under_inspection_pc"], self.PIECES)

	def test_row_already_in_qc_is_held_where_it_is(self):
		d = self.upload(warehouse=self.qi)
		self.assertIn(f"QC line: held in {self.qi}", d.items[0].result)
		hold = self.hold_of(d)
		self.assertEqual(hold.warehouse, self.qi)
		self.assertTrue(qc_line.is_hold(hold))
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))
		d.cancel()
		self.assertFalse(open_sres(from_voucher_no=d.name))
		self.assertEqual(batch_qty(d.items[0].batch_no, self.qi), 0)

	def test_line_without_qc_reserves_in_place(self):
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		d = self.upload()
		self.assertNotIn("Quality Inspection", d.items[0].result)
		self.assertEqual(self.hold_of(d).warehouse, FG)
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))

	def test_only_the_qc_rows_move(self):
		# One row for the QC line, one without an order: only the first moves.
		d = new_upload([line_row(self.line, self.QTY, pieces=self.PIECES),
			dict(item_code=self.line.item_code, length=self.line.length_size, qty=1.5, pieces=6)])
		d.insert()
		d.submit()
		d.reload()
		qc_row, free_row = d.items
		self.assertEqual(batch_qty(qc_row.batch_no, self.qi), self.QTY)
		self.assertEqual(batch_qty(free_row.batch_no, FG), 1.5)
		move = frappe.get_doc("Stock Entry", qc_line.qc_moves_of("Stock Upload", d.name)[0])
		self.assertEqual([i.batch_no for i in move.items], [qc_row.batch_no])

	def test_cancel_before_qc_takes_everything_back(self):
		d = self.upload()
		hold, move = self.hold_of(d), qc_line.qc_moves_of("Stock Upload", d.name)[0]
		before = po_line(self.line.so, self.line.name)
		d.cancel()
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", hold.name, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Stock Entry", move, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Stock Entry", d.stock_entry, "docstatus"), 2)
		for wh in (FG, self.qi):
			self.assertEqual(batch_qty(d.items[0].batch_no, wh), 0)
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(before["reserved_weight"] - row["reserved_weight"], self.QTY, 3)
		self.assertAlmostEqual(before["pending_clr"] - row["pending_clr"], self.QTY, 3)


class TestUploadHoldDecided(UploadQcCase):
	"""The upload's hold goes through Stock Transfer, Delivery Note and Party
	Transfer exactly like a tool hold."""

	def setUp(self):
		super().setUp()
		self.d = self.upload()
		self.hold = self.hold_of(self.d).name
		self.before = po_line(self.line.so, self.line.name)

	def test_hold_is_offered_to_the_stock_transfer(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock, get_transfer_batch_limits

		rows = [r for r in get_batch_stock(source_warehouse=self.qi) if r.get("reference_name") == self.hold]
		self.assertEqual([(flt(r["qty"], 3), cint(r["pieces"]), r["sales_order_item"]) for r in rows],
			[(self.QTY, self.PIECES, self.line.name)])
		limits = get_transfer_batch_limits(self.line.item_code, self.qi, self.d.items[0].batch_no,
			"Stock Reservation Entry", self.hold)
		self.assertEqual(flt(limits["qty"], 3), self.QTY)

	def test_partial_accept_and_reject_then_the_cancels(self):
		a_qty, r_qty = self.piece_qty(2), self.piece_qty(1)
		st = self.decide(self.d, self.hold, [(FG, a_qty, 2), (REJECTED, r_qty, 1)])
		hold = frappe.get_doc("Stock Reservation Entry", self.hold)
		self.assertEqual((hold.docstatus, flt(hold.reserved_qty, 3)), (1, flt(self.QTY - a_qty - r_qty, 3)))
		accepted = [s for s in open_sres(from_voucher_no=self.d.name) if s.name != self.hold]
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.from_voucher_type) for s in accepted],
			[(FG, a_qty, "Stock Upload")])
		self.assertFalse(qc_line.is_hold(accepted[0]))
		self.assertFalse(open_sres(warehouse=REJECTED, voucher_detail_no=self.line.name))

		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"], self.before["reserved_weight"], 3)
		self.assertAlmostEqual(row["clearence"] - self.before["clearence"], a_qty, 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.before["after_clr_rejected"], r_qty, 3)
		self.assertAlmostEqual(self.before["pending_clr"] - row["pending_clr"], a_qty + r_qty, 3)
		self.assertEqual(row["qc_accepted_pc"] - self.before["qc_accepted_pc"], 2)
		self.assertEqual(row["qc_rejected_pc"] - self.before["qc_rejected_pc"], 1)

		# The upload can't be cancelled while the decision stands.
		self.d.reload()
		with self.assertRaises(frappe.ValidationError) as caught:
			self.d.cancel()
		self.assertIn(st.name, str(caught.exception))
		self.assertIn("Cancel that Stock Transfer first", str(caught.exception))
		self.assertEqual(frappe.db.get_value("Stock Upload", self.d.name, "docstatus"), 1)

		st.reload()
		st.cancel()
		self.assertEqual([(s.name, flt(s.reserved_qty, 3)) for s in open_sres(from_voucher_no=self.d.name)],
			[(self.hold, self.QTY)])
		self.d.reload()
		self.d.cancel()
		self.assertFalse(open_sres(from_voucher_no=self.d.name))
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", self.d.name))
		for wh in (FG, self.qi, REJECTED):
			self.assertEqual(batch_qty(self.d.items[0].batch_no, wh), 0, wh)

	def test_full_reject_releases_the_reservation(self):
		st = self.decide(self.d, self.hold, [(REJECTED, self.QTY, self.PIECES)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", self.hold, "docstatus"), 2)
		self.assertFalse(open_sres(from_voucher_no=self.d.name))
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"], self.before["reserved_weight"], 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.before["after_clr_rejected"], self.QTY, 3)
		self.d.reload()
		with self.assertRaises(frappe.ValidationError):
			self.d.cancel()
		st.reload()
		st.cancel()
		holds = open_sres(from_voucher_no=self.d.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in holds], [(self.qi, self.QTY)])
		self.assertTrue(qc_line.is_hold(holds[0]))

	def test_big_upload_refuses_the_cancel_before_queueing(self):
		self.decide(self.d, self.hold, [(FG, self.piece_qty(1), 1)])
		self.d.reload()
		self.d.items = self.d.items * (su.QUEUE_ABOVE_ROWS + 1)  # as a big upload
		with patch.object(su.StockUpload, "queue_action") as queue:
			with self.assertRaises(frappe.ValidationError):
				self.d.cancel()
		queue.assert_not_called()

	def test_delivery_note_takes_only_accepted_stock(self):
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		frappe.flags.args = None
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.name]})
		self.assertFalse([r for r in dn.items if r.so_detail == self.line.name and r.warehouse == self.qi])

		a_qty = self.piece_qty(3)
		self.decide(self.d, self.hold, [(FG, a_qty, 3)])
		accepted = next(s for s in open_sres(from_voucher_no=self.d.name) if s.name != self.hold)
		frappe.flags.args = None
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.name]})
		rows = [r for r in dn.items if r.so_detail == self.line.name and r.get("custom_sre") in (accepted.name, self.hold)]
		self.assertEqual([(r.warehouse, r.get("custom_sre")) for r in rows], [(FG, accepted.name)])
		self.assertAlmostEqual(flt(rows[0].qty), a_qty, 3)
		dn.items = rows
		dn.posting_date, dn.set_posting_time = today(), 0
		for i, r in enumerate(dn.items, 1):
			r.idx = i
			r.branch = r.branch or "Rolling Division"
			if r.meta.has_field("invoice_qty") and not r.invoice_qty:
				r.invoice_qty = r.qty  # Deliver-as-Qty needs it, as the form asks
		dn.insert(ignore_permissions=True)
		self.assertEqual([r.warehouse for r in dn.items], [FG])
		# A row on the hold itself (it follows the hold into Quality
		# Inspection) is refused: not accepted yet.
		dn.items[0].custom_sre = self.hold
		with self.assertRaises(frappe.ValidationError) as caught:
			dn.save()
		self.assertIn("Under Inspection", str(caught.exception))

	def test_party_transfer_cannot_move_the_hold(self):
		from madhav.madhav.doctype.party_transfer.party_transfer import PartyTransfer, get_available_reservations

		self.assertTrue(PartyTransfer.is_qc_hold(self.hold))
		other = frappe.db.sql(
			"""select soi.parent, soi.name from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and so.company = %s and so.name != %s and soi.item_code = %s
				and so.status not in ('Closed', 'Completed', 'On Hold') limit 1""",
			(COMPANY, self.line.so, self.line.item_code),
		)
		if other:
			offered = [r["stock_reservation_entry"] for r in get_available_reservations(other[0][0], other[0][1])]
			self.assertNotIn(self.hold, offered)


class TestReserveButtonOnQcLine(UploadQcCase):
	"""The order's Reserve on a QC line is refused; the tool is named."""

	def setUp(self):
		super().setUp()
		if not cint(frappe.db.get_single_value("Stock Settings", "enable_stock_reservation")):
			self.skipTest("stock reservation is off on this site")
		# Free stock of the line's item and length in Finished Goods.
		free = new_upload([dict(item_code=self.line.item_code, length=self.line.length_size, qty=self.QTY, pieces=self.PIECES)])
		free.insert()
		free.submit()
		self.so = frappe.get_doc("Sales Order", self.line.so)

	def reserve(self):
		from madhav.madhav.monkey_patch.stock_reservation_entry import create_stock_reservation_entries_for_so_items

		before = {s.name for s in open_sres(voucher_detail_no=self.line.name)}
		with patch.object(frappe, "msgprint") as msgprint:
			result = create_stock_reservation_entries_for_so_items(
				sales_order=self.so,
				items_details=[{"sales_order_item": self.line.name, "item_code": self.line.item_code,
					"warehouse": FG, "qty_to_reserve": 1, "conversion_factor": 1}],
				notify=True,
			)
		new = [s for s in open_sres(voucher_detail_no=self.line.name) if s.name not in before]
		shown = " ".join(str(c.args[0]) for c in msgprint.call_args_list)
		return result, new, shown

	def test_reserve_is_refused_on_a_qc_line(self):
		frappe.db.set_value("Sales Order Item", self.line.name, "reserve_stock", 1)
		self.so = frappe.get_doc("Sales Order", self.line.so)
		result, new, shown = self.reserve()
		self.assertEqual(new, [])
		self.assertEqual(result.get("status"), "no_eligible_items")
		self.assertIn("Quality Required", shown)
		self.assertIn("Batch Wise Reservation Tool", shown)

	def test_reserve_works_on_a_line_without_qc(self):
		frappe.db.set_value("Sales Order Item", self.line.name, {"quality_required": 0, "reserve_stock": 1})
		self.so = frappe.get_doc("Sales Order", self.line.so)
		_result, new, _shown = self.reserve()
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in new], [(FG, 1.0)])

	def test_no_tick_list_for_a_qc_line(self):
		from madhav.madhav.monkey_patch.stock_reservation_entry import preview_reservation_rows

		rows = [{"sales_order_item": self.line.name, "warehouse": FG, "qty_to_reserve": 1, "conversion_factor": 1}]
		self.assertEqual(preview_reservation_rows(self.so, rows), [])
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		self.so = frappe.get_doc("Sales Order", self.line.so)
		self.assertEqual([r.sales_order_item for r in preview_reservation_rows(self.so, rows)], [self.line.name])

	def test_reserve_on_submit_skips_a_qc_line(self):
		# Sales Order "Reserve Stock" ticked: ERPNext reserves on submit.
		from madhav.madhav.monkey_patch import stock_reservation_entry as sre_patch

		so = frappe.get_doc("Sales Order", self.line.so)
		line = next(i for i in so.items if i.name == self.line.name)
		line.reserve_stock = 1
		seen = {}

		def original(sales_order, items_details=None, from_voucher_type=None, notify=True):
			seen.update({i.name: i.reserve_stock for i in sales_order.items})

		with patch.object(sre_patch, "_ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS", original), \
			patch.object(frappe, "msgprint") as msgprint:
			sre_patch.create_stock_reservation_entries_for_so_items(sales_order=so)
		self.assertEqual(seen[self.line.name], 0)
		self.assertIn("Batch Wise Reservation Tool", " ".join(str(c.args[0]) for c in msgprint.call_args_list))

	def test_refusal_names_the_line(self):
		so_item = frappe.get_doc("Sales Order Item", self.line.name)
		self.assertIn(f"Row #{so_item.idx}", qc_line.reserve_button_refusal(so_item))
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		self.assertIsNone(qc_line.reserve_button_refusal(frappe.get_doc("Sales Order Item", self.line.name)))
