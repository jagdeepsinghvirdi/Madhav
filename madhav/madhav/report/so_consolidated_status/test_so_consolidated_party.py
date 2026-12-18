# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-245 (team feedback 18, 18 Dec 2026): SO Consolidated Status "Summarize Party-Wise": one row per party,
"excluding individual item-level and Sales Order-level details", for MD sir's overview."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.so_consolidated_status import so_consolidated_status as report


class TestPartyWise(FrappeTestCase):
	def test_one_row_per_party_with_the_order_sums(self):
		cols, orders = report.execute({"order_status": "Incomplete"})
		if not orders:
			self.skipTest("no open orders on this site")
		cols, parties = report.execute({"order_status": "Incomplete", "summarize_party_wise": 1})
		self.assertEqual([c["fieldname"] for c in cols],
			["party_name", "customer", "orders", "order_qty", "ready_qty", "dispatch_qty", "balance_qty"])
		self.assertNotIn("sales_order", [c["fieldname"] for c in cols])
		keys = {o.get("customer") or o.get("party_name") for o in orders}
		self.assertEqual(len(parties), len(keys))
		self.assertEqual(sum(p["orders"] for p in parties), len(orders))
		for f in ("order_qty", "ready_qty", "dispatch_qty", "balance_qty"):
			self.assertAlmostEqual(sum(flt(p[f]) for p in parties), sum(flt(o.get(f)) for o in orders), places=3)
		# largest balance first
		balances = [flt(p["balance_qty"]) for p in parties]
		self.assertEqual(balances, sorted(balances, reverse=True))

	def test_filter_on_the_report(self):
		import json, os

		js = open(os.path.join(os.path.dirname(report.__file__), "so_consolidated_status.js")).read()
		self.assertIn('fieldname: "summarize_party_wise"', js)

	def test_sums_on_stand_in_orders(self):
		orders = [frappe._dict(customer="C1", party_name="A", order_qty=10, ready_qty=2, dispatch_qty=4, balance_qty=6),
			frappe._dict(customer="C1", party_name="A", order_qty=5, ready_qty=1, dispatch_qty=0, balance_qty=5),
			frappe._dict(customer="C2", party_name="B", order_qty=30, ready_qty=0, dispatch_qty=0, balance_qty=30)]
		rows = report.summarize_by_party(orders)
		self.assertEqual([(r["customer"], r["orders"], r["order_qty"], r["balance_qty"]) for r in rows],
			[("C2", 1, 30, 30), ("C1", 2, 15, 11)])
