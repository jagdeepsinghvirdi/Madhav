# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-175 (audit finding 15, 8 Dec 2026): change history on the screens where most custom
work happens. Finish Work Order, Stock Transfer, Production Plan, the reservation tool,
Material Request and Quality Inspection kept no history, so edits and approval times could
not be checked. Track Changes is now on for all six.
"""

import frappe
from frappe.tests.utils import FrappeTestCase

DOCTYPES = (
	"Finish Work Order",
	"Stock Transfer",
	"Batch Wise Reservation Tool",
	"Production Plan",
	"Material Request",
	"Quality Inspection",
)


class TestTrackChanges(FrappeTestCase):
	def test_track_changes_on(self):
		for dt in DOCTYPES:
			self.assertEqual(frappe.get_meta(dt).track_changes, 1, dt)

	def test_an_edit_leaves_a_version(self):
		"""Editing a real draft Stock Transfer writes a Version row (Frappe skips versions in tests unless asked)."""
		name = frappe.db.get_value("Stock Transfer", {"docstatus": 0}, "name")
		if not name:
			self.skipTest("no draft Stock Transfer")
		field = next(
			(f.fieldname for f in frappe.get_meta("Stock Transfer").fields if f.fieldtype in ("Small Text", "Text", "Data") and not f.read_only),
			None,
		)
		if not field:
			self.skipTest("no editable text field")
		doc = frappe.get_doc("Stock Transfer", name)
		before = frappe.db.count("Version", {"ref_doctype": "Stock Transfer", "docname": name})
		doc.set(field, (doc.get(field) or "") + " (test edit)")
		doc.flags.ignore_validate = True
		doc.flags.ignore_permissions = True
		doc.save(ignore_version=False)
		self.assertEqual(frappe.db.count("Version", {"ref_doctype": "Stock Transfer", "docname": name}), before + 1)
		frappe.db.rollback()
