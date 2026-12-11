# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 12 (10 Dec 2026), MAD-175: "when we changed the Customer PO number
although it was properly updated in work order but such change not marked in the work
order activity details".

The order's PO number reaches its Work Orders in SQL (MAD-172, order_reference_sync), which
writes no Version. Each Work Order changed now gets one, so its activity shows the old and
new value, via the Sales Order. Real data on the local copy; every test rolls back.
"""

import json

import frappe
from frappe.tests.utils import FrappeTestCase


def versions(work_orders, since):
	rows = frappe.get_all(
		"Version",
		filters={"ref_doctype": "Work Order", "docname": ["in", list(work_orders)], "creation": [">=", since]},
		fields=["docname", "data", "owner"],
	)
	return {r.docname: frappe._dict(json.loads(r.data), owner=r.owner) for r in rows}


def order_with_work_orders(status=("Not Started", "In Process")):
	return frappe.db.get_value(
		"Work Order",
		{"docstatus": 1, "sales_order": ["is", "set"], "sales_order_item": ["is", "set"], "status": ["in", list(status)]},
		"sales_order",
	)


class TestWorkOrderHistory(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	def change_po(self, so, po):
		doc = frappe.get_doc("Sales Order", so)
		old = doc.po_no
		doc.po_no = po
		doc.flags.ignore_permissions = True
		doc.save()
		return old

	def test_po_change_after_submit_shows_in_each_work_order(self):
		"""As sales does it: edit Customer's Purchase Order on the submitted order and Update."""
		so = order_with_work_orders()
		if not so:
			self.skipTest("no order with a running Work Order")
		wos = frappe.get_all("Work Order", {"sales_order": so, "docstatus": ["<", 2]}, ["name", "po_no"])
		since = frappe.db.sql("select now(6)")[0][0]
		frappe.db.sql("select sleep(0.01)")
		self.change_po(so, "PO-MAD175-TEST")
		got = versions([w.name for w in wos], since)
		for w in wos:
			v = got.get(w.name)
			self.assertIsNotNone(v, w.name)
			self.assertIn(["po_no", w.po_no, "PO-MAD175-TEST"], v.changed)
			self.assertEqual((v.updater_reference["doctype"], v.updater_reference["docname"]), ("Sales Order", so))
			self.assertEqual(v.owner, frappe.session.user)
		# Cancelled Work Orders are not touched and get no history.
		for name in frappe.get_all("Work Order", {"sales_order": so, "docstatus": 2}, pluck="name"):
			self.assertNotIn(name, got)

	def test_nothing_changed_no_history(self):
		from madhav.madhav.utils.order_reference_sync import sync_order_references

		so = order_with_work_orders()
		if not so:
			self.skipTest("no order with a running Work Order")
		sync_order_references(so)  # catch up first
		since = frappe.db.sql("select now(6)")[0][0]
		frappe.db.sql("select sleep(0.01)")
		self.assertEqual(sum(sync_order_references(so).values()), 0)
		wos = frappe.get_all("Work Order", {"sales_order": so}, pluck="name")
		self.assertEqual(versions(wos, since), {})

	def test_blank_po_writes_no_history(self):
		from madhav.madhav.utils.order_reference_sync import sync_order_references

		so = order_with_work_orders()
		if not so:
			self.skipTest("no order with a running Work Order")
		frappe.db.set_value("Sales Order", so, "po_no", "", update_modified=False)
		frappe.db.set_value("Sales Order Item", {"parent": so}, "delivery_date", None, update_modified=False)
		since = frappe.db.sql("select now(6)")[0][0]
		frappe.db.sql("select sleep(0.01)")
		sync_order_references(so)
		self.assertEqual(versions(frappe.get_all("Work Order", {"sales_order": so}, pluck="name"), since), {})

	def test_delivery_date_change_shows_on_open_work_orders_only(self):
		from madhav.madhav.utils.order_reference_sync import sync_order_references

		open_wo = frappe.db.get_value(
			"Work Order", {"docstatus": 1, "status": ["in", ["Not Started", "In Process"]], "sales_order_item": ["is", "set"]},
			["name", "sales_order", "sales_order_item", "expected_delivery_date"], as_dict=True,
		)
		if not open_wo:
			self.skipTest("no open Work Order with an order line")
		sync_order_references(open_wo.sales_order)
		old = frappe.db.get_value("Work Order", open_wo.name, "expected_delivery_date")
		frappe.db.set_value("Sales Order Item", open_wo.sales_order_item, "delivery_date", "2027-01-15", update_modified=False)
		since = frappe.db.sql("select now(6)")[0][0]
		frappe.db.sql("select sleep(0.01)")
		sync_order_references(open_wo.sales_order)
		got = versions(frappe.get_all("Work Order", {"sales_order": open_wo.sales_order}, pluck="name"), since)
		self.assertEqual(got[open_wo.name].changed, [["expected_delivery_date", str(old) if old else None, "2027-01-15"]])
		done = frappe.get_all("Work Order", {"sales_order": open_wo.sales_order, "status": ["in", ["Completed", "Closed", "Stopped"]]}, pluck="name")
		self.assertFalse(set(done) & set(got))

	def test_the_activity_can_read_it(self):
		"""The fields are shown on the Work Order form, so the timeline lists the change."""
		meta = frappe.get_meta("Work Order")
		self.assertEqual(meta.track_changes, 1)
		for f in ("po_no", "expected_delivery_date"):
			df = meta.get_field(f)
			self.assertTrue(df and not df.hidden and not df.permlevel, f)
