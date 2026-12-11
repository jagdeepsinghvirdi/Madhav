# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Audit 12 Dec 2026, gap 9: a second active customer with the same GSTIN.

24 GSTINs are shared by active customers on the 12 Dec copy of live. Two were made since
November: STP00839 R.S. Infraprojects Limited (7 Nov, billing2@, GSTIN of STP00585) and
STP00840 (13 Nov, billingmupl@, GSTIN of STP00666). India Compliance checks only the format,
the category and the PAN. Every test rolls back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import customer as customer_rules

_dev_mode = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache
	# (as test_qc_line / test_close_challans do).
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


SHARED = "09AADCR0941H1ZG"  # STP00585 and, since 7 Nov, STP00839


def _new_customer(gstin, name="Guard Test Customer"):
	doc = frappe.new_doc("Customer")
	doc.customer_name = name
	doc.customer_type = "Company"
	doc.customer_group = frappe.db.get_value("Customer", "STP00839", "customer_group")
	doc.territory = frappe.db.get_value("Customer", "STP00839", "territory")
	doc.payment_terms = frappe.db.get_value("Customer", "STP00839", "payment_terms")  # mandatory here
	doc.gstin = gstin
	doc.gst_category = "Registered Regular"
	return doc


def _with_check_digit(first_14):
	"""GSTIN check digit (as India Compliance validates it)."""
	chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
	total, factor = 0, 1
	for ch in first_14:
		digit = factor * chars.find(ch)
		total += digit // 36 + digit % 36
		factor = 2 if factor == 1 else 1
	return first_14 + chars[(36 - total % 36) % 36]


def _no_system_manager():
	return patch.object(customer_rules.frappe, "get_roles", return_value=["Sales User", "Accounts User"])


class TestDuplicateGstin(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Customer", {"name": "STP00585", "gstin": SHARED, "disabled": 0}):
			self.skipTest("STP00585 not on this site")

	def tearDown(self):
		frappe.db.rollback()

	def test_real_case_second_customer_is_refused(self):
		"""STP00839 again: billing2@ makes R.S. Infraprojects Limited with STP00585's GSTIN."""
		with _no_system_manager(), self.assertRaises(frappe.ValidationError) as cm:
			_new_customer(SHARED, "R.S. Infraprojects Limited").insert()
		msg = str(cm.exception)
		self.assertIn(SHARED, msg)
		self.assertIn("STP00585", msg)
		self.assertIn("STP00839", msg)  # every active holder is named
		self.assertIn("Only a System Manager", msg)

	def test_lower_case_gstin_is_the_same(self):
		with _no_system_manager(), self.assertRaises(frappe.ValidationError):
			_new_customer(SHARED.lower()).insert()

	def test_new_gstin_is_allowed(self):
		free = _with_check_digit("09AADCR0941H9Z")  # same PAN, another entity number: on no customer
		self.assertFalse(frappe.db.exists("Customer", {"gstin": free}))
		with _no_system_manager():
			doc = _new_customer(free)
			doc.insert()
		self.assertTrue(doc.name)

	def test_customer_without_gstin_is_allowed(self):
		with _no_system_manager():
			doc = _new_customer(None)
			doc.gst_category = "Unregistered"
			doc.insert()
		self.assertTrue(doc.name)

	def test_gstin_of_a_disabled_customer_only_is_allowed(self):
		for name in ("STP00585", "STP00839"):
			frappe.db.set_value("Customer", name, "disabled", 1)
		frappe.db.sql("""update tabAddress a join `tabDynamic Link` dl on dl.parent = a.name
			set a.disabled = 1 where a.gstin = %s""", SHARED)
		with _no_system_manager():
			_new_customer(SHARED).insert()

	def test_existing_shared_customers_still_save(self):
		"""The 24 shared GSTINs are left as they are: saving one changes nothing."""
		with _no_system_manager():
			doc = frappe.get_doc("Customer", "STP00839")
			doc.customer_details = (doc.customer_details or "") + " "
			doc.save()

	def test_gstin_changed_to_another_customers_is_refused(self):
		doc = frappe.get_doc("Customer", "STP00840")
		doc.gstin = SHARED
		with _no_system_manager(), self.assertRaises(frappe.ValidationError) as cm:
			doc.save()
		self.assertIn("STP00585", str(cm.exception))

	def test_gstin_on_another_customers_address_is_refused(self):
		row = frappe.db.sql(
			"""select a.gstin, dl.link_name from `tabAddress` a
			join `tabDynamic Link` dl on dl.parent = a.name and dl.parenttype = 'Address' and dl.link_doctype = 'Customer'
			join tabCustomer c on c.name = dl.link_name and c.disabled = 0
			where ifnull(a.gstin, '') != '' and a.gstin != ifnull(c.gstin, '') and a.disabled = 0
				and not exists (select 1 from tabCustomer o where o.gstin = a.gstin)
			limit 1"""
		)
		if not row:
			self.skipTest("no customer address with a GSTIN of its own")
		gstin, holder = row[0]
		with _no_system_manager(), self.assertRaises(frappe.ValidationError) as cm:
			_new_customer(gstin).insert()
		self.assertIn(holder, str(cm.exception))
		self.assertIn("on its address", str(cm.exception))

	def test_system_manager_may_go_ahead(self):
		frappe.clear_messages()
		with patch.object(customer_rules.frappe, "get_roles", return_value=["System Manager"]):
			doc = _new_customer(SHARED)
			doc.insert()
		self.assertTrue(doc.name)
		self.assertIn("allowed", " ".join(str(m) for m in frappe.get_message_log()))
