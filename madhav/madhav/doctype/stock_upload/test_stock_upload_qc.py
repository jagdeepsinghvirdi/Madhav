# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-147 (9 Dec 2026): Stock Upload and the Sales Order's Reserve button on
an order line with Quality Required (a QC line).

The team's rule (feedback 7, Q5 point 4, 3 Dec 2026): every reservation on a
QC line goes to QC first. The Batch Wise Reservation Tool and Party Transfer
did; Stock Upload and Reserve reserved in place.

- Stock Upload: the row comes in to its warehouse, then moves to the line's
  QC warehouse (one Material Transfer, QC Route For = the upload) and is held
  there for the line without a reservation (MAD-134): the Stock Transfer that
  accepts it reserves it, a rejection leaves it free. A row that comes straight
  into a QC warehouse is held by the Material Receipt. Cancel undoes the move;
  refused once a Stock Transfer decided.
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
from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.utils import qc_line
from madhav.madhav.utils.test_qc_line import _reset_hooks, batch_qty, open_sres, po_line, use_this_checkouts_hooks
import unittest
from madhav.release_holds import HOLD_QC_STOCK_UPLOAD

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

	def run(self, result=None):
		# A failing setUp skips tearDown: roll back anyway.
		try:
			return super().run(result)
		finally:
			frappe.db.rollback()

	def upload(self, submit=True, qty=None, pieces=None, **extra):
		d = new_upload([line_row(self.line, qty or self.QTY, pieces=pieces or self.PIECES, **extra)])
		d.insert()
		if submit:
			d.submit()
			d.reload()
		return d

	def hold_of(self, d, include_closed=True):
		"""The upload's pending hold (MAD-134): its move to QC, or its receipt."""
		entries = qc_line.qc_moves_of("Stock Upload", d.name)
		holds = qc_line.pending_holds(stock_entries=entries, include_closed=include_closed) if entries else []
		self.assertEqual(len(holds), 1, holds)
		return holds[0]

	def open_held(self, d):
		entries = qc_line.qc_moves_of("Stock Upload", d.name)
		return flt(sum(h.open_qty for h in qc_line.pending_holds(stock_entries=entries)), 3) if entries else 0

	def piece_qty(self, pieces):
		return flt(self.QTY * pieces / self.PIECES, 3)

	def decide(self, d, hold, rows, source_type="Stock Entry"):
		"""Stock Transfer from QC: rows = [(target warehouse, qty, pieces)].
		hold: the move (or receipt) holding the row, or a QC hold reservation (source_type)."""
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
				"source_document_type": source_type, "source_document_name": hold,
			})
		st.insert(ignore_permissions=True)
		st.submit()
		return st


@unittest.skipIf(HOLD_QC_STOCK_UPLOAD, "MAD-147 held on live (madhav/release_holds.py)")
class TestUploadRowOnQcLine(UploadQcCase):
	def test_preview_says_the_row_goes_to_quality_inspection(self):
		d = self.upload(submit=False)
		r = d.items[0]
		self.assertEqual(r.sales_order_item, self.line.name, r.result)
		self.assertIn(f"QC line: goes on to Quality Inspection ({self.qi})", r.result)
		self.assertIn("reserved for the line only when a Stock Transfer accepts it", r.result)
		self.assertFalse(d.error_rows)

	def test_company_without_a_qc_warehouse_is_a_row_error(self):
		with patch.object(qc_line, "_company_qc_warehouses", return_value={}):
			d = self.upload(submit=False)
		self.assertTrue(d.items[0].result.startswith("Error"), d.items[0].result)
		self.assertIn("Quality Inspection warehouse", d.items[0].result)
		self.assertEqual(d.error_rows, 1)

	def test_row_moves_to_qc_and_waits_without_a_reservation(self):
		before = po_line(self.line.so, self.line.name)
		allowance = bwrt.get_so_line_allowance(self.line.so, self.line.name)
		d = self.upload()
		r = d.items[0]
		# MAD-134: no reservation at all until QC accepts it.
		self.assertFalse(frappe.get_all("Stock Reservation Entry", {"from_voucher_no": d.name, "docstatus": ["<", 2]}))
		self.assertFalse(r.stock_reservation_entry)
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
		self.assertEqual(frappe.db.get_value("Stock Entry", d.stock_entry, "qc_for_doctype"), None)
		# Held for the line: the row is found from the move's batch.
		hold = self.hold_of(d)
		self.assertEqual((hold.stock_entry, hold.qc_for_detail, hold.sales_order_item, flt(hold.open_qty, 3), hold.open_pieces),
			(move.name, r.name, self.line.name, self.QTY, self.PIECES))
		# It counts for the line as a reservation would.
		self.assertAlmostEqual(allowance - bwrt.get_so_line_allowance(self.line.so, self.line.name), self.QTY, 2)
		# PO Sheet: reserved, all of it Under Inspection.
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"] - before["reserved_weight"], self.QTY, 3)
		self.assertAlmostEqual(row["pending_clr"] - before["pending_clr"], self.QTY, 3)
		self.assertAlmostEqual(row["clearence"], before["clearence"], 3)
		self.assertEqual(row["under_inspection_pc"] - before["under_inspection_pc"], self.PIECES)
		# It can't be taken out of QC except by a Stock Transfer.
		self.assertAlmostEqual(bwrt.get_batch_available_qty(self.line.item_code, self.qi, r.batch_no), 0, 3)

	def test_row_already_in_qc_is_held_by_the_receipt(self):
		d = self.upload(warehouse=self.qi)
		self.assertIn(f"QC line: held in {self.qi}", d.items[0].result)
		self.assertFalse(frappe.get_all("Stock Reservation Entry", {"from_voucher_no": d.name, "docstatus": ["<", 2]}))
		receipt = frappe.db.get_value("Stock Entry", d.stock_entry, ["purpose", "qc_for_doctype", "qc_for_name"], as_dict=True)
		self.assertEqual((receipt.purpose, receipt.qc_for_doctype, receipt.qc_for_name), ("Material Receipt", "Stock Upload", d.name))
		hold = self.hold_of(d)
		self.assertEqual((hold.stock_entry, hold.warehouse, hold.sales_order_item, flt(hold.open_qty, 3)),
			(d.stock_entry, self.qi, self.line.name, self.QTY))
		# Accepted from there like any hold.
		st = self.decide(d, d.stock_entry, [(FG, self.piece_qty(2), 2)])
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in open_sres(from_voucher_no=d.name)],
			[(FG, self.piece_qty(2))])
		st.reload()
		st.cancel()
		d.reload()
		d.cancel()
		self.assertFalse(open_sres(from_voucher_no=d.name))
		self.assertEqual(frappe.db.get_value("Stock Entry", d.stock_entry, "docstatus"), 2)
		self.assertEqual(batch_qty(d.items[0].batch_no, self.qi), 0)

	def test_line_without_qc_reserves_in_place(self):
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		d = self.upload()
		self.assertNotIn("Quality Inspection", d.items[0].result)
		sres = open_sres(from_voucher_type="Stock Upload", from_voucher_no=d.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in sres], [(FG, self.QTY)])
		self.assertEqual(d.items[0].stock_reservation_entry, sres[0].name)
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))

	def test_line_without_qc_into_a_qc_warehouse_is_reserved_there(self):
		# Not a QC line: reserved at once, wherever it comes in, as before.
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		d = self.upload(warehouse=self.qi)
		self.assertEqual([s.warehouse for s in open_sres(from_voucher_no=d.name)], [self.qi])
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
		self.assertEqual([h.qc_for_detail for h in qc_line.pending_holds(stock_entries=[move.name])], [qc_row.name])

	def test_row_bigger_than_the_line_is_held_whole_and_reserved_whole(self):
		# Team answer Q1: the whole row, past the line and the order's 20 %.
		qty = flt(self.line.open_qty * 1.5 + 2, 3)
		pieces = self.PIECES * 4
		d = self.upload(qty=qty, pieces=pieces)
		r = d.items[0]
		self.assertEqual((flt(r.reserve_qty, 3), flt(r.for_mill_qty, 3)), (qty, 0))
		self.assertIn("over what the line still needs", r.result)
		hold = self.hold_of(d)
		self.assertEqual((flt(hold.open_qty, 3), hold.open_pieces), (qty, pieces))
		# Accepted whole: the upload's plan lets the reservation past the line.
		st = self.decide(d, hold.stock_entry, [(FG, qty, pieces)])
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.from_voucher_type) for s in open_sres(from_voucher_no=d.name)],
			[(FG, qty, "Stock Upload")])
		self.assertEqual(self.open_held(d), 0)
		st.reload()
		st.cancel()
		self.assertFalse(open_sres(from_voucher_no=d.name))
		self.assertAlmostEqual(self.open_held(d), qty, 3)

	def test_cancel_before_qc_takes_everything_back(self):
		d = self.upload()
		move = qc_line.qc_moves_of("Stock Upload", d.name)[0]
		before = po_line(self.line.so, self.line.name)
		d.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", move, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Stock Entry", d.stock_entry, "docstatus"), 2)
		self.assertFalse(qc_line.pending_holds(stock_entries=[move], include_closed=True))
		for wh in (FG, self.qi):
			self.assertEqual(batch_qty(d.items[0].batch_no, wh), 0)
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(before["reserved_weight"] - row["reserved_weight"], self.QTY, 3)
		self.assertAlmostEqual(before["pending_clr"] - row["pending_clr"], self.QTY, 3)


@unittest.skipIf(HOLD_QC_STOCK_UPLOAD, "MAD-147 held on live (madhav/release_holds.py)")
class TestUploadHoldDecided(UploadQcCase):
	"""The upload's hold goes through Stock Transfer, Delivery Note and Party
	Transfer exactly like a tool hold."""

	def setUp(self):
		super().setUp()
		self.d = self.upload()
		self.move = qc_line.qc_moves_of("Stock Upload", self.d.name)[0]
		self.before = po_line(self.line.so, self.line.name)

	def accepted(self):
		return open_sres(from_voucher_no=self.d.name)

	def test_hold_is_offered_to_the_stock_transfer(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock, get_transfer_batch_limits

		rows = [r for r in get_batch_stock(source_warehouse=self.qi) if r.get("reference_name") == self.move]
		self.assertEqual([(flt(r["qty"], 3), cint(r["pieces"]), r["sales_order_item"], r["reference_doctype"]) for r in rows],
			[(self.QTY, self.PIECES, self.line.name, "Stock Entry")])
		limits = get_transfer_batch_limits(self.line.item_code, self.qi, self.d.items[0].batch_no, "Stock Entry", self.move)
		self.assertEqual((flt(limits["qty"], 3), cint(limits["pieces"])), (self.QTY, self.PIECES))

	def test_partial_accept_and_reject_then_the_cancels(self):
		a_qty, r_qty = self.piece_qty(2), self.piece_qty(1)
		st = self.decide(self.d, self.move, [(FG, a_qty, 2), (REJECTED, r_qty, 1)])
		self.assertAlmostEqual(self.open_held(self.d), flt(self.QTY - a_qty - r_qty, 3), 3)
		accepted = self.accepted()
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.from_voucher_type, s.voucher_detail_no) for s in accepted],
			[(FG, a_qty, "Stock Upload", self.line.name)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", accepted[0].name, "from_voucher_detail_no"),
			self.d.items[0].name)
		self.assertFalse(qc_line.is_hold(accepted[0]))
		self.assertFalse(open_sres(warehouse=self.qi, voucher_detail_no=self.line.name))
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
		self.assertFalse(self.accepted())
		self.assertAlmostEqual(self.open_held(self.d), self.QTY, 3)
		self.d.reload()
		self.d.cancel()
		self.assertFalse(open_sres(from_voucher_no=self.d.name))
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", self.d.name))
		for wh in (FG, self.qi, REJECTED):
			self.assertEqual(batch_qty(self.d.items[0].batch_no, wh), 0, wh)

	def test_full_reject_leaves_nothing_reserved(self):
		st = self.decide(self.d, self.move, [(REJECTED, self.QTY, self.PIECES)])
		self.assertFalse(frappe.get_all("Stock Reservation Entry", {"from_voucher_no": self.d.name}))
		self.assertEqual(self.open_held(self.d), 0)
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"], self.before["reserved_weight"], 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - self.before["after_clr_rejected"], self.QTY, 3)
		self.d.reload()
		with self.assertRaises(frappe.ValidationError):
			self.d.cancel()
		st.reload()
		st.cancel()
		self.assertAlmostEqual(self.open_held(self.d), self.QTY, 3)
		self.assertFalse(open_sres(from_voucher_no=self.d.name))

	def test_more_than_the_hold_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.decide(self.d, self.move, [(FG, self.QTY + 0.5, self.PIECES)])

	def test_big_upload_refuses_the_cancel_before_queueing(self):
		self.decide(self.d, self.move, [(FG, self.piece_qty(1), 1)])
		self.d.reload()
		self.d.items = self.d.items * (su.QUEUE_ABOVE_ROWS + 1)  # as a big upload
		with patch.object(su.StockUpload, "queue_action") as queue:
			with self.assertRaises(frappe.ValidationError):
				self.d.cancel()
		queue.assert_not_called()

	def test_held_stock_cannot_leave_qc_by_material_transfer(self):
		se = frappe.new_doc("Stock Entry")
		se.stock_entry_type = se.purpose = "Material Transfer"
		se.company = COMPANY
		se.append("items", {"item_code": self.line.item_code, "qty": self.piece_qty(1), "s_warehouse": self.qi,
			"t_warehouse": FG, "batch_no": self.d.items[0].batch_no, "use_serial_batch_fields": 1,
			"cost_center": "Rolling Division - MUPL"})
		se.insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError) as caught:
			se.submit()
		self.assertIn("Under Inspection", str(caught.exception))

	def test_delivery_note_takes_only_accepted_stock(self):
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		frappe.flags.args = None
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.name]})
		self.assertFalse([r for r in dn.items if r.so_detail == self.line.name and r.warehouse == self.qi])

		a_qty = self.piece_qty(3)
		self.decide(self.d, self.move, [(FG, a_qty, 3)])
		accepted = self.accepted()[0]
		frappe.flags.args = None
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.name]})
		rows = [r for r in dn.items if r.so_detail == self.line.name and r.get("custom_sre") == accepted.name]
		self.assertEqual([(r.warehouse, r.get("custom_sre")) for r in rows], [(FG, accepted.name)])
		self.assertAlmostEqual(flt(rows[0].qty), a_qty, 3)
		self.assertFalse([r for r in dn.items if r.so_detail == self.line.name and r.warehouse == self.qi])
		dn.items = rows
		dn.posting_date, dn.set_posting_time = today(), 0
		for i, r in enumerate(dn.items, 1):
			r.idx = i
			r.branch = r.branch or "Rolling Division"
			if r.meta.has_field("invoice_qty") and not r.invoice_qty:
				r.invoice_qty = r.qty  # Deliver-as-Qty needs it, as the form asks
		dn.insert(ignore_permissions=True)
		self.assertEqual([r.warehouse for r in dn.items], [FG])

	def test_party_transfer_cannot_move_the_hold(self):
		from madhav.madhav.doctype.party_transfer.party_transfer import get_available_reservations

		other = frappe.db.sql(
			"""select soi.parent, soi.name from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and so.company = %s and so.name != %s and soi.item_code = %s
				and so.status not in ('Closed', 'Completed', 'On Hold') limit 1""",
			(COMPANY, self.line.so, self.line.item_code),
		)
		if other:
			offered = [(r["batch_no"], r["warehouse"]) for r in get_available_reservations(other[0][0], other[0][1])]
			self.assertNotIn((self.d.items[0].batch_no, self.qi), offered)


@unittest.skipIf(HOLD_QC_STOCK_UPLOAD, "MAD-147 held on live (madhav/release_holds.py)")
class TestUploadHoldMadeBeforeMad134(UploadQcCase):
	"""Uploads submitted while the upload reserved in QC (9 Dec) keep working."""

	def test_reservation_in_qc_is_still_a_qc_hold(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock
		from madhav.madhav.override.stock_reservation_entry import StockReservationEntry

		d = self.upload()
		hold = self.hold_of(d)
		with patch.object(StockReservationEntry, "validate_with_allowed_qty", lambda self, qty: None):
			legacy = qc_line.accept_pending_hold(hold, self.QTY, self.PIECES, 0, 0, self.qi)
		self.assertTrue(qc_line.is_hold(frappe.db.get_value(
			"Stock Reservation Entry", legacy, ["warehouse", "from_voucher_type"], as_dict=True)))
		# Counted once, as the reservation.
		self.assertFalse(qc_line.pending_holds(stock_entries=[hold.stock_entry], include_closed=True))
		rows = [r for r in get_batch_stock(source_warehouse=self.qi)
			if r.get("batch_no") == d.items[0].batch_no and r.get("qc_hold")]
		self.assertEqual([(r["reference_doctype"], r["reference_name"]) for r in rows], [("Stock Reservation Entry", legacy)])
		st = self.decide(d, legacy, [(FG, self.QTY, self.PIECES)], source_type="Stock Reservation Entry")
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in open_sres(from_voucher_no=d.name)], [(FG, self.QTY)])
		d.reload()
		with self.assertRaises(frappe.ValidationError):
			d.cancel()
		st.reload()
		st.cancel()
		holds = open_sres(from_voucher_no=d.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in holds], [(self.qi, self.QTY)])
		d.reload()
		d.cancel()
		self.assertFalse(open_sres(from_voucher_no=d.name))


@unittest.skipIf(HOLD_QC_STOCK_UPLOAD, "MAD-147 held on live (madhav/release_holds.py)")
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
