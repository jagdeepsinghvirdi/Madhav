# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team, Observation 7 (30 Nov 2026): Work Orders of a delivered and closed
order must never show as pending for production. Real data, rolled back.
Findings: docs/batch-deep-dive/obs7-pending-work-orders.md in the project notes."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt


def open_wo(order_status):
	"""An open Work Order (In Process / Not Started) whose order has this status."""
	return frappe.db.sql(
		"""select wo.name, wo.sales_order, wo.company from `tabWork Order` wo
		join `tabSales Order` so on so.name = wo.sales_order
		where wo.docstatus = 1 and wo.status in ('In Process', 'Not Started') and so.status = %s
		order by wo.creation desc limit 1""",
		order_status,
		as_dict=True,
	)


def fetched(sales_order):
	from madhav.api import populate_pending_work_orders

	return [r.name if hasattr(r, "name") else r.get("name") for r in populate_pending_work_orders({"sales_order": sales_order})]


class TestFinishWorkOrderFetch(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_work_order_of_a_closed_order_is_not_fetched(self):
		wo = open_wo("Closed")
		if not wo:
			self.skipTest("no open Work Order on a Closed order")
		self.assertNotIn(wo[0].name, fetched(wo[0].sales_order))

	def test_reopened_order_brings_its_work_orders_back(self):
		wo = open_wo("Closed")
		if not wo:
			self.skipTest("no open Work Order on a Closed order")
		frappe.db.set_value("Sales Order", wo[0].sales_order, "status", "To Deliver and Bill")
		self.assertIn(wo[0].name, fetched(wo[0].sales_order))

	def test_open_order_and_on_hold_unchanged(self):
		wo = open_wo("To Deliver and Bill")
		if not wo:
			self.skipTest("no open Work Order on an open order")
		self.assertIn(wo[0].name, fetched(wo[0].sales_order))
		frappe.db.set_value("Sales Order", wo[0].sales_order, "status", "On Hold")
		self.assertIn(wo[0].name, fetched(wo[0].sales_order))


class TestFinishWorkOrderRefusesFinishedOrder(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def errors_for(self, wo):
		doc = frappe.new_doc("Finish Work Order")
		doc.append("pending_work_orders", {"work_order": wo.name, "sales_order": wo.sales_order,
			"ready_qty": 1, "ready_pieces": 5, "qty": 1})
		doc._set_validation_mode(True)
		try:
			doc.validate_stock_readiness()
		except frappe.ValidationError as e:
			return str(e)  # the collected messages, thrown together at the end
		return ""

	def test_row_on_a_closed_order_is_refused(self):
		wo = open_wo("Closed")
		if not wo:
			self.skipTest("no open Work Order on a Closed order")
		self.assertIn("is Closed", self.errors_for(wo[0]))

	def test_row_on_an_open_order_is_not(self):
		wo = open_wo("To Deliver and Bill")
		if not wo:
			self.skipTest("no open Work Order on an open order")
		self.assertNotIn("Remove this row, or re-open the order", self.errors_for(wo[0]))


class TestProductionPlan(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def closed_order_with_plannable_line(self):
		row = frappe.db.sql(
			"""select so.name, so.company from `tabSales Order` so
			join `tabSales Order Item` soi on soi.parent = so.name
			where so.docstatus = 1 and so.status = 'Closed' and soi.qty > soi.production_plan_qty
				and soi.is_manufacture = 1 limit 1""",
			as_dict=True,
		)
		if not row:
			self.skipTest("no Closed order with a line above its planned qty")
		return row[0]

	def test_picker_leaves_out_a_closed_order(self):
		from madhav.madhav.override.production_plan import sales_order_query

		so = self.closed_order_with_plannable_line()
		self.assertEqual(sales_order_query(filters={"company": so.company, "sales_orders": [so.name]}), ())

	def test_picker_still_offers_an_open_order(self):
		from madhav.madhav.override.production_plan import sales_order_query

		so = frappe.db.sql(
			"""select so.name, so.company from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name
			where so.docstatus = 1 and so.status = 'To Deliver and Bill' and soi.qty > soi.production_plan_qty limit 1""",
			as_dict=True,
		)
		if not so:
			self.skipTest("no open order to plan")
		got = [r[0] for r in sales_order_query(filters={"company": so[0].company, "sales_orders": [so[0].name]})]
		self.assertEqual(got, [so[0].name])

	def test_get_items_gives_no_rows_for_a_closed_order_on_an_old_plan(self):
		so = self.closed_order_with_plannable_line()
		plan = frappe.new_doc("Production Plan")
		plan.company = so.company
		plan.get_items_from = "Sales Order"
		plan.append("sales_orders", {"sales_order": so.name})
		plan.custom_get_so_items()
		self.assertEqual([r.sales_order for r in plan.po_items], [])


class TestPoSheet(FrappeTestCase):
	def test_finished_order_has_no_pending_production(self):
		from madhav.madhav.report.po_sheet.po_sheet import clear_pending_production_of_finished_order as clear

		row = clear({"so_status": "Closed", "pending_ready_pc": 35, "pending_ready_weight": 5.3, "after_mfg": 5.3,
			"ready_weight": 14.7, "balance_weight": 2})
		self.assertEqual((row["pending_ready_pc"], row["pending_ready_weight"], row["after_mfg"]), (0, 0, 0))
		self.assertEqual((row["ready_weight"], row["balance_weight"]), (14.7, 2))
		row = clear({"so_status": "To Deliver and Bill", "pending_ready_pc": 35, "pending_ready_weight": 5.3, "after_mfg": 5.3})
		self.assertEqual(row["pending_ready_weight"], 5.3)

	def test_closed_order_rows_on_the_report(self):
		from madhav.madhav.report.po_sheet.po_sheet import execute

		so = frappe.db.get_value("Sales Order", {"name": "MU-SO26-00158-1", "status": "Closed"}, "name") or \
			frappe.db.get_value("Sales Order", {"status": "Closed", "docstatus": 1}, "name")
		rows = [r for r in execute({"sales_order": so})[1] if isinstance(r, dict)]
		if not rows:
			self.skipTest("no PO Sheet rows for a Closed order")
		self.assertTrue(all(flt(r.get("pending_ready_weight")) == 0 and flt(r.get("pending_ready_pc")) == 0 for r in rows))


class TestFinishWorkOrderPickLists(FrappeTestCase):
	"""The date pick-lists offer only what Fetch Pending Work Orders brings in
	(2 Dec 2026: they offered Closed orders' Work Orders, and the fetch then
	returned nothing)."""

	def _busy_day(self):
		day = frappe.db.sql(
			"""select date(wo.creation) from `tabWork Order` wo
			left join `tabSales Order` so on so.name = wo.sales_order
			where wo.status not in ('Draft','Completed','Cancelled','Closed','Stopped')
			group by date(wo.creation)
			having sum(so.status in ('Closed','Completed')) > 0 and sum(ifnull(so.status,'') not in ('Closed','Completed')) > 0
			order by date(wo.creation) desc limit 1""")
		if not day:
			self.skipTest("no day with Work Orders of both open and closed orders")
		return str(day[0][0])

	def test_pick_lists_leave_out_finished_orders(self):
		from madhav import api

		day = self._busy_day()
		opts = api.pending_work_order_pick_lists(day)
		self.assertTrue(opts["wo_numbers"], day)
		statuses = {frappe.db.get_value("Sales Order", so, "status") for so in opts["sales_orders"]}
		self.assertFalse(statuses & {"Closed", "Completed"}, (day, statuses))
		for wo in opts["wo_numbers"]:
			so = frappe.db.get_value("Work Order", wo, "sales_order")
			if so:
				self.assertNotIn(frappe.db.get_value("Sales Order", so, "status"), ("Closed", "Completed"), wo)

	def test_pick_lists_match_the_fetch(self):
		from madhav import api

		day = self._busy_day()
		opts = api.pending_work_order_pick_lists(day)
		fetched = {r.name for r in api.populate_pending_work_orders({"date": day})}
		self.assertEqual(set(opts["wo_numbers"]), fetched, day)

	def test_form_uses_the_server_lists(self):
		import os

		path = os.path.join(os.path.dirname(frappe.get_module("madhav.madhav.doctype.finish_work_order").__file__),
			"finish_work_order.js")
		src = open(path).read()
		self.assertIn("madhav.api.pending_work_order_pick_lists", src)
		self.assertNotIn("doctype: 'Work Order',\n            filters: {\n                creation", src)
