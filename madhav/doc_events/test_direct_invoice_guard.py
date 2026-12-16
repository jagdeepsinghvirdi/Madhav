# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Audit 12 Dec 2026, gap 1: a direct invoice while a Delivery Note waits to be billed.

Since 6 Dec, Delivery Notes such as DCA/26-27/1694, 1703, 1711 and 1717 got a direct invoice
for the same customer and item (MU/RM/26-27/4155, 4115, 4116, 4134, 4135, 4150), typed
without the note. The note then stays To Bill for ever and its stock stays in the ERP (MAD-051).
On Sales Invoice validate, a row without a Delivery Note for an item the customer has on a note
still waiting to be billed (posted within 7 days) is refused; Finance Head may go ahead.

Real data from the 12 Dec copy of live; every test rolls back.
"""

from unittest.mock import patch

import frappe
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt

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


# Note -> the direct invoices typed after it for the same customer and item.
REAL_CASES = {
	"DCA/26-27/1694": ["MU/RM/26-27/4155"],
	"DCA/26-27/1703": ["MU/RM/26-27/4115", "MU/RM/26-27/4116"],
	"DCA/26-27/1711": ["MU/RM/26-27/4134", "MU/RM/26-27/4135"],
	"DCA/26-27/1717": ["MU/RM/26-27/4150"],
}
NOTE = "DCA/26-27/1703"  # STP00204, 7 Dec, To Bill, nothing billed; orders MU-SO26-00574 / 00595 open
DIRECT = "MU/RM/26-27/4116"  # its direct invoice for FG001071, 7 Dec, typed 37 min after the note
CLOSED_ORDER_NOTE = "DCA/26-27/1717"  # STP00549, FG002731; order MU-SO26-00448 Closed on 9 Dec 16:04
CLOSED_ORDER_DIRECT = "MU/RM/26-27/4150"


def _as_waiting(note):
	"""The note as it was when the direct invoice was typed: To Bill, nothing billed.
	(Several were Closed in the 12 Dec clean-up.)"""
	frappe.db.set_value("Delivery Note", note, {"status": "To Bill", "per_billed": 0}, update_modified=False)
	frappe.db.sql("update `tabDelivery Note Item` set billed_amt = 0 where parent = %s", note)


def _copy_of(invoice, **kw):
	"""A new draft like the real direct invoice: same customer, items, taxes and addresses."""
	src = frappe.get_doc("Sales Invoice", invoice)
	doc = frappe.copy_doc(src)
	doc.posting_date = src.posting_date
	doc.set_posting_time = 1
	doc.docstatus = 0
	doc.workflow_state = "Draft"
	doc.update(kw)
	return doc


def _from_the_note(note):
	"""Delivery Note > Create > Sales Invoice, dated today. The form copies the header Cost Center
	and Branch into the tax rows (accounting dimensions); the mapper alone does not."""
	inv = make_sales_invoice(note)
	for row in inv.get("taxes") or []:
		row.cost_center = row.cost_center or inv.get("cost_center") or inv.items[0].cost_center
		if row.meta.has_field("branch"):
			row.branch = row.get("branch") or inv.get("branch") or inv.items[0].get("branch")
	return inv


def _no_finance_head():
	return patch.object(si_rules.frappe, "get_roles", return_value=["Accounts User", "Sales User"])


class TestDirectInvoiceGuard(FrappeTestCase):
	def setUp(self):
		for name in [NOTE, DIRECT]:
			if not frappe.db.exists("Delivery Note" if name.startswith("DCA") else "Sales Invoice", name):
				self.skipTest(f"{name} not on this site")
		_as_waiting(NOTE)

	def tearDown(self):
		frappe.db.rollback()

	def _refused(self, doc):
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			doc.insert()
		return str(cm.exception)

	# --- the real cases -------------------------------------------------

	def test_real_direct_invoices_are_refused_and_name_the_note(self):
		for note, invoices in REAL_CASES.items():
			if not frappe.db.exists("Delivery Note", note):
				continue
			_as_waiting(note)
			for invoice in invoices:
				with self.subTest(note=note, invoice=invoice):
					msg = self._refused(_copy_of(invoice))
					self.assertIn(note, msg)
					self.assertIn("Create &gt; Sales Invoice", msg)
					self.assertIn("Only Finance Head", msg)

	def test_real_case_message(self):
		msg = self._refused(_copy_of(DIRECT))
		self.assertIn("STP00204", msg)
		self.assertIn("FG001071", msg)
		self.assertIn("waiting to be billed", msg)
		self.assertNotIn("Re-open", msg)

	def test_note_whose_order_is_closed_says_re_open_it(self):
		"""ERPNext makes no invoice from a note whose order is Closed, so the message says
		how to get there."""
		_as_waiting(CLOSED_ORDER_NOTE)
		msg = self._refused(_copy_of(CLOSED_ORDER_DIRECT))
		self.assertIn(CLOSED_ORDER_NOTE, msg)
		self.assertIn("MU-SO26-00448", msg)
		self.assertIn("Re-open", msg)

	# --- the normal path and the paths around it -------------------------

	def test_invoice_made_from_the_note_is_allowed(self):
		inv = _from_the_note(NOTE)  # dated today (12 Dec): the note is 5 days old
		with _no_finance_head():
			inv.insert()
		self.assertTrue(inv.name)
		self.assertTrue(all(d.delivery_note == NOTE for d in inv.items))

	def test_extra_row_on_the_invoice_from_the_note_is_allowed(self):
		"""An invoice made from the note that also has a typed row for the same item: the note
		is billed by this invoice, so it is not "waiting"."""
		inv = _from_the_note(NOTE)  # dated today (12 Dec): the note is 5 days old
		extra = frappe.copy_doc(inv.items[0])
		extra.delivery_note = None
		extra.dn_detail = None
		extra.qty = 0.1
		inv.append("items", extra)
		with _no_finance_head():
			inv.insert()

	def test_rest_of_a_partly_billed_note_from_the_note_is_allowed(self):
		row = frappe.get_all("Delivery Note Item", {"parent": NOTE}, ["name", "amount"])[0]
		frappe.db.set_value("Delivery Note Item", row.name, "billed_amt", flt(row.amount) / 2)
		frappe.db.set_value("Delivery Note", NOTE, "per_billed", 50)
		inv = _from_the_note(NOTE)  # dated today (12 Dec): the note is 5 days old
		with _no_finance_head():
			inv.insert()

	def test_direct_invoice_on_a_partly_billed_note_is_refused(self):
		row = frappe.get_all("Delivery Note Item", {"parent": NOTE}, ["name", "amount"])[0]
		frappe.db.set_value("Delivery Note Item", row.name, "billed_amt", flt(row.amount) / 2)
		frappe.db.set_value("Delivery Note", NOTE, "per_billed", 50)
		self.assertIn(NOTE, self._refused(_copy_of(DIRECT)))

	def test_fully_billed_note_does_not_stop_a_direct_invoice(self):
		frappe.db.set_value("Delivery Note", NOTE, {"per_billed": 100, "status": "Completed"})
		with _no_finance_head():
			_copy_of(DIRECT).insert()

	def test_note_row_of_the_item_fully_billed_does_not_stop_it(self):
		"""Partly billed note where the item's own row is already billed."""
		for row in frappe.get_all("Delivery Note Item", {"parent": NOTE}, ["name", "amount"]):
			frappe.db.set_value("Delivery Note Item", row.name, "billed_amt", row.amount)
		frappe.db.set_value("Delivery Note", NOTE, "per_billed", 99)
		with _no_finance_head():
			_copy_of(DIRECT).insert()

	def test_closed_note_does_not_stop_it(self):
		frappe.db.set_value("Delivery Note", NOTE, "status", "Closed")
		with _no_finance_head():
			_copy_of(DIRECT).insert()

	def test_note_older_than_7_days_does_not_stop_it(self):
		posted = frappe.db.get_value("Delivery Note", NOTE, "posting_date")
		with _no_finance_head():
			_copy_of(DIRECT, posting_date=add_days(posted, 8)).insert()
		msg = self._refused(_copy_of(DIRECT, posting_date=add_days(posted, 7)))
		self.assertIn(NOTE, msg)

	def test_other_item_is_allowed(self):
		doc = _copy_of(DIRECT)
		on_note = frappe.get_all("Delivery Note Item", {"parent": NOTE}, pluck="item_code")
		other = frappe.db.get_value(
			"Item", {"item_group": "FINISH GOODS", "disabled": 0, "name": ["not in", on_note]}, "name"
		)
		for d in doc.items:
			d.item_code = other
		self.assertEqual(si_rules.notes_waiting_to_be_billed(doc), [])

	def test_other_customer_is_allowed(self):
		doc = _copy_of(DIRECT)
		doc.customer = frappe.db.get_value("Customer", {"name": ["!=", doc.customer], "disabled": 0}, "name")
		self.assertEqual(si_rules.notes_waiting_to_be_billed(doc), [])

	def test_return_is_allowed(self):
		doc = _copy_of(DIRECT, is_return=1)
		self.assertEqual(si_rules.notes_waiting_to_be_billed(doc), [])

	def test_amended_direct_invoice_is_refused_too(self):
		"""(Called directly: India Compliance refuses the amended name's length on its own.)"""
		doc = _copy_of(DIRECT, amended_from=DIRECT)
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			si_rules.refuse_direct_invoice_when_note_waits(doc)
		self.assertIn(NOTE, str(cm.exception))

	def test_submitted_invoice_is_not_checked_again(self):
		"""Cancel runs no validate, and an invoice already submitted is left alone."""
		doc = frappe.get_doc("Sales Invoice", DIRECT)
		with _no_finance_head():
			si_rules.refuse_direct_invoice_when_note_waits(doc)

	def test_finance_head_may_go_ahead(self):
		frappe.clear_messages()
		with patch.object(si_rules.frappe, "get_roles", return_value=["Accounts User", "Finance Head"]):
			doc = _copy_of(DIRECT)
			doc.insert()
		self.assertTrue(doc.name)
		shown = " ".join(str(m) for m in frappe.get_message_log())
		self.assertIn(NOTE, shown)
		self.assertIn("allowed", shown)


# ----------------------------------------------------------------------
# MAD-209 (team, demo 14 Dec 2026): a different length is a different product line
# ----------------------------------------------------------------------

LENGTH_NOTE = "DCA/26-27/1709"  # STP00012, 8 Dec, FG002776 5.62 m, 316 pcs, order line aohjkovdgf
LENGTH_NOTE_INVOICE = "MU/RM/26-27/4128"  # the invoice made from it (8 Dec)
TEAM_DATE = "2026-12-14"


def _direct_copy_of_the_note_invoice(**row):
	"""The team's invoice of 14 Dec: STP00012, FG002776 typed without a Delivery Note, with the
	customer's taxes and addresses as the real invoice of the note has them."""
	doc = _copy_of(LENGTH_NOTE_INVOICE, posting_date=TEAM_DATE)
	for d in doc.items:
		d.delivery_note = None
		d.dn_detail = None
		d.sales_order = None
		d.so_detail = None
		d.update(row)
	return doc


class TestDirectInvoiceGuardLength(FrappeTestCase):
	def setUp(self):
		for doctype, name in (("Delivery Note", LENGTH_NOTE), ("Sales Invoice", LENGTH_NOTE_INVOICE)):
			if not frappe.db.exists(doctype, name):
				self.skipTest(f"{name} not on this site")
		_as_waiting(LENGTH_NOTE)
		self.note_row = frappe.get_all(
			"Delivery Note Item", {"parent": LENGTH_NOTE}, ["name", "so_detail", "against_sales_order"]
		)[0]

	def tearDown(self):
		frappe.db.rollback()

	def _refused(self, doc):
		with _no_finance_head(), self.assertRaises(frappe.ValidationError) as cm:
			doc.insert()
		return str(cm.exception)

	def _waiting(self, doc):
		return [n.name for n in si_rules.notes_waiting_to_be_billed(doc)]

	# --- the team's case ---------------------------------------------------

	def test_team_case_other_length_is_allowed(self):
		"""6.200 m, 25 pcs, 3.200 t of FG002776 while the 5.62 m note waits: allowed."""
		doc = _direct_copy_of_the_note_invoice(length_size=6.2, pieces=25, qty=3.2)
		with _no_finance_head():
			doc.insert()
		self.assertTrue(doc.name)

	def test_same_item_and_length_is_still_refused(self):
		msg = self._refused(_direct_copy_of_the_note_invoice(length_size=5.62, pieces=25, qty=3.2))
		self.assertIn(LENGTH_NOTE, msg)
		self.assertIn("FG002776 (5.620 m)", msg)
		self.assertIn("same item and length", msg)
		self.assertIn("Create &gt; Sales Invoice", msg)

	def test_length_compared_to_3_decimals(self):
		self.assertEqual(self._waiting(_direct_copy_of_the_note_invoice(length_size=5.6204)), [LENGTH_NOTE])
		self.assertEqual(self._waiting(_direct_copy_of_the_note_invoice(length_size=5.621)), [])
		self.assertEqual(self._waiting(_direct_copy_of_the_note_invoice(length_size=5.619)), [])

	def test_order_line_length_counts_too(self):
		"""The note row's Length Size is the batch's average length; its order line's length
		(Length Size SO) is the product line too."""
		frappe.db.set_value("Delivery Note Item", self.note_row.name, {"length_size": 5.55, "length_sizeso": 5.62})
		self.assertEqual(self._waiting(_direct_copy_of_the_note_invoice(length_size=5.62)), [LENGTH_NOTE])
		self.assertEqual(self._waiting(_direct_copy_of_the_note_invoice(length_size=5.55)), [LENGTH_NOTE])
		self.assertEqual(self._waiting(_direct_copy_of_the_note_invoice(length_size=6.2)), [])

	def test_invoice_row_without_length_is_refused_as_before(self):
		msg = self._refused(_direct_copy_of_the_note_invoice(length_size=0))
		self.assertIn(LENGTH_NOTE, msg)

	def test_note_row_without_length_is_refused_as_before(self):
		frappe.db.set_value("Delivery Note Item", self.note_row.name, {"length_size": 0, "length_sizeso": 0})
		msg = self._refused(_direct_copy_of_the_note_invoice(length_size=6.2))
		self.assertIn(LENGTH_NOTE, msg)
		self.assertIn("FG002776</li>", msg)  # no length to show

	def test_two_rows_only_the_same_length_counts(self):
		doc = _direct_copy_of_the_note_invoice(length_size=6.2)
		extra = frappe.copy_doc(doc.items[0])
		extra.length_size = 5.62
		doc.append("items", extra)
		msg = self._refused(doc)
		self.assertIn("FG002776 (5.620 m)", msg)
		self.assertNotIn("6.200", msg)

	# --- the order line ----------------------------------------------------

	def test_other_order_line_same_length_is_allowed(self):
		other = frappe.db.get_value(
			"Sales Order Item",
			{"item_code": "FG002776", "name": ["!=", self.note_row.so_detail], "docstatus": 1},
			["name", "parent"],
			as_dict=True,
		)
		if not other:
			self.skipTest("no other order line of FG002776")
		doc = _direct_copy_of_the_note_invoice(length_size=5.62, sales_order=other.parent, so_detail=other.name)
		self.assertEqual(self._waiting(doc), [])

	def test_same_order_line_same_length_is_refused(self):
		doc = _direct_copy_of_the_note_invoice(
			length_size=5.62, sales_order=self.note_row.against_sales_order, so_detail=self.note_row.so_detail
		)
		self.assertEqual(self._waiting(doc), [LENGTH_NOTE])
		with _no_finance_head(), self.assertRaises(frappe.ValidationError):
			si_rules.refuse_direct_invoice_when_note_waits(doc)

	def test_same_order_line_other_length_is_allowed(self):
		doc = _direct_copy_of_the_note_invoice(
			length_size=6.2, sales_order=self.note_row.against_sales_order, so_detail=self.note_row.so_detail
		)
		self.assertEqual(self._waiting(doc), [])

	def test_note_row_without_order_line_still_counts(self):
		"""Only two different order lines tell the rows apart; a note row without one does not."""
		frappe.db.set_value("Delivery Note Item", self.note_row.name, {"so_detail": None, "against_sales_order": None})
		doc = _direct_copy_of_the_note_invoice(
			length_size=5.62, sales_order=self.note_row.against_sales_order, so_detail=self.note_row.so_detail
		)
		self.assertEqual(self._waiting(doc), [LENGTH_NOTE])

	# --- unchanged around it -------------------------------------------------

	def test_finance_head_may_still_go_ahead(self):
		frappe.clear_messages()
		with patch.object(si_rules.frappe, "get_roles", return_value=["Accounts User", "Finance Head"]):
			doc = _direct_copy_of_the_note_invoice(length_size=5.62)
			doc.insert()
		self.assertIn(LENGTH_NOTE, " ".join(str(m) for m in frappe.get_message_log()))
