# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Audit 8 Dec 2026, MAD-172 (planning screens), on the local copy of live data, rolled back:
- PO number and delivery dates follow the order to its plan rows and Work Orders
  (594 Work Orders and 637 plan rows showed an old PO number; 76 open Work Orders an old date);
- Get Sales Orders and the order picker list only orders with a line we roll (is_manufacture),
  because Get Items takes only those lines; the save check is unchanged.
"""

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.override.production_plan import custom_get_sales_orders, sales_order_query
from madhav.madhav.utils.order_reference_sync import sync_order_references
from madhav.patches.v1_0 import sync_order_po_no_and_dates


def _stale_order():
	row = frappe.db.sql(
		"""select wo.sales_order from `tabWork Order` wo join `tabSales Order` so on so.name = wo.sales_order
		where wo.docstatus = 1 and ifnull(so.po_no, '') != '' and ifnull(wo.po_no, '') != so.po_no
		group by wo.sales_order order by count(*) desc limit 1"""
	)
	return row[0][0] if row else None


def _stale_wo_po(so):
	return frappe.db.sql(
		"""select count(*) from `tabWork Order` wo join `tabSales Order` so on so.name = wo.sales_order
		where wo.sales_order = %s and wo.docstatus < 2 and ifnull(wo.po_no, '') != so.po_no""",
		so,
	)[0][0]


class TestOrderReferenceSync(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_work_orders_and_plan_rows_take_the_order_po(self):
		so = _stale_order()
		if not so:
			self.skipTest("no stale PO number on this site")
		self.assertGreater(_stale_wo_po(so), 0)
		changed = sync_order_references(so)
		self.assertGreater(changed["work_orders_po"], 0)
		self.assertEqual(_stale_wo_po(so), 0)
		po = frappe.db.get_value("Sales Order", so, "po_no")
		rows = frappe.db.sql(
			"""select ppi.po_no, ppi.customers_purchase_order from `tabProduction Plan Item` ppi
			join `tabProduction Plan` pp on pp.name = ppi.parent where ppi.sales_order = %s and pp.docstatus < 2""",
			so,
		)
		self.assertTrue(all(r[0] == po and r[1] == po for r in rows))
		self.assertEqual(sum(sync_order_references(so).values()), 0)  # again: nothing to change

	def test_changing_the_po_after_submit_reaches_the_work_orders(self):
		"""As sales does it: edit PO No on the submitted order and Update."""
		so = frappe.db.get_value("Work Order", {"docstatus": 1, "sales_order": ["is", "set"], "status": "In Process"}, "sales_order")
		if not so:
			self.skipTest("no order with a running Work Order")
		doc = frappe.get_doc("Sales Order", so)
		doc.po_no = "PO-CHANGED-TEST-8DEC"
		doc.flags.ignore_permissions = True
		doc.save()
		self.assertEqual(
			set(frappe.get_all("Work Order", {"sales_order": so, "docstatus": 1}, pluck="po_no")),
			{"PO-CHANGED-TEST-8DEC"},
		)

	def test_blank_order_po_does_not_wipe(self):
		so = _stale_order()
		if not so:
			self.skipTest("no stale PO number on this site")
		before = frappe.get_all("Work Order", {"sales_order": so, "docstatus": 1}, ["name", "po_no"], order_by="name")
		frappe.db.set_value("Sales Order", so, "po_no", "", update_modified=False)
		sync_order_references(so)
		after = frappe.get_all("Work Order", {"sales_order": so, "docstatus": 1}, ["name", "po_no"], order_by="name")
		self.assertEqual(before, after)

	def test_open_work_order_takes_the_line_date_completed_does_not(self):
		open_wo = frappe.db.get_value(
			"Work Order", {"docstatus": 1, "status": ["in", ["Not Started", "In Process"]], "sales_order_item": ["is", "set"]},
			["name", "sales_order", "sales_order_item"], as_dict=True,
		)
		if not open_wo:
			self.skipTest("no open Work Order with an order line")
		frappe.db.set_value("Sales Order Item", open_wo.sales_order_item, "delivery_date", "2027-01-15", update_modified=False)
		done = frappe.get_all(
			"Work Order", {"sales_order": open_wo.sales_order, "status": "Completed", "docstatus": 1},
			["name", "expected_delivery_date", "sales_order_item"],
		)
		sync_order_references(open_wo.sales_order)
		self.assertEqual(str(frappe.db.get_value("Work Order", open_wo.name, "expected_delivery_date")), "2027-01-15")
		for d in done:
			self.assertEqual(frappe.db.get_value("Work Order", d.name, "expected_delivery_date"), d.expected_delivery_date)

	def test_patch_clears_all_stale_po_numbers(self):
		sync_order_po_no_and_dates.execute()
		left = frappe.db.sql(
			"""select count(*) from `tabWork Order` wo join `tabSales Order` so on so.name = wo.sales_order
			where wo.docstatus < 2 and ifnull(so.po_no, '') != '' and ifnull(wo.po_no, '') != so.po_no"""
		)[0][0]
		self.assertEqual(left, 0)


class TestGetSalesOrdersRollOnly(FrappeTestCase):
	def _plan(self, item_name):
		pp = frappe.new_doc("Production Plan")
		pp.company = frappe.db.get_value("Company", {}, "name")
		pp.get_items_from = "Sales Order"
		pp.item_name = item_name
		return pp

	def test_listed_orders_all_have_a_line_we_roll(self):
		"""Audit: for 65X65, 34 orders were listed and none gave a row (trading lines only)."""
		pp = self._plan("65X65")
		listed = [r.name for r in custom_get_sales_orders(pp)]
		for so in listed:
			self.assertTrue(
				frappe.db.exists("Sales Order Item", {"parent": so, "item_name": ["like", "%65X65%"], "is_manufacture": 1}),
				so,
			)
		trading_only = frappe.db.sql_list(
			"""select distinct so.name from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name
			where so.docstatus = 1 and soi.item_name like '%%65X65%%' and soi.is_manufacture = 0
			and not exists (select 1 from `tabSales Order Item` x where x.parent = so.name and x.is_manufacture = 1)"""
		)
		self.assertFalse(set(listed) & set(trading_only))

	def test_picker_skips_trading_only_orders_save_check_unchanged(self):
		trading_only = frappe.db.sql_list(
			"""select so.name from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name
			where so.docstatus = 1 and so.status in ('To Deliver and Bill', 'To Deliver')
			group by so.name having sum(soi.is_manufacture) = 0 and sum(soi.qty > soi.production_plan_qty) > 0 limit 1"""
		)
		if not trading_only:
			self.skipTest("no open trading-only order")
		so = trading_only[0]
		picker = [r[0] for r in sales_order_query(txt=so, filters={})]
		self.assertNotIn(so, picker)
		check = [r[0] for r in sales_order_query(filters={"sales_orders": [so]})]
		self.assertIn(so, check)  # a plan drafted before this still saves
