# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team answer 2.3 (1 Dec 2026): Qty To Manufacture stays at the plan figure
when the mill makes more, inside ERPNext's over-production allowance; the
patch puts the Work Orders raised since 7 Nov back. Real-data checks:
tools/fb6_wo_qty_back_to_plan.py in the project notes."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.doctype.finish_work_order import finish_work_order as fwo

WO = "madhav.madhav.override.work_order"


class TestQtyNeeded(FrappeTestCase):
	def test_extra_inside_the_allowance_keeps_the_plan(self):
		# MFG-WO-2026-04982: planned 0.670, made 1.064, allowance 100 %.
		self.assertEqual(fwo.qty_needed_to_cover_fg(0.67, 0, 1.064, overproduction_pct=100), 0.67)
		# MFG-WO-2026-05123: 0.990 planned, made in two rows, 1.0 then 0.657.
		self.assertEqual(fwo.qty_needed_to_cover_fg(0.99, 1.0, 0.657, overproduction_pct=100), 0.99)
		# Exactly at the limit.
		self.assertEqual(fwo.qty_needed_to_cover_fg(0.5, 0, 1.0, overproduction_pct=100), 0.5)

	def test_past_the_allowance_raises_only_as_far_as_needed(self):
		# MFG-WO-2026-02374: 0.06 planned, one bar of 0.142 (237 %).
		needed = fwo.qty_needed_to_cover_fg(0.06, 0, 0.142, overproduction_pct=100)
		self.assertEqual(needed, 0.071)
		self.assertGreaterEqual(needed * 2, 0.142)
		needed = fwo.qty_needed_to_cover_fg(0.5, 0, 1.001, overproduction_pct=100)
		self.assertEqual(needed, 0.501)  # rounded up, never below what ERPNext needs

	def test_no_allowance_is_the_earlier_rule(self):
		self.assertEqual(fwo.qty_needed_to_cover_fg(0.2, 0, 0.218, overproduction_pct=0), 0.218)
		self.assertEqual(fwo.qty_needed_to_cover_fg(1.0, 0.5, 0.52, overproduction_pct=0), 1.02)


class TestEnsureWorkOrderCoversFg(FrappeTestCase):
	def run_ensure(self, qty, produced, fg, pct):
		db = MagicMock()
		db.get_value.side_effect = lambda d, n, f, *a, **k: (
			"line-1" if f == "sales_order_item" else SimpleNamespace(qty=qty, produced_qty=produced))
		with patch.object(fwo.frappe, "db", db), \
			patch.object(fwo, "get_overproduction_pct", return_value=pct, create=True), \
			patch(f"{WO}.recount_line_work_order_qty") as recount:
			fwo.ensure_work_order_covers_fg("MFG-WO-1", fg)
		return db, recount

	def test_no_raise_inside_the_allowance(self):
		db, recount = self.run_ensure(0.67, 0, 1.064, 100)
		db.set_value.assert_not_called()
		recount.assert_not_called()

	def test_raise_past_the_allowance(self):
		db, recount = self.run_ensure(0.06, 0, 0.142, 100)
		db.set_value.assert_called_once_with("Work Order", "MFG-WO-1", "qty", 0.071, update_modified=False)
		recount.assert_called_once_with("line-1")

	def test_reads_the_manufacturing_setting(self):
		self.assertEqual(
			fwo.get_overproduction_pct(),
			flt(frappe.db.get_single_value("Manufacturing Settings", "overproduction_percentage_for_work_order")),
		)


class TestPatchBackToPlan(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_raised_work_orders_go_back_to_their_plan(self):
		from madhav.patches.v1_0 import work_order_qty_back_to_plan as p

		raised = p.raised_work_orders()
		if not raised:
			self.skipTest("no raised Work Orders on this site")
		before = {w.name: frappe.db.get_value("Work Order", w.name, ["status", "produced_qty"], as_dict=True)
			for w in raised}
		p.execute()
		for w in raised:
			now = frappe.db.get_value("Work Order", w.name,
				["qty", "planned_qty_from_pp", "produced_qty", "status", "pending_qty"], as_dict=True)
			self.assertEqual(flt(now.qty, 3), flt(now.planned_qty_from_pp, 3), w.name)
			self.assertEqual((now.status, flt(now.produced_qty)), (before[w.name].status, flt(before[w.name].produced_qty)))
			self.assertEqual(flt(now.pending_qty), 0)
		self.assertEqual(p.raised_work_orders(), [])
		# The order line's Work Order Qty follows the Work Order.
		line = next(w.sales_order_item for w in raised if w.sales_order_item)
		from madhav.madhav.override.work_order import line_work_order_qty

		self.assertAlmostEqual(
			flt(frappe.db.get_value("Sales Order Item", line, "work_order_qty")), flt(line_work_order_qty(line)), places=3)
