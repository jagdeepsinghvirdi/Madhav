# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Audit 12 Dec 2026, gap 4 (MAD-160): money left unallocated on a customer receipt.

RDCA-26-27-04854 (10 Dec, STP00012, ₹5,69,430) was submitted with nothing allocated while
STP00012 had 10 outstanding invoices up to that day (₹30.7 lakh, two of them ₹27.25 lakh and
₹3.10 lakh). The other 5 receipts left unallocated since 6 Dec were real advances: their
customers had nothing outstanding.

On Submit a warning (not a refusal); the form asks first (public/js/payment_entry.js).
Real data from the 12 Dec copy of live; every test rolls back.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.doc_events import payment_entry as pe_rules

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


REAL = "RDCA-26-27-04854"  # STP00012, nothing allocated
ADVANCE = "MUBA-26-27-03233"  # STP00681, ₹7.5 lakh, customer had nothing outstanding


def _draft_copy(name, **kw):
	src = frappe.get_doc("Payment Entry", name)
	doc = frappe.copy_doc(src)
	doc.docstatus = 0
	doc.posting_date = src.posting_date
	doc.reference_no = (src.reference_no or "TEST") + "-T"
	doc.reference_date = src.reference_date or src.posting_date
	doc.update(kw)
	return doc


class TestUnallocatedReceipt(FrappeTestCase):
	def setUp(self):
		for name in (REAL, ADVANCE):
			if not frappe.db.exists("Payment Entry", name):
				self.skipTest(f"{name} not on this site")

	def tearDown(self):
		frappe.db.rollback()

	def _messages(self):
		return " ".join(str(m) for m in frappe.get_message_log())

	# --- the real case ----------------------------------------------------

	def test_real_receipt_warns_and_names_the_invoices(self):
		msg = pe_rules.unallocated_receipt_message(frappe.get_doc("Payment Entry", REAL), submitted=True)
		self.assertIsNotNone(msg)
		self.assertIn("STP00012", msg)
		self.assertIn("5,69,430", msg)
		self.assertIn("10 outstanding invoice", msg)
		self.assertIn("MU/RM/26-27/4175", msg)  # newest first
		self.assertIn("MU/RM/26-27/4086", msg)
		self.assertIn("and 5 more", msg)
		self.assertIn("Payment Reconciliation", msg)
		self.assertIn("advance", msg)

	def test_submit_shows_the_warning_and_is_not_refused(self):
		doc = _draft_copy(REAL)
		doc.insert()
		frappe.clear_messages()
		doc.submit()
		self.assertEqual(doc.docstatus, 1)
		shown = self._messages()
		self.assertIn("not allocated to any invoice", shown)
		self.assertIn("STP00012", shown)

	def test_no_second_warning_after_the_forms_confirm(self):
		doc = _draft_copy(REAL)
		doc.insert()
		frappe.clear_messages()
		doc.set("__unallocated_confirmed", 1)
		doc.submit()
		self.assertNotIn("not allocated to any invoice", self._messages())

	def test_draft_check_for_the_form(self):
		doc = _draft_copy(REAL)
		msg = pe_rules.get_unallocated_receipt_warning(doc.as_dict())
		self.assertIn("Get Outstanding Invoices", msg)

	# --- the paths around it -------------------------------------------------

	def test_real_advance_does_not_warn(self):
		self.assertIsNone(pe_rules.unallocated_receipt_message(frappe.get_doc("Payment Entry", ADVANCE), True))
		doc = _draft_copy(ADVANCE)
		doc.insert()
		frappe.clear_messages()
		doc.submit()
		self.assertNotIn("not allocated", self._messages())

	def test_invoices_posted_after_the_receipt_do_not_count(self):
		first = frappe.db.sql(
			"select min(posting_date) from `tabSales Invoice` where customer='STP00012' and docstatus=1 and outstanding_amount > 1"
		)[0][0]
		doc = _draft_copy(REAL, posting_date=frappe.utils.add_days(first, -1))
		self.assertIsNone(pe_rules.unallocated_receipt_message(doc))

	def test_allocated_to_all_outstanding_does_not_warn(self):
		doc = _draft_copy(REAL)
		invoices = pe_rules.outstanding_invoices_left(doc.company, doc.party, doc.posting_date)
		for inv in invoices:
			doc.append("references", {
				"reference_doctype": "Sales Invoice", "reference_name": inv.name,
				"allocated_amount": inv.outstanding_amount,
			})
		# the rest of the money is unallocated, but nothing is left outstanding
		self.assertIsNone(pe_rules.unallocated_receipt_message(doc))

	def test_part_allocated_while_others_are_outstanding_warns(self):
		doc = _draft_copy(REAL)
		inv = pe_rules.outstanding_invoices_left(doc.company, doc.party, doc.posting_date)[0]
		doc.append("references", {
			"reference_doctype": "Sales Invoice", "reference_name": inv.name,
			"allocated_amount": inv.outstanding_amount,
		})
		doc.unallocated_amount = flt(doc.paid_amount) - flt(inv.outstanding_amount)
		msg = pe_rules.unallocated_receipt_message(doc)
		self.assertIn("9 outstanding invoice", msg)
		self.assertNotIn(inv.name, msg)

	def test_one_rupee_left_does_not_warn(self):
		doc = _draft_copy(REAL, unallocated_amount=1)
		self.assertIsNone(pe_rules.unallocated_receipt_message(doc))

	def test_supplier_payment_does_not_warn(self):
		doc = _draft_copy(REAL, payment_type="Pay")
		self.assertIsNone(pe_rules.unallocated_receipt_message(doc))
