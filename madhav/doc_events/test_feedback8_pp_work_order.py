# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Production Plan > Create > Work Order (team feedback 8, 4 Dec 2026).

On demo, ERPNext 15.128.0 refuses to submit a Work Order whose raw-material row
has no Source Warehouse. RM000417, the billet in every default BOM, had none, so
MFG-PP-2026-00332 left a bare draft Work Order (no customer, length, pieces, PO no.)
that then did not appear in the Pending Work Order Status report.

The local site runs an older ERPNext, so the tests add that 15.128.0 check to Work
Order submit. They build a plan from a real open Sales Order line and roll back.
"""

from unittest.mock import patch

import frappe
from frappe.model.base_document import get_controller
from frappe.tests.utils import FrappeTestCase

from madhav.api import update_latest_wo_from_pp

RM_ITEM = "RM000417"
RM_WAREHOUSE = "Raw Material RD - MUPL"


def _check_of_erpnext_15_128(original):
	def on_submit(self):
		for row in self.required_items:
			if not row.source_warehouse:
				frappe.throw(f"Row #{row.idx}: Source Warehouse is required for item {row.item_code} before Submit")
		return original(self)

	return on_submit


class TestPlanToWorkOrder(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Item", RM_ITEM) or not frappe.db.exists("Warehouse", RM_WAREHOUSE):
			self.skipTest("needs the production copy (RM000417, Raw Material RD - MUPL)")
		controller = get_controller("Work Order")
		self.patcher = patch.object(controller, "on_submit", _check_of_erpnext_15_128(controller.on_submit))
		self.patcher.start()

	def tearDown(self):
		self.patcher.stop()
		frappe.db.rollback()
		frappe.clear_document_cache("Item", RM_ITEM)

	# ---- helpers ----------------------------------------------------------

	def _plan(self):
		line = frappe.db.sql(
			"""
			select soi.parent so, soi.name soi, so.customer, so.company
			from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			join `tabBOM` b on b.item = soi.item_code and b.is_default = 1 and b.docstatus = 1
			join `tabBOM Item` bi on bi.parent = b.name and bi.item_code = %s
			where so.docstatus = 1 and so.status in ('To Deliver and Bill', 'To Deliver')
				and soi.qty > ifnull(soi.production_plan_qty, 0) + 1
			order by so.creation desc limit 1
			""",
			RM_ITEM,
			as_dict=True,
		)
		if not line:
			self.skipTest("no open Sales Order line with an RM000417 BOM")
		line = line[0]
		pp = frappe.new_doc("Production Plan")
		pp.company = line.company
		pp.get_items_from = "Sales Order"
		pp.posting_date = frappe.utils.today()
		pp.append("sales_orders", {"sales_order": line.so, "customer": line.customer})
		pp.get_items()
		pp.po_items = [d for d in pp.po_items if d.sales_order_item == line.soi][:1]
		row = pp.po_items[0]
		row.planned_qty = 1
		row.length_size_m = 10
		row.pieces = 10
		pp.insert()
		pp.submit()
		self.customer = line.customer
		return pp

	def _drafts(self, pp):
		pp.reload()
		pp.make_work_order()
		return frappe.get_all("Work Order", filters={"production_plan": pp.name, "docstatus": 0}, pluck="name")

	def _set_item_default(self, company):
		item = frappe.get_doc("Item", RM_ITEM)
		item.item_defaults = [d for d in item.item_defaults if d.company != company]
		item.append("item_defaults", {"company": company, "default_warehouse": RM_WAREHOUSE})
		item.save()

	def _remove_item_default(self, company):
		item = frappe.get_doc("Item", RM_ITEM)
		item.item_defaults = [d for d in item.item_defaults if d.company != company]
		item.save()

	# ---- tests ------------------------------------------------------------

	def test_failed_submit_keeps_the_plan_details_on_the_draft(self):
		# MFG-PP-2026-00332: no warehouse anywhere. Before: the call failed and the
		# draft had no customer, length or pieces.
		pp = self._plan()
		self._remove_item_default(pp.company)
		(name,) = self._drafts(pp)

		result = update_latest_wo_from_pp(pp.name)

		self.assertEqual(result["status"], "partial")
		self.assertEqual([f["work_order"] for f in result["failed"]], [name])
		self.assertIn("Source Warehouse is required", result["failed"][0]["error"])
		wo = frappe.get_doc("Work Order", name)
		self.assertEqual(wo.docstatus, 0)
		self.assertEqual((wo.customer, wo.length, wo.pieces), (self.customer, 10, 10))

	def test_failed_submit_shows_no_red_error(self):
		# The form shows its own message instead of ERPNext's pop-up.
		pp = self._plan()
		self._remove_item_default(pp.company)
		self._drafts(pp)
		before = len(frappe.local.message_log)
		update_latest_wo_from_pp(pp.name)
		self.assertFalse(
			[m for m in frappe.local.message_log[before:] if "Source Warehouse" in str(m)]
		)

	def test_draft_made_before_the_item_default_is_filled(self):
		# A draft made while RM000417 had no default (as on demo), then the
		# default is added: the update fills the row and submits.
		pp = self._plan()
		self._remove_item_default(pp.company)
		(name,) = self._drafts(pp)
		self._set_item_default(pp.company)

		result = update_latest_wo_from_pp(pp.name)

		self.assertEqual((result["status"], result["updated_wo"]), ("ok", 1))
		wo = frappe.get_doc("Work Order", name)
		self.assertEqual(wo.docstatus, 1)
		self.assertEqual([r.source_warehouse for r in wo.required_items], [RM_WAREHOUSE])
		self.assertEqual((wo.customer, wo.length, wo.pieces), (self.customer, 10, 10))

	def test_item_default_set_before_the_plan(self):
		# The setting fix alone: ERPNext fills the row from the item default.
		pp = self._plan()
		self._set_item_default(pp.company)
		(name,) = self._drafts(pp)

		result = update_latest_wo_from_pp(pp.name)

		self.assertEqual(result["status"], "ok")
		wo = frappe.get_doc("Work Order", name)
		self.assertEqual(wo.docstatus, 1)
		self.assertEqual([r.source_warehouse for r in wo.required_items], [RM_WAREHOUSE])

	def test_cancelled_work_order_of_the_plan_is_left_alone(self):
		# A plan whose first Work Order was cancelled, then made again: the
		# cancelled one is not saved again (that raised "Cannot edit cancelled document").
		pp = self._plan()
		self._set_item_default(pp.company)
		(first,) = self._drafts(pp)
		update_latest_wo_from_pp(pp.name)
		frappe.get_doc("Work Order", first).cancel()
		(second,) = self._drafts(pp)

		result = update_latest_wo_from_pp(pp.name)

		self.assertEqual(result["status"], "ok")
		self.assertEqual(frappe.db.get_value("Work Order", second, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Work Order", first, "docstatus"), 2)

	def test_submitted_work_order_is_not_submitted_again(self):
		pp = self._plan()
		self._set_item_default(pp.company)
		self._drafts(pp)
		update_latest_wo_from_pp(pp.name)

		self.assertEqual(update_latest_wo_from_pp(pp.name), {"status": "no_wo"})


class TestOlderERPNextUnchanged(FrappeTestCase):
	"""Production's ERPNext (15.127) has no such check: the Work Order is still
	submitted with a blank Source Warehouse, as before."""

	def test_blank_warehouse_still_submits(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Item", RM_ITEM):
			self.skipTest("needs the production copy")
		if hasattr(get_controller("Work Order"), "validate_warehouse"):
			# ERPNext 15.128.0 and later (production since 4 Dec 2026) have the check:
			# the tests above cover that case.
			self.skipTest("this ERPNext requires a Source Warehouse on submit")
		case = TestPlanToWorkOrder()
		pp = case._plan()
		case._remove_item_default(pp.company)
		(name,) = case._drafts(pp)
		try:
			result = update_latest_wo_from_pp(pp.name)
			self.assertEqual(result["status"], "ok")
			wo = frappe.get_doc("Work Order", name)
			self.assertEqual(wo.docstatus, 1)
			self.assertEqual((wo.length, wo.pieces), (10, 10))
		finally:
			frappe.db.rollback()
			frappe.clear_document_cache("Item", RM_ITEM)
