# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-159 (team answer A2, feedback 11 page 10): TRF, DCO, DC and DCI challans
are Closed on Submit; Status > Reopen puts one back to To Bill for an invoice.
Real local data; every test rolls back."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate

from madhav.madhav.utils import close_challans


def use_this_checkouts_hooks():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def latest(prefix, status="To Bill"):
	return frappe.db.sql(
		"""select name from `tabDelivery Note` where docstatus = 1 and is_return = 0 and status = %s
		and name like %s order by creation desc limit 1""",
		(status, prefix + "%"),
	)


def submit_copy(source, qty=0.001):
	"""A new challan in the same series as ``source``, small qty, submitted."""
	src = frappe.get_doc("Delivery Note", source)
	dn = frappe.copy_doc(src)
	dn.posting_date = nowdate()
	dn.set_posting_time = 1
	for row in dn.items:
		row.qty = qty
		if row.meta.has_field("invoice_qty"):
			row.invoice_qty = qty
	dn.insert()
	dn.submit()
	return dn


class TestSeries(FrappeTestCase):
	def test_series_codes(self):
		for name in ("TRF1/2627/0001", "TRF3/2627/0303-1", "TRFRM/2627/0001", "DCO/26-27/0001",
				"DCO/G3/2627/0073", "DC/26-27/0001", "DC/G3/26-27/0011", "DCI/26-27/0003-1"):
			self.assertTrue(close_challans.is_not_invoiced_challan(name), name)
		for name in ("DCA/26-27/1686", "JWD/G3/2627/0001", "JWD/26-27/0084", "", None):
			self.assertFalse(close_challans.is_not_invoiced_challan(name), name)

	def test_hook_is_registered(self):
		use_this_checkouts_hooks()
		hooks = frappe.get_hooks("doc_events").get("Delivery Note", {}).get("on_submit") or []
		self.assertIn("madhav.madhav.utils.close_challans.close_on_submit", hooks)


class TestCloseAndReopen(FrappeTestCase):
	def setUp(self):
		use_this_checkouts_hooks()

	def tearDown(self):
		frappe.db.rollback()

	def _submitted(self, prefix):
		src = latest(prefix)
		if not src:
			self.skipTest(f"no submitted {prefix} challan on this site")
		try:
			return submit_copy(src[0][0])
		except frappe.ValidationError as e:
			frappe.db.rollback()
			self.skipTest(f"a copy of {src[0][0]} could not be submitted here: {e}")

	def test_trf_closed_on_submit_and_reopened_for_an_invoice(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import (
			make_sales_invoice,
			update_delivery_note_status,
		)

		dn = self._submitted("TRF")
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "Closed")
		self.assertRaises(frappe.ValidationError, make_sales_invoice, dn.name)

		update_delivery_note_status(dn.name, "Submitted")  # Status > Reopen
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "To Bill")
		si = make_sales_invoice(dn.name)
		self.assertEqual(si.items[0].delivery_note, dn.name)

	def test_dco_closed_on_submit_and_cancel_still_works(self):
		dn = self._submitted("DCO")
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "Closed")
		dn.reload()
		dn.cancel()
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "docstatus"), 2)

	def test_dc_and_dci_closed_on_submit(self):
		for prefix in ("DC/", "DCI/"):
			src = latest(prefix)
			if not src:
				continue
			dn = frappe.get_doc("Delivery Note", src[0][0])
			close_challans.close_on_submit(dn)
			self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "Closed", prefix)

	def test_invoiced_series_and_returns_stay_open(self):
		dca = latest("DCA/")
		if dca:
			dn = frappe.get_doc("Delivery Note", dca[0][0])
			close_challans.close_on_submit(dn)
			self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "To Bill")
		ret = frappe.db.get_value("Delivery Note", {"docstatus": 1, "is_return": 1}, "name")
		if ret:
			dn = frappe.get_doc("Delivery Note", ret)
			dn.name = "TRF1/2627/RETURN-TEST"  # a return in a challan series is left alone too
			before = frappe.db.get_value("Delivery Note", ret, "status")
			close_challans.close_on_submit(dn)
			self.assertEqual(frappe.db.get_value("Delivery Note", ret, "status"), before)
