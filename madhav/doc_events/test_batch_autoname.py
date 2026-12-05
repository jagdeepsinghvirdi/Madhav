"""Batch naming reads three fields of its Stock Entry instead of loading the
whole entry for every new batch (Stock Upload full-size test, 2 Dec 2026)."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import batch as batch_events


class TestBatchAutonameFromStockEntry(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_names_without_loading_the_stock_entry(self):
		se = frappe.db.get_value("Stock Entry",
			{"docstatus": 1, "company": "MADHAV UDYOG PRIVATE LIMITED", "stock_entry_type": "Material Receipt"}, "name")
		if not se:
			self.skipTest("no Material Receipt on this site")
		doc = frappe.new_doc("Batch")
		doc.reference_doctype, doc.reference_name = "Stock Entry", se
		real_get_doc = frappe.get_doc
		loaded = []

		def get_doc(*args, **kwargs):
			if args and args[0] == "Stock Entry":
				loaded.append(args)
			return real_get_doc(*args, **kwargs)

		with patch.object(batch_events.frappe, "get_doc", side_effect=get_doc):
			batch_events.autoname(doc, "autoname")
		self.assertEqual(loaded, [])
		self.assertTrue(doc.name.startswith("MUBT-"), doc.name)
		self.assertEqual(doc.batch_id, doc.name)
