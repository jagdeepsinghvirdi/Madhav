# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-255 (team, 21 Dec 2026): For Mill (EXTRA) stock reserved by the Batch
Wise Reservation Tool for an order line without QC is moved to Finished
Goods RD on Submit (one Material Transfer per tool) and reserved there.
A QC line still goes to Quality Inspection; other warehouses are unchanged;
the Production Plan's For Mill Stock keeps its bars in For Mill.

Real stock on the local copy; every test rolls back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.utils import qc_line

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FOR_MILL = "For Mill (EXTRA) - MUPL"
FG_RD = "Finished Goods RD - MUPL"
TOOL = "Batch Wise Reservation Tool"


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


def find_case(warehouse, min_pieces=3, batches_needed=1, exclude_so=()):
	"""An open line without QC and free batches of its item in ``warehouse``
	that the line's allowance can take whole: (line, [batches])."""
	items = frappe.db.sql_list(
		"select item_code from tabBin where warehouse = %s and actual_qty > 0 order by actual_qty desc", warehouse
	)
	for item in items:
		lines = frappe.db.sql(
			"""select soi.parent so, soi.name line, soi.item_code, soi.qty
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where soi.item_code = %s and so.docstatus = 1 and so.company = %s
				and so.status not in ('Closed', 'Completed', 'On Hold')
				and ifnull(soi.quality_required, 0) = 0
				and soi.stock_qty > soi.delivered_qty * ifnull(soi.conversion_factor, 1)
			order by so.name desc""",
			(item, COMPANY),
			as_dict=True,
		)
		if not lines:
			continue
		batches = [b for b in bwrt.fetch_available_batches(item, warehouse) if cint(b["pieces"]) >= min_pieces]
		if len(batches) < batches_needed:
			continue
		for line in lines:
			if line.so in exclude_so:
				continue
			allowance = bwrt.get_so_line_allowance(line.so, line.line)
			total, picked = 0, []
			for b in batches:
				if total + flt(b["available_qty"]) <= allowance:
					picked.append(b)
					total += flt(b["available_qty"])
				if len(picked) == batches_needed:
					return line, picked
	return None


def batch_qty(batch, warehouse):
	return flt(frappe.db.sql(
		"""select sum(sbe.qty) from `tabSerial and Batch Entry` sbe
		join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
		where sbb.docstatus = 1 and sbb.is_cancelled = 0 and sbe.batch_no = %s and sbb.warehouse = %s""",
		(batch, warehouse),
	)[0][0], 3)


def tool_sres(tool, docstatus=1):
	return frappe.get_all(
		"Stock Reservation Entry",
		filters={"from_voucher_type": TOOL, "from_voucher_no": tool, "docstatus": docstatus},
		fields=["name", "warehouse", "reserved_qty", "voucher_detail_no"],
	)


def sb_entries(sre):
	return frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": sre, "parenttype": "Stock Reservation Entry"},
		fields=["batch_no", "qty", "warehouse", "pieces"],
	)


def tool_entries(tool):
	return frappe.get_all(
		"Stock Entry", filters={"qc_for_doctype": TOOL, "qc_for_name": tool}, fields=["name", "docstatus", "purpose"]
	)


class Mad255Case(FrappeTestCase):
	warehouse = FOR_MILL
	batches_needed = 1

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_reset_hooks()
		cls.case = find_case(cls.warehouse, batches_needed=cls.batches_needed)

	def setUp(self):
		_reset_hooks()
		if not frappe.get_meta("Stock Entry").has_field("qc_for_doctype"):
			self.skipTest("Stock Entry.qc_for_* is not on this site")
		if not self.case:
			self.skipTest(f"no free batch in {self.warehouse} for an open line without QC on this copy")
		self.line, self.batches = self.case
		qc_line.clear_cache()

	def tearDown(self):
		frappe.db.rollback()
		qc_line.clear_cache()

	def run(self, result=None):
		try:
			return super().run(result)
		finally:
			frappe.db.rollback()

	def stage(self, rows, warehouse=None):
		"""rows: [(batch dict, pieces)]; returns the saved tool."""
		warehouse = warehouse or self.warehouse
		t = frappe.new_doc(TOOL)
		t.company = COMPANY
		t.posting_date = today()
		t.sales_order = self.line.so
		t.warehouse = warehouse
		t.insert()
		for b, pieces in rows:
			qty = bwrt.qty_for_pieces(pieces, flt(b["available_qty"]), cint(b["pieces"]))
			bwrt.add_to_reservation_batches(
				t.name, self.line.so, self.line.line, self.line.item_code, self.line.item_code, b["batch"],
				qty, sales_order_item_qty=self.line.qty, pieces=pieces, warehouse=warehouse,
			)
		t.reload()
		return t


class TestForMillNonQcLine(Mad255Case):
	def test_moved_to_finished_goods_and_reserved_there(self):
		b = self.batches[0]
		pieces = cint(b["pieces"]) - 1
		qty = bwrt.qty_for_pieces(pieces, flt(b["available_qty"]), cint(b["pieces"]))
		fm_before, fg_before = batch_qty(b["batch"], FOR_MILL), batch_qty(b["batch"], FG_RD)
		frappe.clear_messages()
		t = self.stage([(b, pieces)])
		t.submit()

		sres = tool_sres(t.name)
		self.assertEqual([(s.warehouse, s.voucher_detail_no) for s in sres], [(FG_RD, self.line.line)])
		self.assertAlmostEqual(flt(sres[0].reserved_qty), qty, 3)
		entries = sb_entries(sres[0].name)
		self.assertEqual([(e.batch_no, e.warehouse, cint(e.pieces)) for e in entries], [(b["batch"], FG_RD, pieces)])

		moves = tool_entries(t.name)
		self.assertEqual(len(moves), 1)
		self.assertEqual((moves[0].purpose, moves[0].docstatus), ("Material Transfer", 1))
		rows = frappe.get_all(
			"Stock Entry Detail", filters={"parent": moves[0].name},
			fields=["s_warehouse", "t_warehouse", "batch_no", "qty", "pieces", "cost_center"],
		)
		self.assertEqual(
			[(r.s_warehouse, r.t_warehouse, r.batch_no, flt(r.qty, 3), cint(r.pieces)) for r in rows],
			[(FOR_MILL, FG_RD, b["batch"], flt(qty, 3), pieces)],
		)
		self.assertTrue(rows[0].cost_center)
		self.assertAlmostEqual(batch_qty(b["batch"], FOR_MILL), fm_before - qty, 3)
		self.assertAlmostEqual(batch_qty(b["batch"], FG_RD), fg_before + qty, 3)
		# Not a QC hold: nothing is Under Inspection for the line.
		self.assertEqual(qc_line.pending_holds(stock_entries=[moves[0].name], include_closed=True), [])
		# The reservation is counted where the stock now is.
		self.assertAlmostEqual(bwrt.get_batch_available_qty(self.line.item_code, FG_RD, b["batch"]), 0, 3)
		self.assertAlmostEqual(
			bwrt.get_batch_available_qty(self.line.item_code, FOR_MILL, b["batch"]),
			flt(b["available_qty"]) - qty, 3,
		)
		self.assertTrue(any(moves[0].name in str(m) for m in frappe.local.message_log))

	def test_cancel_takes_back_reservation_then_transfer(self):
		b = self.batches[0]
		fm_before, fg_before = batch_qty(b["batch"], FOR_MILL), batch_qty(b["batch"], FG_RD)
		t = self.stage([(b, cint(b["pieces"]))])
		t.submit()
		sre = tool_sres(t.name)[0].name
		move = tool_entries(t.name)[0].name

		t.reload()
		t.cancel()
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", sre, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Stock Entry", move, "docstatus"), 2)
		self.assertAlmostEqual(batch_qty(b["batch"], FOR_MILL), fm_before, 3)
		self.assertAlmostEqual(batch_qty(b["batch"], FG_RD), fg_before, 3)
		self.assertAlmostEqual(
			bwrt.get_batch_available_qty(self.line.item_code, FOR_MILL, b["batch"]), flt(b["available_qty"]), 3
		)

	def test_capped_row_moves_only_what_is_reserved(self):
		b = self.batches[0]
		t = self.stage([(b, cint(b["pieces"]))])
		half = bwrt.floor_qty(flt(b["available_qty"]) / 2, 3)
		with patch.object(bwrt, "get_so_line_allowance", return_value=half):
			t.submit()
		sres = tool_sres(t.name)
		self.assertEqual([s.warehouse for s in sres], [FG_RD])
		self.assertAlmostEqual(flt(sres[0].reserved_qty), half, 3)
		move = tool_entries(t.name)[0].name
		moved = frappe.get_all("Stock Entry Detail", filters={"parent": move}, fields=["qty", "pieces"])
		self.assertAlmostEqual(sum(flt(r.qty) for r in moved), half, 3)
		self.assertEqual(sum(cint(r.pieces) for r in moved), cint(sb_entries(sres[0].name)[0].pieces))
		# The rest of the batch stays free in For Mill.
		self.assertAlmostEqual(
			bwrt.get_batch_available_qty(self.line.item_code, FOR_MILL, b["batch"]),
			flt(b["available_qty"]) - half, 3,
		)

	def test_production_plan_for_mill_stock_stays_in_for_mill(self):
		b = self.batches[0]
		t = self.stage([(b, 1)])
		t.flags.keep_in_for_mill = True
		t.submit()
		self.assertEqual([s.warehouse for s in tool_sres(t.name)], [FOR_MILL])
		self.assertEqual(tool_entries(t.name), [])


class TestForMillTwoBatches(Mad255Case):
	batches_needed = 2

	def test_one_transfer_for_all_rows(self):
		b1, b2 = self.batches
		t = self.stage([(b1, 1), (b2, 1)])
		t.submit()
		sres = tool_sres(t.name)
		self.assertEqual(sorted(s.warehouse for s in sres), [FG_RD, FG_RD])
		moves = tool_entries(t.name)
		self.assertEqual(len(moves), 1)
		rows = frappe.get_all("Stock Entry Detail", filters={"parent": moves[0].name}, pluck="batch_no")
		self.assertEqual(sorted(rows), sorted([b1["batch"], b2["batch"]]))


class TestForMillQcLine(Mad255Case):
	"""A line with QC: to Quality Inspection and held there, as before."""

	def test_qc_line_goes_to_quality_inspection(self):
		frappe.db.set_value("Sales Order Item", self.line.line, "quality_required", 1)
		b = self.batches[0]
		t = self.stage([(b, 1)])
		t.submit()
		self.assertEqual(tool_sres(t.name), [])
		moves = qc_line.qc_moves_of(TOOL, t.name)
		self.assertEqual(len(moves), 1)
		targets = set(frappe.get_all("Stock Entry Detail", filters={"parent": moves[0]}, pluck="t_warehouse"))
		self.assertEqual(targets, {qc_line.qc_warehouse_for_line(COMPANY, self.line.line)})
		self.assertEqual(len(qc_line.pending_holds(stock_entries=moves)), 1)


class TestFinishedGoodsRow(Mad255Case):
	"""Stock already in Finished Goods RD: reserved there, nothing moves."""

	warehouse = FG_RD

	def test_reserved_in_place(self):
		b = self.batches[0]
		t = self.stage([(b, 1)])
		t.submit()
		self.assertEqual([s.warehouse for s in tool_sres(t.name)], [FG_RD])
		self.assertEqual(tool_entries(t.name), [])
