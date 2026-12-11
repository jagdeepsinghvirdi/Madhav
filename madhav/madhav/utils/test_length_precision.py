# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-105 (8 Dec 2026): bar lengths have 3 decimals (625 batches locally, e.g.
11.725 m from Stock Upload), but two places kept only 2:

- Party Transfer Item `length` was precision 2 (decimal(21,2)), so cancelling a
  Party Transfer re-created the reservation with 11.73 instead of 11.725.
- Batch `average_length` was precision 2 in the app's own Custom Field; live keeps
  3 only through a site Property Setter, which a new site or a reset would lose.
"""

import frappe
from frappe.tests.utils import FrappeTestCase


def _column_type(table, column):
	rows = frappe.db.sql(
		"""select column_type from information_schema.columns
		where table_schema = database() and table_name = %s and column_name = %s""",
		(table, column),
	)
	return rows[0][0] if rows else None


class TestLengthPrecision(FrappeTestCase):
	def test_party_transfer_item_length_keeps_three_decimals(self):
		field = frappe.get_meta("Party Transfer Item").get_field("length")
		self.assertEqual(str(field.precision), "3")
		self.assertEqual(_column_type("tabParty Transfer Item", "length"), "decimal(21,3)")

	def test_party_transfer_item_stores_11_725(self):
		parent = frappe.db.get_value("Party Transfer", {}, "name")
		if not parent:
			self.skipTest("no Party Transfer on this site")
		row = frappe.db.get_value("Party Transfer Item", {"parent": parent}, "name")
		frappe.db.set_value("Party Transfer Item", row, "length", 11.725, update_modified=False)
		self.assertEqual(float(frappe.db.get_value("Party Transfer Item", row, "length")), 11.725)
		frappe.db.rollback()

	def test_batch_length_is_three_decimals_in_the_app(self):
		"""The app's own Custom Field says 3, not only the site's Property Setter."""
		cf = frappe.db.get_value(
			"Custom Field", {"dt": "Batch", "fieldname": "average_length"}, "precision"
		)
		self.assertEqual(str(cf), "3")
