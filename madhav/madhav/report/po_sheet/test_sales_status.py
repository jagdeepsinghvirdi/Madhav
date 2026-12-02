# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team report formats (30 Nov 2026): PO Sheet Complete / Incomplete and sorting,
SO Consolidated Status, FG Pending To Roll and Pending Sales Order Sheet."""

import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet, sales_status


def line(**k):
	base = dict(customer="C1", party_name="Party 1", sales_order="SO-1", so_status="To Deliver and Bill",
		so_date=datetime.date(2026, 10, 1), po_no="PO-1", po_date=datetime.date(2026, 9, 1),
		section="A 120X120X12", grade="MS TESTED BR", length=9.5, delivery_date=None,
		total_weight=10.0, ready_weight=6.0, dispatch_weight=4.0, balance_weight=6.0, balance_pcs=20,
		pending_ready_pc=10, pending_ready_weight=4.0)
	base.update(k)
	return frappe._dict(base)


class TestOrderStatus(FrappeTestCase):
	def test_complete_means_nothing_left_or_order_closed(self):
		self.assertFalse(po_sheet.line_is_complete(line()))
		self.assertTrue(po_sheet.line_is_complete(line(balance_weight=0, balance_pcs=0)))
		self.assertTrue(po_sheet.line_is_complete(line(balance_weight=-0.2, balance_pcs=-1)))  # over-delivered
		self.assertFalse(po_sheet.line_is_complete(line(balance_weight=0, balance_pcs=2)))  # bars still to send
		self.assertTrue(po_sheet.line_is_complete(line(so_status="Closed")))
		self.assertTrue(po_sheet.line_is_complete(line(so_status="Completed")))

	def test_filter(self):
		rows = [line(sales_order="A"), line(sales_order="B", so_status="Closed")]
		self.assertEqual([r.sales_order for r in po_sheet.filter_by_order_status(rows, "Incomplete")], ["A"])
		self.assertEqual([r.sales_order for r in po_sheet.filter_by_order_status(rows, "Complete")], ["B"])
		self.assertEqual(len(po_sheet.filter_by_order_status(rows, "")), 2)


class TestGetDataOrderQuery(FrappeTestCase):
	def _query(self, filters):
		seen = {}
		real = frappe.get_all

		def fake(doctype, *a, **k):
			if doctype == "Sales Order":
				seen.update(k)
				return []
			return real(doctype, *a, **k)

		with patch.object(po_sheet.frappe, "get_all", side_effect=fake):
			po_sheet.get_data(filters)
		return seen

	def test_sorted_by_order_date_then_number(self):
		self.assertEqual(self._query({})["order_by"], "transaction_date asc, name asc")
		self.assertEqual(self._query({"sort_by": "Sales Order No"})["order_by"], "name asc")

	def test_incomplete_skips_closed_orders_up_front(self):
		self.assertEqual(self._query({"order_status": "Incomplete"})["filters"]["status"],
			["not in", ["Completed", "Closed"]])
		self.assertNotIn("status", self._query({"order_status": "Complete"})["filters"])

	def test_new_reports_read_submitted_orders_only(self):
		self.assertEqual(self._query({"submitted_only": 1})["filters"]["docstatus"], 1)
		# PO Sheet itself: drafts still show, cancelled orders never (2 Dec 2026).
		self.assertEqual(self._query({})["filters"]["docstatus"], ["!=", 2])


class TestPoSheetLines(FrappeTestCase):
	def test_forwards_filters_and_asks_for_one_row_per_line(self):
		with patch.object(po_sheet, "get_data", return_value=[]) as gd:
			sales_status.po_sheet_lines({"party_name": ["C1"], "show_batch_wise": 1, "order_status": "Complete"},
				open_orders_only=True)
		args = gd.call_args[0][0]
		self.assertEqual(args["party_name"], ["C1"])
		self.assertEqual((args["show_batch_wise"], args["submitted_only"], args["skip_closed_orders"]), (0, 1, 1))
		self.assertNotIn("order_status", args)  # lines of an open order are all kept


class TestConsolidated(FrappeTestCase):
	def test_one_row_per_order_with_team_formula(self):
		rows = [line(), line(total_weight=5, ready_weight=5, dispatch_weight=5, balance_weight=0, balance_pcs=0),
			line(sales_order="SO-2", po_no="PO-2", so_status="Closed")]
		out = sales_status.consolidate_by_order(rows)
		self.assertEqual([o.sales_order for o in out], ["SO-1", "SO-2"])
		self.assertEqual((out[0].order_qty, out[0].ready_qty, out[0].dispatch_qty, out[0].balance_qty), (15, 11, 9, 6))
		self.assertFalse(out[0].complete)  # one line still open
		self.assertTrue(out[1].complete)
		self.assertEqual([o.sales_order for o in sales_status.filter_orders(out, "Incomplete")], ["SO-1"])
		self.assertEqual([o.sales_order for o in sales_status.filter_orders(out, "Complete")], ["SO-2"])


class TestPendingToRoll(FrappeTestCase):
	def test_grouped_by_size_and_grade_with_lines_under_each(self):
		rows = [
			line(sales_order="SO-1", pending_ready_weight=8.5, pending_ready_pc=10),
			line(sales_order="SO-2", pending_ready_weight=9.5, pending_ready_pc=12),
			line(sales_order="SO-3", section="A 100X100X10", pending_ready_weight=3.0),
			line(sales_order="SO-4", pending_ready_weight=0, pending_ready_pc=0),  # nothing to roll
			line(sales_order="SO-5", pending_ready_weight=2.0, so_status="Closed"),  # closed order
		]
		out = sales_status.pending_to_roll(rows)
		self.assertEqual([(r.section, r.indent, r.get("sales_order")) for r in out], [
			("A 100X100X10", 0, None), ("A 100X100X10", 1, "SO-3"),
			("A 120X120X12", 0, None), ("A 120X120X12", 1, "SO-1"), ("A 120X120X12", 1, "SO-2"),
		])
		self.assertEqual((out[2].pending_weight, out[2].pending_pcs), (18.0, 22))


class TestPendingOrders(FrappeTestCase):
	def test_open_weight_per_order_oldest_po_first(self):
		rows = [
			line(sales_order="SO-1", po_date=datetime.date(2026, 8, 19), balance_weight=6.0),
			line(sales_order="SO-1", po_date=datetime.date(2026, 8, 19), balance_weight=-1.0, balance_pcs=-2),
			line(sales_order="SO-2", po_date=datetime.date(2026, 7, 18), balance_weight=2.0),
			line(sales_order="SO-3", po_date=None, balance_weight=1.0),
			line(sales_order="SO-4", balance_weight=0, balance_pcs=0),
		]
		out = sales_status.pending_orders(rows)
		self.assertEqual([(o.sales_order, o.balance_weight) for o in out], [("SO-2", 2.0), ("SO-1", 6.0), ("SO-3", 1.0)])
