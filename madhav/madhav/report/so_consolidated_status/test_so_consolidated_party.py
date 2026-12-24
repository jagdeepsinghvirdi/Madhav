# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-245 (team feedback 18, 18 Dec 2026): SO Consolidated Status "Summarize Party-Wise": one row per party,
"excluding individual item-level and Sales Order-level details", for MD sir's overview.

Team feedback 20 (20 Dec 2026): Ready Qty is the PO Sheet's RFD Qty (stock reserved from For Mill counts,
QC rejections do not), and Balance Qty follows the PO Sheet's lines: an over-dispatched line's negative
balance must not reduce the party's pending total."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import sales_status
from madhav.madhav.report.po_sheet.test_po_sheet import SO, FakeBulk, fb7_line, fb7_pwo, fb7_rows, fb7_sre
from madhav.madhav.report.so_consolidated_status import so_consolidated_status as report


def po_line(**k):
	base = dict(customer="C1", party_name="A", sales_order="SO-1", so_status="To Deliver and Bill", pcs=0,
		total_weight=10.0, ready_weight=0.0, rfd=0.0, dispatch_weight=0.0, balance_weight=10.0, balance_pcs=0)
	base.update(k)
	return frappe._dict(base)


def fb20_lines():
	"""PO Sheet rows built by the PO Sheet's own code (po_sheet._build_rows on stand-in data) for one order:

	L1: 10 t ordered, 8 t made, 1 t of it rejected in QC, 3 t reserved from For Mill, 4 t dispatched.
	    Ready 8, RFD 8 + 3 - 1 - 4 = 6, balance 6.
	L2: 5 t ordered, nothing made, 5.5 t dispatched (over-dispatched): balance and RFD 0 (were -0.5 and -5.5 until 22 Dec).
	"""
	wo = frappe._dict(name="WO-1", sales_order=SO.name, production_item="FG-1", sales_order_item="L1")
	bulk = FakeBulk(
		[fb7_line("L1", qty=10), fb7_line("L2", item="FG-2", qty=5)],
		work_orders=[wo], pwo=[fb7_pwo("P1", ready_qty=8, work_order="WO-1")],
		wo_se={"WO-1": ["SE-1"]}, rejected_by_se={"SE-1": 1},
		sre=[fb7_sre("L1", "For Mill - T", 3)],
		dispatch={"L1": (0, 4), "L2": (0, 5.5)},
	)
	return fb7_rows(bulk)


class TestPartyWise(FrappeTestCase):
	def test_one_row_per_party_from_the_po_sheet_lines(self):
		# Real data on this site: the same filters as the order view.
		filters = {"order_status": "Incomplete"}
		cols, orders = report.execute(filters)
		if not orders:
			self.skipTest("no open orders on this site")
		cols, parties = report.execute({**filters, "summarize_party_wise": 1})
		self.assertEqual([c["fieldname"] for c in cols],
			["party_name", "customer", "orders", "order_qty", "ready_qty", "dispatch_qty", "balance_qty"])
		self.assertNotIn("sales_order", [c["fieldname"] for c in cols])
		keys = {o.get("customer") or o.get("party_name") for o in orders}
		self.assertEqual(len(parties), len(keys))
		self.assertEqual(sum(p["orders"] for p in parties), len(orders))
		for f in ("order_qty", "dispatch_qty"):
			self.assertAlmostEqual(sum(flt(p[f]) for p in parties), sum(flt(o.get(f)) for o in orders), places=3)

		# Ready = the PO Sheet's RFD Qty, Balance = its SO Balance Qty, line by line, for the same orders.
		kept = {o.sales_order for o in orders}
		lines = [r for r in sales_status.po_sheet_lines(filters, open_orders_only=True) if r["sales_order"] in kept]
		want = {}
		for r in lines:
			w = want.setdefault(r["customer"], [0.0, 0.0])
			w[0] += max(0, flt(r["rfd"]))
			w[1] += max(0, flt(r["balance_weight"]))
		for p in parties:
			self.assertAlmostEqual(p["ready_qty"], want[p["customer"]][0], places=6, msg=p["customer"])
			self.assertAlmostEqual(p["balance_qty"], want[p["customer"]][1], places=6, msg=p["customer"])
		# largest balance first
		balances = [flt(p["balance_qty"]) for p in parties]
		self.assertEqual(balances, sorted(balances, reverse=True))

		# MAD-245 (21 Dec 2026): the order rows (tick off) carry the same figures: RFD QTY and Balance of an
		# order are its PO Sheet lines' RFD Qty and SO Balance Qty, and they add up to the party rows.
		per_order = {}
		for r in lines:
			w = per_order.setdefault(r["sales_order"], [0.0, 0.0])
			w[0] += max(0, flt(r["rfd"]))
			w[1] += max(0, flt(r["balance_weight"]))
		by_party = {}
		for o in orders:
			self.assertAlmostEqual(o.ready_qty, per_order[o.sales_order][0], places=6, msg=o.sales_order)
			self.assertAlmostEqual(o.balance_qty, per_order[o.sales_order][1], places=6, msg=o.sales_order)
			t = by_party.setdefault(o.customer, [0.0, 0.0, 0.0, 0.0])
			for i, f in enumerate(("order_qty", "ready_qty", "dispatch_qty", "balance_qty")):
				t[i] += flt(o.get(f))
		for p in parties:
			for i, f in enumerate(("order_qty", "ready_qty", "dispatch_qty", "balance_qty")):
				self.assertAlmostEqual(p[f], by_party[p["customer"]][i], places=6, msg=(p["customer"], f))

	def test_filter_on_the_report(self):
		import os

		js = open(os.path.join(os.path.dirname(report.__file__), "so_consolidated_status.js")).read()
		self.assertIn('fieldname: "summarize_party_wise"', js)

	def _fb20_party(self):
		lines = fb20_lines()
		by_line = {r["sales_order_item"]: r for r in lines}
		# The PO Sheet's own figures, as the team sees them.
		self.assertAlmostEqual(by_line["L1"]["ready_weight"], 8, 6)
		self.assertAlmostEqual(by_line["L1"]["rfd"], 6, 6)
		self.assertAlmostEqual(by_line["L1"]["balance_weight"], 6, 6)
		self.assertAlmostEqual(by_line["L2"]["balance_weight"], 0, 6)  # never below 0 (team, 22 Dec)
		with patch.object(sales_status, "po_sheet_lines", return_value=lines):
			cols, rows = report.execute({"order_status": "Incomplete", "summarize_party_wise": 1})
		self.assertEqual(len(rows), 1)
		p = rows[0]
		self.assertEqual((p["customer"], p["orders"]), ("CUST-1", 1))
		self.assertAlmostEqual(p["order_qty"], 15, 6)
		self.assertAlmostEqual(p["dispatch_qty"], 9.5, 6)
		return p

	def test_ready_is_the_po_sheets_rfd(self):
		# RFD (with the For Mill reservation, without the QC rejection), not Ready 8.
		self.assertAlmostEqual(self._fb20_party()["ready_qty"], 6, 6)

	def test_over_dispatched_line_does_not_reduce_the_balance(self):
		# L1's 6 t still pending; L2's 0.5 t sent beyond its qty does not take it down to 5.5.
		self.assertAlmostEqual(self._fb20_party()["balance_qty"], 6, 6)

	def test_order_view_shows_the_po_sheets_rfd_and_balance(self):
		# MAD-245 (21 Dec 2026): tick off, the same order: RFD 6 (not Ready 8), balance 6 (not 15 - 9.5 = 5.5).
		lines = fb20_lines()
		with patch.object(sales_status, "po_sheet_lines", return_value=lines):
			cols, rows = report.execute({"order_status": "Incomplete"})
			party = report.execute({"order_status": "Incomplete", "summarize_party_wise": 1})[1][0]
		self.assertEqual(len(rows), 1)
		o = rows[0]
		self.assertAlmostEqual(o.order_qty, 15, 6)
		self.assertAlmostEqual(o.dispatch_qty, 9.5, 6)
		self.assertAlmostEqual(o.ready_qty, 6, 6)
		self.assertAlmostEqual(o.balance_qty, 6, 6)
		for f in ("order_qty", "ready_qty", "dispatch_qty", "balance_qty"):
			self.assertAlmostEqual(party[f], o[f], 6, f)

	def test_column_is_named_rfd_qty_in_both_views(self):
		for party_wise in (0, 1):
			with patch.object(sales_status, "po_sheet_lines", return_value=[]):
				cols = report.execute({"order_status": "Incomplete", "summarize_party_wise": party_wise})[0]
			col = next(c for c in cols if c["fieldname"] == "ready_qty")
			self.assertEqual(col["label"], "RFD QTY", party_wise)
			self.assertNotIn("Ready Qty", [c["label"] for c in cols])

	def test_sums_on_stand_in_lines(self):
		lines = [
			po_line(customer="C1", party_name="A", sales_order="SO-1", total_weight=10, rfd=2, ready_weight=5,
				dispatch_weight=4, balance_weight=6),
			po_line(customer="C1", party_name="A", sales_order="SO-1", total_weight=3, rfd=-0.2, ready_weight=0,
				dispatch_weight=3.2, balance_weight=-0.2),
			po_line(customer="C1", party_name="A", sales_order="SO-2", total_weight=5, rfd=1, ready_weight=1,
				dispatch_weight=0, balance_weight=5),
			po_line(customer="C2", party_name="B", sales_order="SO-3", total_weight=30, rfd=0, ready_weight=0,
				dispatch_weight=0, balance_weight=30),
		]
		rows = report.summarize_by_party(lines)
		self.assertEqual([(r["customer"], r["orders"], r["order_qty"], r["dispatch_qty"]) for r in rows],
			[("C2", 1, 30, 0), ("C1", 2, 18, 7.2)])
		self.assertAlmostEqual(rows[1]["ready_qty"], 3, 6)
		self.assertAlmostEqual(rows[1]["balance_qty"], 11, 6)

	def test_only_the_orders_the_status_filter_keeps(self):
		lines = [
			po_line(sales_order="SO-OPEN", balance_weight=4, balance_pcs=0, rfd=1),
			po_line(sales_order="SO-DONE", balance_weight=0, balance_pcs=0, rfd=0, dispatch_weight=10),
		]
		with patch.object(sales_status, "po_sheet_lines", return_value=lines):
			rows = report.execute({"order_status": "Incomplete", "summarize_party_wise": 1})[1]
		self.assertEqual((rows[0]["orders"], rows[0]["order_qty"], rows[0]["balance_qty"]), (1, 10, 4))
