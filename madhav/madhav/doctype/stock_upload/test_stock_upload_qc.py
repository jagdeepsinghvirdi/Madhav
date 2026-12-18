# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 12 (10 Dec 2026, MAD-134 / MAD-147 / MAD-205): Stock Upload
and the Sales Order's Reserve on an order line with Quality Required (a QC
line).

- Stock Upload: no QC step. A row on a QC line is brought in and reserved on
  the line where it comes in, like a row on a line without QC. (Undoes the
  Stock Upload part of MAD-147, 9 Dec.)
- Reserve (the order's Stock Reservation, and Reserve Stock on submit): on a
  QC line the batches it picks are sent to Quality Inspection instead of
  refused. A Batch Wise Reservation Tool made for it moves them and holds
  them there without a reservation (MAD-134); a Stock Transfer that accepts
  them to Finished Goods reserves them, a rejection frees them, cancelling
  the tool puts them back.

Real data on the local site, every test rolls back. Rejected - MUPL is
flagged a rejected warehouse here (fb7-small's patch does it on the sites).
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, cint, flt, nowdate

from madhav.madhav.doctype.stock_upload.test_stock_upload import (
	COMPANY,
	FG,
	FM,
	line_row,
	new_upload,
	open_order_line,
)
from madhav.madhav.utils import qc_line
from madhav.madhav.utils.test_qc_line import _reset_hooks, batch_qty, open_sres, po_line, use_this_checkouts_hooks

REJECTED = "Rejected - MUPL"
TOOL = "Batch Wise Reservation Tool"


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


def shown_messages():
	"""What the user was shown (frappe.msgprint), as one string."""
	out = []
	for m in frappe.local.message_log or []:
		try:
			m = json.loads(m) if isinstance(m, str) else m
		except ValueError:
			m = {"message": m}
		out.append(f"{m.get('title') or ''}: {m.get('message') or ''}")
	return " || ".join(out)


class QcCase(FrappeTestCase):
	"""An open QC line; 2 t / 8 bars of stock for it."""

	QTY, PIECES = 2.0, 8

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.found = open_order_line(qc=True, fixed_length=True)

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
		frappe.local.message_log = []

	def tearDown(self):
		frappe.db.rollback()
		qc_line.clear_cache()

	def run(self, result=None):
		# A failing setUp skips tearDown: roll back anyway.
		try:
			return super().run(result)
		finally:
			frappe.db.rollback()

	def upload(self, rows=None, submit=True, qty=None, pieces=None, **extra):
		rows = rows or [line_row(self.line, qty or self.QTY, pieces=pieces or self.PIECES, **extra)]
		d = new_upload(rows)
		d.insert()
		if submit:
			d.submit()
			d.reload()
		return d


# ----------------------------------------------------------------------
# Stock Upload: no QC step
# ----------------------------------------------------------------------

class TestUploadRowOnQcLine(QcCase):
	def test_preview_does_not_mention_quality_inspection(self):
		d = self.upload(submit=False)
		r = d.items[0]
		self.assertEqual(r.sales_order_item, self.line.name, r.result)
		self.assertTrue(r.result.startswith("Reserved on"), r.result)
		self.assertNotIn("Quality Inspection", r.result)
		self.assertNotIn("QC", r.result)

	def test_company_without_a_qc_warehouse_is_not_an_error(self):
		with patch.object(qc_line, "_company_qc_warehouses", return_value={}):
			d = self.upload(submit=False)
		self.assertFalse(d.error_rows, d.items[0].result)
		self.assertTrue(d.items[0].result.startswith("Reserved on"), d.items[0].result)

	def test_row_is_reserved_where_it_comes_in(self):
		before = po_line(self.line.so, self.line.name)
		d = self.upload()
		r = d.items[0]
		sres = open_sres(from_voucher_type="Stock Upload", from_voucher_no=d.name)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3), s.voucher_detail_no) for s in sres],
			[(FG, self.QTY, self.line.name)])
		self.assertEqual(r.stock_reservation_entry, sres[0].name)
		# No move to QC, nothing held there.
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))
		self.assertFalse(frappe.db.get_value("Stock Entry", d.stock_entry, "qc_for_doctype"))
		self.assertEqual(batch_qty(r.batch_no, FG), self.QTY)
		self.assertEqual(batch_qty(r.batch_no, self.qi), 0)
		self.assertFalse(qc_line.pending_holds(sales_order_items=[self.line.name], batch_nos=[r.batch_no]))
		# PO Sheet: reserved, nothing Under Inspection.
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"] - before["reserved_weight"], self.QTY, 3)
		self.assertAlmostEqual(row["pending_clr"], before["pending_clr"], 3)
		self.assertNotIn("Sent to Quality Inspection", shown_messages())

	def test_qc_row_and_free_row_in_one_upload_stay_in_finished_goods(self):
		d = self.upload(rows=[line_row(self.line, self.QTY, pieces=self.PIECES),
			dict(item_code=self.line.item_code, length=self.line.length_size, qty=1.5, pieces=6)])
		qc_row, free_row = d.items
		self.assertEqual(batch_qty(qc_row.batch_no, FG), self.QTY)
		self.assertEqual(batch_qty(free_row.batch_no, FG), 1.5)
		self.assertEqual([s.warehouse for s in open_sres(from_voucher_no=d.name)], [FG])
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))

	def test_row_bigger_than_the_line_is_reserved_whole(self):
		# Team answer Q1 still holds on a QC line.
		qty = flt(self.line.open_qty * 1.5 + 2, 3)
		d = self.upload(qty=qty, pieces=self.PIECES * 4)
		r = d.items[0]
		self.assertEqual((flt(r.reserve_qty, 3), flt(r.for_mill_qty, 3)), (qty, 0))
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in open_sres(from_voucher_no=d.name)], [(FG, qty)])

	def test_row_into_a_qc_warehouse_is_reserved_there(self):
		# Assumption: the team uploads into Finished Goods; a row they put in a
		# QC warehouse is reserved there, with no move and no receipt hold.
		d = self.upload(warehouse=self.qi)
		self.assertEqual([s.warehouse for s in open_sres(from_voucher_no=d.name)], [self.qi])
		self.assertFalse(frappe.db.get_value("Stock Entry", d.stock_entry, "qc_for_doctype"))
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))

	def test_cancel_takes_everything_back(self):
		d = self.upload()
		before = po_line(self.line.so, self.line.name)
		d.cancel()
		self.assertFalse(open_sres(from_voucher_no=d.name))
		self.assertEqual(frappe.db.get_value("Stock Entry", d.stock_entry, "docstatus"), 2)
		self.assertEqual(batch_qty(d.items[0].batch_no, FG), 0)
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(before["reserved_weight"] - row["reserved_weight"], self.QTY, 3)

	def test_row_for_a_closed_order_goes_to_for_mill(self):
		frappe.db.set_value("Sales Order", self.line.so, "status", "Closed")
		d = self.upload()
		r = d.items[0]
		self.assertEqual((flt(r.reserve_qty, 3), flt(r.for_mill_qty, 3)), (0, self.QTY), r.result)
		self.assertTrue(r.result.startswith("To For Mill"), r.result)
		self.assertFalse(open_sres(from_voucher_no=d.name))
		self.assertEqual(batch_qty(r.for_mill_batch_no, FM), self.QTY)
		self.assertFalse(qc_line.qc_moves_of("Stock Upload", d.name))


# ----------------------------------------------------------------------
# The order's Reserve on a QC line: sent to Quality Inspection
# ----------------------------------------------------------------------

class ReserveCase(QcCase):
	FREE_QTY, FREE_PIECES = 2.0, 8

	def setUp(self):
		super().setUp()
		if not cint(frappe.db.get_single_value("Stock Settings", "enable_stock_reservation")):
			self.skipTest("stock reservation is off on this site")
		frappe.db.set_value("Sales Order Item", self.line.name, "reserve_stock", 1)
		# Free stock of the line's item and exact length in Finished Goods.
		self.free = self.upload(rows=[dict(item_code=self.line.item_code, length=self.line.length_size,
			qty=self.FREE_QTY, pieces=self.FREE_PIECES)])
		self.batch = self.free.items[0].batch_no
		self.so = frappe.get_doc("Sales Order", self.line.so)
		self.since = add_to_date(None, minutes=-1)
		frappe.local.message_log = []

	def reserve(self, qty, lines=None, warehouse=FG):
		from madhav.madhav.monkey_patch.stock_reservation_entry import create_stock_reservation_entries_for_so_items

		lines = lines or [self.line]
		before = {s.name for s in open_sres(voucher_no=self.so.name)}
		frappe.local.message_log = []
		result = create_stock_reservation_entries_for_so_items(
			sales_order=frappe.get_doc("Sales Order", self.so.name),
			items_details=[{"sales_order_item": l.name, "item_code": l.item_code, "warehouse": warehouse,
				"qty_to_reserve": qty, "conversion_factor": 1} for l in lines],
			notify=True,
		)
		new = [s for s in open_sres(voucher_no=self.so.name) if s.name not in before]
		return result, new, shown_messages()

	def tools(self):
		return frappe.get_all(TOOL, filters={"sales_order": self.so.name, "docstatus": 1,
			"creation": [">=", self.since]}, pluck="name", order_by="creation")

	def held(self):
		return flt(qc_line.held_qty(sales_order_item=self.line.name), 3)

	def move_of(self, tool):
		moves = qc_line.qc_moves_of(TOOL, tool)
		self.assertEqual(len(moves), 1, moves)
		return moves[0]

	def decide(self, move, rows):
		"""Stock Transfer out of QC: rows = [(target warehouse, qty, pieces)]."""
		batch = frappe.db.get_value("Batch", self.batch, ["average_length", "section_weight"], as_dict=True)
		st = frappe.new_doc("Stock Transfer")
		st.company = COMPANY
		st.posting_date = nowdate()
		st.cost_center = "Rolling Division - MUPL"
		st.branch = "Rolling Division"
		st.source_warehouse = self.qi
		st.target_warehouse = rows[0][0]
		for target, qty, pieces in rows:
			st.append("transfer_item", {
				"item_code": self.line.item_code, "batch": self.batch, "qty": qty, "pieces": pieces,
				"length": flt(batch.average_length), "section_weight": flt(batch.section_weight),
				"source_warehouse": self.qi, "target_warehouse": target,
				"source_document_type": "Stock Entry", "source_document_name": move,
			})
		st.insert(ignore_permissions=True)
		st.submit()
		return st

	def piece_qty(self, pieces):
		return flt(self.FREE_QTY * pieces / self.FREE_PIECES, 3)


class TestReserveSendsQcLineToQc(ReserveCase):
	def test_reserve_moves_to_qc_without_a_reservation(self):
		before = po_line(self.line.so, self.line.name)
		result, new, shown = self.reserve(1)
		self.assertEqual(new, [])
		self.assertNotEqual((result or {}).get("status"), "no_eligible_items")
		tools = self.tools()
		self.assertEqual(len(tools), 1)
		move = frappe.get_doc("Stock Entry", self.move_of(tools[0]))
		self.assertEqual((move.purpose, move.qc_for_doctype, move.qc_for_name), ("Material Transfer", TOOL, tools[0]))
		self.assertEqual([(i.s_warehouse, i.t_warehouse, flt(i.qty, 3), cint(i.pieces), i.batch_no) for i in move.items],
			[(FG, self.qi, 1.0, 4, self.batch)])
		self.assertEqual(batch_qty(self.batch, self.qi), 1.0)
		self.assertEqual(batch_qty(self.batch, FG), flt(self.FREE_QTY - 1, 3))
		# Held for the line (MAD-134), not reserved.
		holds = qc_line.pending_holds(stock_entries=[move.name])
		self.assertEqual([(h.sales_order_item, flt(h.open_qty, 3), h.open_pieces) for h in holds], [(self.line.name, 1.0, 4)])
		# The user is told plainly, once.
		self.assertIn("Sent to Quality Inspection: Row #", shown)
		self.assertIn("reserved for the order when a Stock Transfer accepts it", shown)
		self.assertIn(tools[0], shown)
		self.assertEqual(shown.count("Sent to Quality Inspection:"), 1, shown)
		# PO Sheet: reserved and Under Inspection, as for the tool.
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["reserved_weight"] - before["reserved_weight"], 1.0, 3)
		self.assertAlmostEqual(row["pending_clr"] - before["pending_clr"], 1.0, 3)

	def test_preview_offers_a_qc_line(self):
		from madhav.madhav.monkey_patch.stock_reservation_entry import preview_reservation_rows

		rows = [{"sales_order_item": self.line.name, "warehouse": FG, "qty_to_reserve": 1, "conversion_factor": 1}]
		self.assertEqual([r.sales_order_item for r in preview_reservation_rows(self.so, rows)], [self.line.name])

	def test_reserve_from_a_qc_warehouse_is_refused(self):
		result, new, shown = self.reserve(1, warehouse=self.qi)
		self.assertEqual(new, [])
		self.assertEqual(result.get("status"), "no_eligible_items")
		self.assertEqual(self.tools(), [])
		self.assertIn("reserved only after QC acceptance", shown)

	def test_accept_part_reject_part(self):
		self.reserve(self.FREE_QTY)
		move = self.move_of(self.tools()[0])
		before = po_line(self.line.so, self.line.name)
		a_qty, r_qty = self.piece_qty(3), self.piece_qty(2)
		st = self.decide(move, [(FG, a_qty, 3), (REJECTED, r_qty, 2)])
		accepted = open_sres(voucher_detail_no=self.line.name, from_voucher_type=TOOL, warehouse=FG)
		self.assertEqual([flt(s.reserved_qty, 3) for s in accepted], [a_qty])
		self.assertFalse(open_sres(voucher_detail_no=self.line.name, warehouse=REJECTED))
		self.assertAlmostEqual(self.held(), flt(self.FREE_QTY - a_qty - r_qty, 3), 3)
		row = po_line(self.line.so, self.line.name)
		self.assertAlmostEqual(row["clearence"] - before["clearence"], a_qty, 3)
		self.assertAlmostEqual(row["after_clr_rejected"] - before["after_clr_rejected"], r_qty, 3)
		# The tool can't be cancelled while the decision stands.
		tool = frappe.get_doc(TOOL, self.tools()[0])
		with self.assertRaises(frappe.ValidationError) as caught:
			tool.cancel()
		self.assertIn(st.name, str(caught.exception))
		st.reload()
		st.cancel()
		self.assertFalse(open_sres(voucher_detail_no=self.line.name, from_voucher_type=TOOL, warehouse=FG))
		self.assertAlmostEqual(self.held(), self.FREE_QTY, 3)

	def test_cancel_the_tool_before_qc_puts_it_back(self):
		self.reserve(1)
		tool = frappe.get_doc(TOOL, self.tools()[0])
		move = self.move_of(tool.name)
		tool.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", move, "docstatus"), 2)
		self.assertEqual(batch_qty(self.batch, FG), self.FREE_QTY)
		self.assertEqual(batch_qty(self.batch, self.qi), 0)
		self.assertEqual(self.held(), 0)

	def test_cancel_the_move_to_qc_before_qc(self):
		# The Material Transfer itself cancelled: the stock is back and free,
		# nothing is held, and the line can be sent again.
		self.reserve(1)
		tool = self.tools()[0]
		move = frappe.get_doc("Stock Entry", self.move_of(tool))
		move.cancel()
		self.assertEqual(batch_qty(self.batch, FG), self.FREE_QTY)
		self.assertEqual(self.held(), 0)
		self.reserve(1)
		self.assertAlmostEqual(self.held(), 1.0, 3)
		# The first tool still cancels (its move is already cancelled).
		frappe.get_doc(TOOL, tool).cancel()
		self.assertAlmostEqual(self.held(), 1.0, 3)

	def test_partly_held_line_sends_only_what_is_left(self):
		# Enough stock for the whole line; 1 t is held in QC for it first.
		self.upload(rows=[dict(item_code=self.line.item_code, length=self.line.length_size,
			qty=flt(self.line.open_qty + 1, 3), pieces=self.FREE_PIECES * 4)])
		self.reserve(1)
		self.assertAlmostEqual(self.held(), 1.0, 3)
		# Asking for the whole line again sends only the rest.
		self.reserve(self.line.open_qty)
		self.assertAlmostEqual(self.held(), self.line.open_qty, 2)
		# Nothing left: refused, nothing moved.
		tools = len(self.tools())
		result, new, shown = self.reserve(1)
		self.assertEqual((new, len(self.tools())), ([], tools))
		self.assertEqual(result.get("status"), "no_eligible_items")
		self.assertIn("already reserved or Under Inspection", shown)

	def test_partly_reserved_line_sends_only_what_is_left(self):
		# 0.5 t reserved on the line while it had no QC; then QC is ticked.
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		_r, new, _s = self.reserve(0.5)
		self.assertEqual([flt(s.reserved_qty, 3) for s in new], [0.5])
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 1)
		self.upload(rows=[dict(item_code=self.line.item_code, length=self.line.length_size,
			qty=flt(self.line.open_qty + 1, 3), pieces=self.FREE_PIECES * 4)])
		self.reserve(self.line.open_qty)
		self.assertAlmostEqual(self.held(), flt(self.line.open_qty - 0.5, 3), 2)

	def test_line_without_qc_still_reserves(self):
		frappe.db.set_value("Sales Order Item", self.line.name, "quality_required", 0)
		_result, new, shown = self.reserve(1)
		self.assertEqual([(s.warehouse, flt(s.reserved_qty, 3)) for s in new], [(FG, 1.0)])
		self.assertEqual(self.tools(), [])
		self.assertNotIn("Sent to Quality Inspection", shown)


class TestReserveQcAndNonQcLines(ReserveCase):
	def test_qc_line_and_line_without_qc_in_one_reserve(self):
		other = frappe.db.sql(
			"""select soi.name, soi.item_code, soi.length_size, soi.idx from `tabSales Order Item` soi
			join tabItem i on i.name = soi.item_code
			where soi.parent = %s and soi.name != %s and i.has_batch_no = 1 and i.create_new_batch = 1
				and soi.length_size > 0 and soi.stock_qty - ifnull(soi.delivered_qty, 0) >= 1
				and not (soi.item_code = %s and abs(soi.length_size - %s) < 0.005)
				and (select count(*) from `tabSales Order Item` x where x.parent = soi.parent
					and x.item_code = soi.item_code and abs(x.length_size - soi.length_size) < 0.005) = 1
			order by soi.idx limit 1""",
			(self.so.name, self.line.name, self.line.item_code, self.line.length_size), as_dict=True,
		)
		if not other:
			self.skipTest("the QC order has no second open batch line")
		other = other[0]
		frappe.db.set_value("Sales Order Item", other.name, {"quality_required": 0, "reserve_stock": 1})
		free = self.upload(rows=[dict(item_code=other.item_code, length=other.length_size, qty=1.0, pieces=4)])
		_result, new, shown = self.reserve(1, lines=[self.line, frappe._dict(other)])
		# The line without QC is reserved in place; the QC line goes to QC.
		self.assertEqual([(s.voucher_detail_no, s.warehouse, flt(s.reserved_qty, 3)) for s in new],
			[(other.name, FG, 1.0)])
		self.assertEqual(len(self.tools()), 1)
		self.assertAlmostEqual(self.held(), 1.0, 3)
		self.assertEqual(batch_qty(free.items[0].batch_no, FG), 1.0)
		self.assertIn("Sent to Quality Inspection", shown)


class TestReserveStockOnSubmit(ReserveCase):
	def test_reserve_stock_on_submit_sends_qc_line_to_qc(self):
		# Sales Order "Reserve Stock" ticked: ERPNext reserves on submit (no
		# dialog). Lines without QC go through ERPNext's own call as before.
		from madhav.madhav.monkey_patch import stock_reservation_entry as sre_patch

		so = frappe.get_doc("Sales Order", self.line.so)
		seen = {}
		original = sre_patch._ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS

		def spy(sales_order, items_details=None, from_voucher_type=None, notify=True):
			if items_details is None:
				seen.update({i.name: cint(i.reserve_stock) for i in sales_order.items})
				return None  # the other lines: not this test's business
			return original(sales_order=sales_order, items_details=items_details,
				from_voucher_type=from_voucher_type, notify=notify)

		for i in so.items:
			i.reserve_stock = 1 if i.name == self.line.name else 0
			if i.name == self.line.name:
				i.warehouse = FG
		frappe.local.message_log = []
		with patch.object(sre_patch, "_ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS", spy):
			sre_patch.create_stock_reservation_entries_for_so_items(sales_order=so)
		self.assertEqual(seen[self.line.name], 0)  # left out of ERPNext's own call
		line = next(i for i in so.items if i.name == self.line.name)
		self.assertEqual(cint(line.reserve_stock), 1)  # the tick is kept
		self.assertFalse(open_sres(voucher_detail_no=self.line.name, creation=[">=", self.since]))
		self.assertEqual(len(self.tools()), 1)
		self.assertAlmostEqual(self.held(), min(self.FREE_QTY, self.line.open_qty), 3)
		self.assertIn("Sent to Quality Inspection", shown_messages())
