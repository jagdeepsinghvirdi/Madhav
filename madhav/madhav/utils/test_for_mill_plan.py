# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""For Mill stock in the Production Plan (team feedback 11, C4; MAD-177).

Real For Mill (EXTRA) stock on the local copy; every test rolls back. The
plan is made as the planner makes it: Get Items on a Sales Order, saved as
a draft, then the For Mill Stock list.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.override import production_plan as ppm
from madhav.madhav.utils import for_mill_plan as fm

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def find_line(qc=None, longer=True, assorted=False, min_pieces=6, exclude=()):
	"""An open line with something left to plan and a free For Mill batch that
	fits it (longer: a bar longer than the order's length)."""
	warehouse = fm.for_mill_warehouse(COMPANY)
	items = frappe.db.sql_list(
		"select item_code from tabBin where warehouse = %s and actual_qty > 0 order by actual_qty desc",
		warehouse,
	)
	for item in items:
		lines = frappe.db.sql(
			"""select soi.name, soi.parent so, soi.item_code, soi.length_size, soi.pieces,
				ifnull(soi.assorted_length, '') assorted_length, ifnull(soi.quality_required, 0) qc
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where soi.item_code = %s and so.docstatus = 1 and so.company = %s
				and so.status not in ('Closed', 'Completed', 'On Hold') and soi.is_manufacture = 1
				and soi.qty > soi.delivered_qty and soi.pieces > 0""",
			(item, COMPANY),
			as_dict=True,
		)
		for line in lines:
			if line.so in exclude or line.name in exclude:
				continue
			if qc is not None and cint(line.qc) != cint(qc):
				continue
			if assorted != bool(line.assorted_length.strip()):
				continue
			qty_left, pieces_left, _has = fm.line_left(line.name)
			if qty_left <= 0.5 or pieces_left < min_pieces:
				continue
			batches = [
				b for b in fm.batches_for_line(item, warehouse, line.name)
				if b.pieces >= 2 and (b.longer or not longer)
			]
			if batches:
				line.batch = batches[0]
				line.pieces_left = pieces_left
				line.qty_left = qty_left
				return line
	return None


def draft_plan(sales_order):
	pp = frappe.new_doc("Production Plan")
	pp.company = COMPANY
	pp.posting_date = nowdate()
	pp.get_items_from = "Sales Order"
	pp.append("sales_orders", {"sales_order": sales_order})
	pp.get_items()
	pp.insert()
	return pp


def plan_row(pp, line):
	return next((r for r in pp.po_items if r.sales_order_item == line), None)


def reservations(line):
	return frappe.get_all(
		"Stock Reservation Entry",
		filters={"voucher_detail_no": line, "docstatus": 1, "from_voucher_type": "Batch Wise Reservation Tool"},
		fields=["name", "warehouse", "reserved_qty", "from_voucher_no"],
	)


class ForMillCase(FrappeTestCase):
	qc = 0
	longer = True
	assorted = False

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_reset_hooks()
		cls.line = find_line(qc=cls.qc, longer=cls.longer, assorted=cls.assorted)

	def setUp(self):
		_reset_hooks()
		if not self.line:
			self.skipTest("no open line with For Mill stock that fits it on this copy")
		self.pp = draft_plan(self.line.so)
		self.row = plan_row(self.pp, self.line.name)
		self.assertIsNotNone(self.row, "Get Items gave no row for the line")

	def tearDown(self):
		frappe.db.rollback()

	def reserve(self, pieces, batch=None):
		return fm.reserve_for_mill_stock(
			self.pp.name, [{"row": self.row.name, "batch_no": (batch or self.line.batch).batch_no, "pieces": pieces}]
		)


class TestForMillList(ForMillCase):
	def test_lists_same_item_at_the_length_or_longer(self):
		data = fm.get_for_mill_stock(self.pp.name)
		row = next(r for r in data.rows if r.row == self.row.name)
		so_length = flt(frappe.db.get_value("Sales Order Item", self.line.name, "length_size"))
		self.assertTrue(row.batches)
		for b in row.batches:
			self.assertGreaterEqual(b.length, so_length - 0.005)
			self.assertEqual(frappe.db.get_value("Batch", b.batch_no, "item"), self.line.item_code)
			self.assertGreater(b.pieces, 0)
			self.assertIsNotNone(b.age_days)
			self.assertEqual(b.longer, cint(b.length > so_length + 0.005))
		self.assertTrue(any(b.longer for b in row.batches))

	def test_shorter_batch_is_not_offered(self):
		warehouse = fm.for_mill_warehouse(COMPANY)
		so_length = flt(frappe.db.get_value("Sales Order Item", self.line.name, "length_size"))
		shorter = [
			r for r in bwrt.fetch_available_batches(self.line.item_code, warehouse)
			if 0 < flt(r["length"]) < so_length - 0.005 and cint(r["pieces"]) > 0
		]
		offered = {b.batch_no for b in fm.batches_for_line(self.line.item_code, warehouse, self.line.name)}
		for r in shorter:
			self.assertNotIn(r["batch"], offered)
		if shorter:
			with self.assertRaises(frappe.ValidationError):
				fm.reserve_for_mill_stock(self.pp.name, [{"row": self.row.name, "batch_no": shorter[0]["batch"], "pieces": 1}])

	def test_only_a_draft_plan(self):
		self.pp.submit()
		with self.assertRaises(frappe.ValidationError):
			fm.get_for_mill_stock(self.pp.name)


class TestForMillReserve(ForMillCase):
	def test_longer_bar_reserved_and_plan_row_lowered(self):
		b = self.line.batch
		pieces = min(b.pieces, self.line.pieces_left) - 1
		before_pieces = cint(self.row.pieces)
		res = self.reserve(pieces)
		self.assertEqual(len(res.tools), 1)
		tool = frappe.get_doc("Batch Wise Reservation Tool", res.tools[0])
		self.assertEqual(tool.docstatus, 1)
		self.assertEqual(
			[(r.batch_no, cint(r.reserved_pieces), r.sales_order_item) for r in tool.reservation_batches],
			[(b.batch_no, pieces, self.line.name)],
		)
		sres = reservations(self.line.name)
		self.assertEqual([s.warehouse for s in sres if s.from_voucher_no == tool.name], [fm.for_mill_warehouse(COMPANY)])
		reserved_qty = sum(flt(s.reserved_qty) for s in sres if s.from_voucher_no == tool.name)
		self.assertAlmostEqual(reserved_qty, bwrt.qty_for_pieces(pieces, b.qty, b.pieces), 3)
		# The plan row now has what Get Items would give.
		self.pp.reload()
		row = plan_row(self.pp, self.line.name)
		self.assertEqual(cint(row.pieces), before_pieces - pieces)
		self.assertAlmostEqual(flt(row.planned_qty), ppm.get_remaining_unreserved_stock_qty(self.line.name), 3)
		change = res.changes[0]
		self.assertEqual((change.pieces_before, change.pieces_after, change.longer), (before_pieces, before_pieces - pieces, 1))

	def test_bars_stay_in_for_mill(self):
		# MAD-255 moves the tool's For Mill stock to Finished Goods RD; the
		# plan's longer bars are to be cut down and stay in For Mill.
		res = self.reserve(1)
		sres = [s for s in reservations(self.line.name) if s.from_voucher_no == res.tools[0]]
		self.assertEqual([s.warehouse for s in sres], [fm.for_mill_warehouse(COMPANY)])
		self.assertFalse(
			frappe.get_all("Stock Entry", filters={"qc_for_doctype": "Batch Wise Reservation Tool", "qc_for_name": res.tools[0]})
		)

	def test_nothing_without_a_tick(self):
		with self.assertRaises(frappe.ValidationError):
			fm.reserve_for_mill_stock(self.pp.name, [])
		with self.assertRaises(frappe.ValidationError):
			fm.reserve_for_mill_stock(self.pp.name, [{"row": self.row.name, "batch_no": self.line.batch.batch_no, "pieces": 0}])
		self.assertFalse([s for s in reservations(self.line.name) if s.warehouse == fm.for_mill_warehouse(COMPANY)])

	def test_more_pieces_than_the_line_needs_refused(self):
		with patch.object(fm, "line_left", return_value=(self.line.qty_left, 1, True)):
			with self.assertRaises(frappe.ValidationError) as e:
				self.reserve(2)
		self.assertIn("pieces left to plan", str(e.exception))

	def test_more_weight_than_plan_and_allowance_refused(self):
		# Longer bars weigh more than the pieces they give: within the order's
		# 20 % that is fine, beyond it not.
		b = self.line.batch
		weight = bwrt.qty_for_pieces(2, b.qty, b.pieces)
		with patch.object(fm, "line_left", return_value=(weight / 2, 50, True)), patch.object(
			bwrt, "get_remaining_tolerance_qty", return_value=0
		):
			with self.assertRaises(frappe.ValidationError) as e:
				self.reserve(2)
		self.assertIn("over-reservation allowance", str(e.exception))
		with patch.object(fm, "line_left", return_value=(weight / 2, 50, True)), patch.object(
			bwrt, "get_remaining_tolerance_qty", return_value=weight
		):
			self.assertTrue(self.reserve(2).tools)

	def test_more_pieces_than_the_batch_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.reserve(self.line.batch.pieces + 1)

	def test_cancel_the_plan_keeps_the_reservation(self):
		res = self.reserve(1)
		self.pp.reload()
		self.pp.submit()
		frappe.message_log = []
		self.pp.cancel()
		self.assertEqual(frappe.db.get_value("Batch Wise Reservation Tool", res.tools[0], "docstatus"), 1)
		self.assertTrue([s for s in reservations(self.line.name) if s.from_voucher_no == res.tools[0]])
		self.assertTrue(any(res.tools[0] in str(m) for m in frappe.message_log))
		self.assertEqual(fm.tools_made_from(self.pp.name), res.tools)

	def test_cancel_the_tool_gives_the_plan_back(self):
		before = (ppm.get_remaining_unreserved_stock_qty(self.line.name), fm.line_left(self.line.name)[1])
		res = self.reserve(2)
		self.assertLess(fm.line_left(self.line.name)[1], before[1])
		frappe.get_doc("Batch Wise Reservation Tool", res.tools[0]).cancel()
		self.assertEqual((ppm.get_remaining_unreserved_stock_qty(self.line.name), fm.line_left(self.line.name)[1]), before)

	def test_partly_planned_line_can_still_reserve(self):
		# An earlier plan took part of the line and its production is
		# reserved: the tool alone would only fill that earlier plan's bucket.
		so_qty = flt(frappe.db.get_value("Sales Order Item", self.line.name, "stock_qty"))
		frappe.db.set_value("Sales Order Item", self.line.name, "production_plan_qty", 0.001)
		with patch.object(bwrt, "get_tolerance_pool", return_value=0):
			plain = bwrt.get_so_line_allowance(self.line.so, self.line.name)
			with fm.outside_plan_bucket():
				widened = bwrt.get_so_line_allowance(self.line.so, self.line.name)
			self.assertLessEqual(plain, 0.001)
			self.assertGreater(widened, plain)
			self.assertLessEqual(widened, so_qty)
			self.assertTrue(self.reserve(1).tools)


class TestForMillOnQcLine(ForMillCase):
	"""QC rules apply: the bars go to Quality Inspection and are held there."""

	@classmethod
	def setUpClass(cls):
		super(ForMillCase, cls).setUpClass()
		_reset_hooks()
		cls.line = find_line(qc=1, longer=False, assorted=False) or find_line(qc=1, longer=False, assorted=True)

	def test_reserved_on_hold_in_quality_inspection(self):
		from madhav.madhav.utils import qc_line

		res = self.reserve(1)
		qi = qc_line.qc_warehouse_for_line(COMPANY, self.line.name)
		# MAD-134 (fb11/reserve-qc): no reservation until QC accepts; the
		# stock is moved to Quality Inspection and held there for the line.
		sres = [s for s in reservations(self.line.name) if s.from_voucher_no == res.tools[0]]
		self.assertEqual(sres, [])
		moves = qc_line.qc_moves_of("Batch Wise Reservation Tool", res.tools[0])
		self.assertEqual(len(moves), 1)
		targets = frappe.get_all("Stock Entry Detail", filters={"parent": moves[0]}, pluck="t_warehouse")
		self.assertEqual(set(targets), {qi})
