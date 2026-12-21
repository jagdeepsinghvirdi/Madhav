# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-244 (team, 21 Dec 2026): "Inspection Required before Purchase option should be with
Admin". Only a System Manager changes the tick on an existing item; a new item may be saved with
either value. And, as it stands in ERPNext, a Purchase Invoice with Update Stock needs a
Quality Inspection for such an item on Submit (guard tests; a draft or rejected one is refused
too, checked by hand on the local copy).

Every test rolls back (shared local database).
"""

import frappe
from erpnext.controllers.stock_controller import QualityInspectionRequiredError
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import item as item_rules

_dev_mode = None


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


FIELD = "inspection_required_before_purchase"
REAL_BILLET = "RM000145"  # RM BILLET/BLOOM, one of the items switched off and on
# Roles like the purchase user who switched the tick (Accounts Manager may write Item).
PURCHASE_ROLES = ("Accounts Manager", "Purchase User", "Stock Manager", "Stock User", "Accounts User")


def _user(email, roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"user_type": "System User",
				"roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)
	return email


def _new_item(value):
	"""A plain stock item in the billets' group and unit (RM000145 itself is a variant)."""
	group, uom, hsn = frappe.db.get_value("Item", REAL_BILLET, ["item_group", "stock_uom", "gst_hsn_code"])
	code = "T-MAD244-" + frappe.generate_hash(length=8)
	return frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": code,
			"item_name": code,
			"item_group": group,
			"stock_uom": uom,
			"is_stock_item": 1,
			"gst_hsn_code": hsn,
			FIELD: value,
		}
	).insert(ignore_permissions=True)


class TestInspectionLock(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.purchase_user = _user("t-mad244-purchase@example.com", PURCHASE_ROLES)
		self.admin_user = _user("t-mad244-admin@example.com", PURCHASE_ROLES + ("System Manager",))
		self.item = _new_item(1).name

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _save_as(self, user, value, **other):
		frappe.set_user(user)
		doc = frappe.get_doc("Item", self.item)
		doc.set(FIELD, value)
		doc.update(other)
		doc.save()
		return doc

	# --- the lock ---------------------------------------------------------------------------

	def test_purchase_user_cannot_switch_it_off(self):
		with self.assertRaises(frappe.ValidationError) as cm:
			self._save_as(self.purchase_user, 0)
		self.assertIn("System Manager", str(cm.exception))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Item", self.item, FIELD), 1)

	def test_purchase_user_cannot_switch_it_on(self):
		frappe.db.set_value("Item", self.item, FIELD, 0)
		with self.assertRaises(frappe.ValidationError):
			self._save_as(self.purchase_user, 1)

	def test_purchase_user_may_save_other_changes(self):
		doc = self._save_as(self.purchase_user, 1, description="changed by purchase")
		self.assertEqual(doc.get(FIELD), 1)
		self.assertEqual(frappe.db.get_value("Item", self.item, "description"), "changed by purchase")

	def test_system_manager_may_switch_it(self):
		self._save_as(self.admin_user, 0)
		self.assertEqual(frappe.db.get_value("Item", self.item, FIELD), 0)
		self._save_as(self.admin_user, 1)
		self.assertEqual(frappe.db.get_value("Item", self.item, FIELD), 1)

	def test_new_item_may_be_created_with_either_value(self):
		frappe.set_user(self.purchase_user)
		for value in (0, 1):
			item = _new_item(value)
			self.assertEqual(frappe.db.get_value("Item", item.name, FIELD), value)

	def test_can_change_inspection(self):
		self.assertFalse(item_rules.can_change_inspection(self.purchase_user))
		self.assertTrue(item_rules.can_change_inspection(self.admin_user))
		self.assertTrue(item_rules.can_change_inspection("Administrator"))

	# --- guard: what a direct Purchase Invoice does with such an item (ERPNext v15) -----------

	def _invoice(self, update_stock):
		pi = frappe.new_doc("Purchase Invoice")
		pi.update_stock = update_stock
		pi.append("items", {"item_code": self.item, "qty": 1})
		pi.docstatus = 1  # as on Submit
		return pi

	def test_invoice_with_update_stock_needs_a_quality_inspection(self):
		self.assertFalse(
			frappe.db.get_single_value("Stock Settings", "allow_to_make_quality_inspection_after_purchase_or_delivery")
		)
		with self.assertRaises(QualityInspectionRequiredError):
			self._invoice(1).validate_inspection()

	def test_invoice_without_update_stock_is_not_checked(self):
		# Moves no stock: ERPNext does not look for a Quality Inspection (reported, not changed).
		self._invoice(0).validate_inspection()
