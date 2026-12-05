# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Work Order keeps the Production Plan's qty (team feedback 5, C1, 30 Nov 2026).

MFG-WO-2026-04982 was planned at 0.670 t; the mill made 1.064 t, and Finish
Work Order raised the Work Order to 1.064, so the plan figure was lost.
"""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import work_order as wo


class FakeWO(SimpleNamespace):
	meta = SimpleNamespace(has_field=lambda f: f == "planned_qty_from_pp")

	def get(self, key, default=None):
		return getattr(self, key, default)


class TestPlannedQtyFromProductionPlan(FrappeTestCase):
	def _set(self, doc, planned):
		with patch.object(wo.frappe.db, "get_value", return_value=planned) as gv:
			wo.set_planned_qty_from_production_plan(doc)
		return gv

	def test_work_order_from_a_plan_keeps_the_plan_qty(self):
		doc = FakeWO(production_plan_item="ppi-1", qty=0.67, planned_qty_from_pp=0)
		self._set(doc, 0.67)
		self.assertEqual(doc.planned_qty_from_pp, 0.67)

	def test_plan_qty_stays_when_the_work_order_is_raised(self):
		# Saved again after Finish Work Order raised Qty to 1.064: the plan figure stays 0.670.
		doc = FakeWO(production_plan_item="ppi-1", qty=1.064, planned_qty_from_pp=0.67)
		gv = self._set(doc, 1.064)
		self.assertEqual(doc.planned_qty_from_pp, 0.67)
		gv.assert_not_called()

	def test_work_order_without_a_plan_stays_blank(self):
		doc = FakeWO(production_plan_item=None, qty=5, planned_qty_from_pp=0)
		self._set(doc, None)
		self.assertEqual(doc.planned_qty_from_pp, 0)

	def test_validate_hook_sets_it(self):
		doc = FakeWO(production_plan_item="ppi-1", qty=0.67, planned_qty_from_pp=0, pieces=2, completed_pcs=0,
			produced_qty=0, db_set=lambda *a, **k: None)
		with patch.object(wo.frappe.db, "get_value", return_value=0.67):
			wo.validate(doc, "validate")
		self.assertEqual(doc.planned_qty_from_pp, 0.67)


class TestPlannedQtyField(FrappeTestCase):
	def test_field_is_shipped_read_only_after_qty(self):
		import json
		import os

		path = os.path.join(os.path.dirname(wo.__file__), "..", "fixtures", "custom_field.json")
		field = [f for f in json.load(open(path)) if f["name"] == "Work Order-planned_qty_from_pp"]
		self.assertEqual(len(field), 1)
		self.assertEqual((field[0]["insert_after"], field[0]["read_only"]), ("qty", 1))
