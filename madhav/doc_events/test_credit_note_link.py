# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Audit 12 Dec 2026, gap 7: credit notes without the original invoice.

The 10 credit notes since 1 Nov with no Return Against (12 Dec copy of live):
* 6 change only the value (Qty 0) of stock items, Update Stock off: rate differences and
  discounts, e.g. CNS/RM/2627/0048 (STP00204, Rs 30.4 lakh, "Agst Inv No.MU/RM/26-27/3584").
  ERPNext refuses Return Against on such a note ("Atleast one item should be entered with
  negative quantity"), so the team names the invoice in Remarks; all 6 do.
* 4 are on the service item SR000075 (job work, Unit 3), against the party's debit note.

Rule chosen:
* A credit note that takes quantity back on a stock item (Update Stock, or a stock-item row
  with Qty below 0) needs Return Against.
* A value-only note (every Qty 0) on stock items must name a submitted invoice of the same
  customer in Remarks.
* Notes on non-stock items only are left alone. Finance Head may go ahead.

Every test rolls back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import sales_invoice as si_rules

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


VALUE_ONLY_STOCK = [
	"CNS/RM/2627/0046", "CNS/RM/2627/0047", "CNS/RM/2627/0048", "CNS/RM/2627/0049",
	"CNS/G3/2627/0110", "CNS/RM/2627/0051",
]
SERVICE = ["CNS/G3/2627/0094", "CNS/G3/2627/0100", "CNS/G3/2627/0102", "CNS/G3/2627/0103"]
QTY_RETURN = "CNS/RM/2627/0050"  # FS000820, Qty -1.33, Update Stock off, against MU/RM/26-27/3006
STOCK_RETURN = "CNS/G3/2627/0095"  # FGG00001, Qty -1.046, Update Stock on, against MU/G3/26-27/1330


def _copy_of(name, **kw):
	src = frappe.get_doc("Sales Invoice", name)
	doc = frappe.copy_doc(src)
	doc.docstatus = 0
	doc.workflow_state = "Draft"
	doc.posting_date = src.posting_date
	doc.set_posting_time = 1
	doc.update(kw)
	return doc


def _no_finance_head():
	return patch.object(si_rules.frappe, "get_roles", return_value=["Accounts User"])


class TestCreditNoteLink(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Sales Invoice", "CNS/RM/2627/0048"):
			self.skipTest("credit notes of the 12 Dec copy not on this site")

	def tearDown(self):
		frappe.db.rollback()

	def _refused(self, doc):
		"""Saved as the form saves it: the whole validate runs."""
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			doc.insert()
		return str(cm.exception)

	# --- the real notes ---------------------------------------------------

	def test_real_value_only_notes_name_their_invoice_and_pass(self):
		for name in VALUE_ONLY_STOCK:
			if not frappe.db.exists("Sales Invoice", name):
				continue
			with self.subTest(name=name):
				doc = _copy_of(name)
				self.assertTrue(si_rules.invoices_named_in(doc.remarks, doc.customer), doc.remarks)
				self.assertIsNone(si_rules.credit_note_link_problem(doc))

	def test_real_value_only_note_saves(self):
		doc = _copy_of("CNS/RM/2627/0048")
		with _no_finance_head():
			doc.insert()
		self.assertTrue(doc.name)

	def test_value_only_note_without_the_invoice_in_remarks_is_refused(self):
		msg = self._refused(_copy_of("CNS/RM/2627/0048", remarks="Being credit note for rate difference"))
		self.assertIn("FG001300", msg)
		self.assertIn("Remarks", msg)
		self.assertIn("STP00204", msg)
		self.assertIn("Only Finance Head", msg)
		self.assertIn("Remarks", self._refused(_copy_of("CNS/RM/2627/0048", remarks="")))

	def test_invoice_of_another_customer_in_remarks_is_refused(self):
		other = frappe.db.get_value(
			"Sales Invoice", {"docstatus": 1, "is_return": 0, "customer": ["!=", "STP00204"]}, "name"
		)
		self.assertIn("Remarks", self._refused(_copy_of("CNS/RM/2627/0048", remarks=f"Agst Inv No. {other}")))

	def test_service_notes_are_left_alone(self):
		for name in SERVICE:
			with self.subTest(name=name):
				self.assertIsNone(si_rules.credit_note_link_problem(_copy_of(name, remarks="")))

	# --- notes that take quantity back ------------------------------------

	def test_qty_return_without_return_against_is_refused(self):
		msg = self._refused(_copy_of(QTY_RETURN, return_against=None))
		self.assertIn("FS000820", msg)
		self.assertIn("Return Against", msg)
		self.assertIn("Create &gt; Return / Credit Note", msg)

	def test_update_stock_return_without_return_against_is_refused(self):
		self.assertIn("FGG00001", self._refused(_copy_of(STOCK_RETURN, return_against=None)))

	def test_return_made_from_the_invoice_is_allowed(self):
		from madhav.madhav.override.sales_return import make_sales_invoice_return

		ret = make_sales_invoice_return("MU/RM/26-27/3006")
		self.assertEqual(ret.return_against, "MU/RM/26-27/3006")
		with _no_finance_head():
			si_rules.credit_note_needs_its_invoice(ret)

	def test_real_return_with_return_against_is_allowed(self):
		with _no_finance_head():
			si_rules.credit_note_needs_its_invoice(_copy_of(QTY_RETURN))
			si_rules.credit_note_needs_its_invoice(_copy_of(STOCK_RETURN))

	def test_amended_note_follows_the_same_rule(self):
		"""(Called directly: India Compliance refuses the amended name's length on its own.)"""
		doc = _copy_of(QTY_RETURN, return_against=None, amended_from=QTY_RETURN)
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			si_rules.credit_note_needs_its_invoice(doc)
		self.assertIn("Return Against", str(cm.exception))

	def test_invoice_and_submitted_note_are_not_checked(self):
		with _no_finance_head():
			si_rules.credit_note_needs_its_invoice(_copy_of("MU/RM/26-27/3006"))
			doc = frappe.get_doc("Sales Invoice", "CNS/RM/2627/0048")
			doc.remarks = ""
			si_rules.credit_note_needs_its_invoice(doc)  # submitted: cancel runs no validate

	def test_finance_head_may_go_ahead(self):
		frappe.clear_messages()
		with patch.object(si_rules.frappe, "get_roles", return_value=["Accounts User", "Finance Head"]):
			doc = _copy_of(QTY_RETURN, return_against=None)
			doc.insert()
		self.assertTrue(doc.name)
		shown = " ".join(str(m) for m in frappe.get_message_log())
		self.assertIn("FS000820", shown)
		self.assertIn("allowed", shown)
