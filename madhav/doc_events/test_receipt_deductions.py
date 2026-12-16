# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-160 / MAD-217 (15 Dec 2026): a receipt whose Paid Amount includes the deductions.

Demo receipt RDCA-26-27-04800 (team): Receive, Paid Amount 9,00,812, allocated 9,00,812 to
MU/RM/26-27/4027, deductions TDS 901 + discount 10,000. ERPNext credits the customer Paid Amount
+ deductions, so 10,901 is left unallocated: an advance the customer never paid. The right
entry: Paid Amount = money received = 9,00,812 - 10,901 = 8,89,911, allocated 9,00,812,
unallocated 0.

Refused on validate (Save and Submit); the form offers to set the Paid Amount
(public/js/payment_entry.js). The unallocated-receipt warning (07fd512) stays quiet for such a
receipt. Built the way the form does (Sales Invoice > Create > Payment) on a real outstanding
invoice of the 12 Dec copy of live; every test rolls back.
"""

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.doc_events import payment_entry as pe_rules

_dev_mode = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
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


COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
BANK = "03422320006287 - HDFC BANK LTD - MUPL"  # where RDCA-26-27-04804 (STP00142) was received
TDS = "TDS Receivable - MUPL"
DISCOUNT = "DISCOUNT (PAID) - MUPL"
TDS_AMOUNT = 901
DISCOUNT_AMOUNT = 10000
DEDUCTIONS = TDS_AMOUNT + DISCOUNT_AMOUNT


def _outstanding_invoice():
	return frappe.db.sql(
		"""select name, customer, cost_center, outstanding_amount from `tabSales Invoice`
		where docstatus = 1 and is_return = 0 and company = %s and outstanding_amount = grand_total
			and grand_total between 500000 and 1500000
		order by posting_date desc, name desc limit 1""",
		COMPANY,
		as_dict=True,
	)


class TestReceiptDeductions(FrappeTestCase):
	def setUp(self):
		found = _outstanding_invoice()
		for name in (BANK, TDS, DISCOUNT):
			if not frappe.db.exists("Account", name):
				self.skipTest(f"{name} not on this site")
		if not found:
			self.skipTest("no outstanding invoice")
		self.inv = found[0]
		self.full = flt(self.inv.outstanding_amount)  # plays 9,00,812

	def tearDown(self):
		frappe.db.rollback()

	def _receipt(self, paid=None, allocate=True, deductions=((TDS, TDS_AMOUNT), (DISCOUNT, DEDUCTIONS - TDS_AMOUNT))):
		"""Sales Invoice > Create > Payment, then what the team typed: the Paid Amount, the
		allocation and the deductions."""
		pe = get_payment_entry("Sales Invoice", self.inv.name)
		pe.paid_to = BANK
		pe.paid_to_account_currency = "INR"
		pe.reference_no = "MAD217-TEST"
		pe.reference_date = pe.posting_date
		paid = self.full if paid is None else paid
		pe.paid_amount = pe.received_amount = paid
		pe.base_paid_amount = pe.base_received_amount = paid
		if allocate:
			pe.references[0].allocated_amount = self.full
		else:
			pe.set("references", [])
		for account, amount in deductions:
			pe.append("deductions", {"account": account, "cost_center": self.inv.cost_center, "amount": amount})
		pe.set_amounts()
		return pe

	# --- the team's case ---------------------------------------------------

	def test_team_case_is_refused_with_the_figure(self):
		pe = self._receipt()
		self.assertAlmostEqual(flt(pe.unallocated_amount), DEDUCTIONS)
		with self.assertRaises(frappe.ValidationError) as cm:
			pe.insert()
		msg = str(cm.exception)
		should_be = frappe.utils.fmt_money(self.full - DEDUCTIONS, currency="INR")
		self.assertIn(should_be, msg)
		self.assertIn("must be the money received", msg)
		self.assertIn(self.inv.customer, msg)
		self.assertIn(TDS, msg)

	def test_the_fix_the_form_offers(self):
		fix = pe_rules.get_receipt_deduction_fix(self._receipt().as_dict())
		self.assertEqual(fix.paid_amount, self.full - DEDUCTIONS)
		self.assertEqual(fix.received_amount, self.full - DEDUCTIONS)
		self.assertEqual(fix.base_paid_amount, self.full - DEDUCTIONS)
		self.assertIn("must be the money received", fix.message)

	def test_right_entry_submits_and_credits_the_invoice_only(self):
		"""Paid Amount 8,89,911 (the money), allocated 9,00,812, deductions 10,901: no advance."""
		pe = self._receipt(paid=self.full - DEDUCTIONS)
		pe.insert()
		self.assertEqual(flt(pe.unallocated_amount), 0)
		self.assertEqual(flt(pe.difference_amount), 0)
		pe.submit()
		credit = frappe.db.sql(
			"""select sum(credit) - sum(debit) from `tabGL Entry`
			where voucher_no = %s and party = %s and is_cancelled = 0""",
			(pe.name, self.inv.customer),
		)[0][0]
		self.assertEqual(flt(credit), self.full)  # the invoice, nothing more
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", self.inv.name, "outstanding_amount")), 0)
		pe.reload()
		pe.cancel()  # and back
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", self.inv.name, "outstanding_amount")), self.full)

	def test_submit_of_an_old_draft_is_refused_too(self):
		"""A draft saved before this check: Submit runs validate again."""
		pe = self._receipt()
		pe.flags.ignore_validate = True
		pe.insert()
		pe.flags.ignore_validate = False
		with self.assertRaises(frappe.ValidationError):
			pe.submit()

	def test_unallocated_warning_stays_quiet(self):
		"""One pop-up, not two: the 07fd512 dialog does not also warn about the same amount."""
		self.assertIsNone(pe_rules.get_unallocated_receipt_warning(self._receipt().as_dict()))

	def test_within_one_rupee(self):
		pe = self._receipt(paid=self.full + 0.8)
		self.assertIsNotNone(pe_rules.deductions_left_unallocated(pe))
		pe = self._receipt(paid=self.full + 1.5)
		self.assertIsNone(pe_rules.deductions_left_unallocated(pe))

	# --- not to break --------------------------------------------------------

	def test_advance_without_references_is_allowed(self):
		pe = self._receipt(allocate=False)
		self.assertAlmostEqual(flt(pe.unallocated_amount), self.full + DEDUCTIONS)
		self.assertIsNone(pe_rules.deductions_left_unallocated(pe))
		pe.insert()

	def test_genuine_unallocated_amount_is_allowed(self):
		"""Money left over beyond the deductions: an advance (the 07fd512 warning may apply)."""
		pe = self._receipt(paid=self.full + 50000)
		self.assertAlmostEqual(flt(pe.unallocated_amount), 50000 + DEDUCTIONS)
		self.assertIsNone(pe_rules.deductions_left_unallocated(pe))
		pe.insert()

	def test_receipt_without_deductions_is_allowed(self):
		pe = self._receipt(deductions=())
		self.assertEqual(flt(pe.unallocated_amount), 0)
		pe.insert()

	def test_round_off_deduction_fully_allocated_is_allowed(self):
		pe = self._receipt(paid=self.full - 0.5, deductions=((DISCOUNT, 0.5),))
		self.assertEqual(flt(pe.unallocated_amount), 0)
		self.assertIsNone(pe_rules.deductions_left_unallocated(pe))
		pe.insert()

	def test_exchange_gain_loss_rows_do_not_count(self):
		pe = self._receipt(deductions=())
		pe.append("deductions", {"account": DISCOUNT, "cost_center": self.inv.cost_center, "amount": DEDUCTIONS, "is_exchange_gain_loss": 1})
		pe.unallocated_amount = DEDUCTIONS
		self.assertIsNone(pe_rules.deductions_left_unallocated(pe))

	def test_pay_and_internal_transfer_are_not_checked(self):
		for payment_type in ("Pay", "Internal Transfer"):
			pe = self._receipt()
			pe.payment_type = payment_type
			self.assertIsNone(pe_rules.deductions_left_unallocated(pe), payment_type)

	def test_supplier_receipt_is_not_checked(self):
		pe = self._receipt()
		pe.party_type = "Supplier"
		self.assertIsNone(pe_rules.deductions_left_unallocated(pe))
