# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 22 (22 Dec 2026), point 4: "Finish Work Order restricts extra production to 100% of the item
line quantity. Expected: align with the 20% ceiling used in the Batch-Wise Reservation Tool of the total sale
order qty." Real orders on the local copy; every test rolls back."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder

FG = "Finished Goods RD - MUPL"


class TestOrderAllowance(FrappeTestCase):
	def setUp(self):
		"""An open order whose 20 % is free and which has a line small enough for the pool to be more than its qty."""
		self.wo = None
		for wo in frappe.db.sql(
			"""select wo.name, wo.sales_order, wo.sales_order_item, wo.qty, soi.stock_qty
			from `tabWork Order` wo join `tabSales Order` so on so.name = wo.sales_order
			join `tabSales Order Item` soi on soi.name = wo.sales_order_item
			where wo.docstatus = 1 and wo.produced_qty = 0 and so.docstatus = 1 and so.status not in ('Closed', 'Completed')
				and so.customer != 'STP00617' and soi.delivered_qty = 0 and wo.qty between 0.05 and soi.stock_qty
			order by wo.creation desc limit 300""", as_dict=True):
			left = bwrt.get_remaining_tolerance_qty(wo.sales_order)
			if left > wo.stock_qty * 1.5 and not bwrt.get_base_reserved_qty(wo.sales_order_item):
				self.wo, self.left = wo, left
				break
		if not self.wo:
			self.skipTest("no open Work Order whose order has room")

	def tearDown(self):
		frappe.db.rollback()

	def row(self, ready_qty, **values):
		wo = self.wo
		row = dict(work_order=wo.name, sales_order=wo.sales_order, qty=wo.qty, pieces=2, ready_pieces=1, length_size=12,
			target_warehouse=FG, ready_qty=ready_qty)
		row.update(values)
		return row

	def errors(self, *rows):
		doc = frappe.new_doc("Finish Work Order")
		for r in rows:
			doc.append("pending_work_orders", r)
		doc._set_validation_mode(collect=True)
		doc.validate_entry_values()
		if hasattr(doc, "check_order_allowance"):
			doc.check_order_allowance()
		errors = doc.flags.get("fwo_save_errors") or []
		return [str(e) for e in errors if "more than" in str(e)]

	def test_small_line_may_take_more_than_double(self):
		made = flt(self.wo.stock_qty * 2.3, 3)
		self.assertEqual(self.errors(self.row(made)), [])

	def test_pieces_are_not_limited_on_an_order_row(self):
		self.assertEqual(self.errors(self.row(self.wo.qty, ready_pieces=9)), [])

	def test_up_to_the_orders_20_percent_and_no_more(self):
		most = flt(self.wo.stock_qty + self.left, 3)
		self.assertEqual(self.errors(self.row(most)), [])
		errors = self.errors(self.row(most + 0.01))
		self.assertEqual(len(errors), 1, errors)
		self.assertIn("20% extra", errors[0])

	def test_rows_of_the_order_share_it(self):
		half = flt((self.wo.stock_qty + self.left) / 2 + 0.01, 3)
		self.assertEqual(self.errors(self.row(half)), [])
		self.assertEqual(len(self.errors(self.row(half), self.row(half))), 1)

	def test_spent_20_percent_stops_what_the_100_percent_let_through(self):
		"""The other side of the change: nothing left on the order, one kg more than the line needs is refused."""
		original = bwrt.get_remaining_tolerance_qty
		bwrt.get_remaining_tolerance_qty = lambda *a, **k: 0
		try:
			self.assertEqual(self.errors(self.row(self.wo.stock_qty)), [])
			self.assertEqual(len(self.errors(self.row(flt(self.wo.stock_qty * 1.2 + 0.002, 3)))), 1)
		finally:
			bwrt.get_remaining_tolerance_qty = original

	def test_planned_qty_is_always_allowed(self):
		"""A Work Order still open on a line reserved from stock meanwhile can be finished as planned."""
		from unittest.mock import patch

		from madhav.madhav.utils import production_allowance

		with patch.object(production_allowance, "line_still_needs", return_value=0), \
			patch.object(bwrt, "get_remaining_tolerance_qty", return_value=0):
			self.assertEqual(self.errors(self.row(self.wo.qty)), [])

	def test_other_rows_keep_the_100_percent_rule(self):
		pct = flt(frappe.db.get_single_value("Manufacturing Settings", "overproduction_percentage_for_work_order"))
		over = flt(self.wo.qty * (1 + pct / 100) + 0.002, 3)
		for values in ({"target_warehouse": "For Mill (EXTRA) - MUPL"}, {"sales_order": None},
			{"target_warehouse": "Rejected - MUPL"}):
			errors = self.errors(self.row(over, **values))
			self.assertEqual(len(errors), 1, (values, errors))
			self.assertIn("overproduction", errors[0])
		self.assertEqual(self.errors(self.row(over, make_it_unplanned=1)), [])

	def test_form_limit_is_the_save_limit(self):
		from madhav.madhav.utils.production_allowance import row_limit

		limit = row_limit(frappe.as_json(self.row(0)))
		self.assertAlmostEqual(limit["max_qty"], flt(self.wo.stock_qty + self.left, 3), 3)
		self.assertIsNone(row_limit(self.row(0, target_warehouse="For Mill (EXTRA) - MUPL")))
