# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-216 / MAD-158 (team answer, 15 Dec 2026): Delivery Note first, from a start date.

From 21 Dec 2026 the team raises a Delivery Note before every sales invoice, for every customer.
Selling Settings "Delivery Note first from" (empty = off): on an invoice of MADHAV UDYOG PRIVATE
LIMITED posted on or after it, every stock-item row must come from a Delivery Note row, unless
Update Stock is ticked (scrap). Returns, credit and debit notes, other companies, non-stock items
and invoices dated before the start are left alone. No override.

Real data from the 12 Dec copy of live, the start date set to today; every test rolls back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from madhav.doc_events import sales_invoice as si_rules
from madhav.doc_events.test_direct_invoice_guard import (
	DIRECT,
	NOTE,
	_as_waiting,
	_copy_of,
	_from_the_note,
	_no_finance_head,
	_reset_hooks,
)

_dev_mode = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


START = nowdate()  # plays 21 Dec 2026
SCRAP_INVOICE_ITEM_GROUP = "SCRAP"


def _set_start(value):
	frappe.db.set_single_value("Selling Settings", si_rules.DN_FIRST_FIELD, value)


class TestDeliveryNoteFirst(FrappeTestCase):
	def setUp(self):
		if not frappe.get_meta("Selling Settings").has_field(si_rules.DN_FIRST_FIELD):
			self.skipTest("Selling Settings has no 'Delivery Note first from' (run the patch)")
		for doctype, name in (("Delivery Note", NOTE), ("Sales Invoice", DIRECT)):
			if not frappe.db.exists(doctype, name):
				self.skipTest(f"{name} not on this site")
		_set_start(START)

	def tearDown(self):
		frappe.db.rollback()

	def _direct(self, **kw):
		"""A real direct invoice (STP00204, FG001071, typed without its note) as a new draft
		dated today. Its note DCA/26-27/1703 is more than 7 days old, so only this rule speaks."""
		kw.setdefault("posting_date", START)
		return _copy_of(DIRECT, **kw)

	def _refused(self, doc):
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			doc.insert()
		return str(cm.exception)

	# --- the rule ------------------------------------------------------------

	def test_direct_invoice_from_the_start_is_refused_naming_the_rows(self):
		doc = self._direct()
		msg = self._refused(doc)
		self.assertIn("every sales invoice is made from a Delivery Note", msg)
		for d in doc.items:
			self.assertIn(f"Row {d.idx}: <strong>{d.item_code}</strong>", msg)
		self.assertIn(frappe.utils.formatdate(START), msg)
		self.assertIn("Create &gt; Sales Invoice", msg)

	def test_finance_head_is_refused_too(self):
		with patch.object(si_rules.frappe, "get_roles", return_value=["Accounts User", "Finance Head"]):
			with self.assertRaises(frappe.ValidationError):
				self._direct().insert()

	def test_off_when_empty(self):
		_set_start(None)
		self.assertIsNone(si_rules.delivery_note_first_from())
		with _no_finance_head():
			self._direct().insert()

	def test_invoice_dated_before_the_start_is_allowed(self):
		"""An old invoice amended keeps its date."""
		doc = self._direct(posting_date=add_days(START, -1), amended_from=DIRECT)
		self.assertEqual(si_rules.rows_without_delivery_note(doc), [])
		_set_start(add_days(START, 1))
		with _no_finance_head():
			self._direct().insert()

	def test_submit_of_a_draft_saved_before_is_refused(self):
		_set_start(None)
		doc = self._direct()
		with _no_finance_head():
			doc.insert()
		_set_start(START)
		with _no_finance_head(), self.assertRaises(frappe.ValidationError):
			doc.submit()

	# --- what it must not hit --------------------------------------------------

	def test_invoice_made_from_the_note_is_allowed(self):
		_as_waiting(NOTE)
		inv = _from_the_note(NOTE)
		inv.posting_date = START
		inv.set_posting_time = 1
		self.assertTrue(all(d.delivery_note and d.dn_detail for d in inv.items))
		with _no_finance_head():
			inv.insert()

	def test_extra_typed_row_on_an_invoice_from_the_note_is_refused(self):
		_as_waiting(NOTE)
		inv = _from_the_note(NOTE)
		extra = frappe.copy_doc(inv.items[0])
		extra.delivery_note = None
		extra.dn_detail = None
		extra.qty = 0.1
		extra.idx = None  # numbered as the next row
		inv.append("items", extra)
		rows = si_rules.rows_without_delivery_note(inv)
		self.assertEqual([d.idx for d in rows], [len(inv.items)])
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			inv.insert()
		self.assertIn(f"Row {len(inv.items)}:", str(cm.exception))
		self.assertNotIn("Row 1:", str(cm.exception))

	def test_row_with_note_but_no_note_row_is_refused(self):
		_as_waiting(NOTE)
		inv = _from_the_note(NOTE)
		inv.items[0].dn_detail = None
		self.assertEqual(len(si_rules.rows_without_delivery_note(inv)), 1)

	def test_update_stock_is_allowed(self):
		self.assertEqual(si_rules.rows_without_delivery_note(self._direct(update_stock=1)), [])

	def test_scrap_invoice_gets_update_stock_and_is_allowed(self):
		scrap = frappe.db.get_value(
			"Item", {"item_group": SCRAP_INVOICE_ITEM_GROUP, "disabled": 0, "is_stock_item": 1}, "name"
		)
		if not scrap:
			self.skipTest("no scrap item")
		doc = self._direct()
		for d in doc.items:
			d.item_code = scrap
		si_rules.scrap_takes_stock(doc)  # before_validate, as on Save
		self.assertTrue(doc.update_stock)
		self.assertEqual(si_rules.rows_without_delivery_note(doc), [])

	def test_returns_credit_and_debit_notes_are_allowed(self):
		self.assertEqual(si_rules.rows_without_delivery_note(self._direct(is_return=1)), [])
		self.assertEqual(si_rules.rows_without_delivery_note(self._direct(is_debit_note=1)), [])

	def test_non_stock_items_are_allowed(self):
		service = frappe.db.get_value("Item", {"is_stock_item": 0, "disabled": 0, "has_variants": 0}, "name")
		doc = self._direct()
		for d in doc.items:
			d.item_code = service
		self.assertEqual(si_rules.rows_without_delivery_note(doc), [])

	def test_other_company_is_allowed(self):
		self.assertEqual(si_rules.rows_without_delivery_note(self._direct(company="Some Other Company")), [])

	def test_opening_invoice_is_allowed(self):
		self.assertEqual(si_rules.rows_without_delivery_note(self._direct(is_opening="Yes")), [])

	def test_start_date_is_read_as_a_date(self):
		self.assertEqual(si_rules.delivery_note_first_from(), getdate(START))
