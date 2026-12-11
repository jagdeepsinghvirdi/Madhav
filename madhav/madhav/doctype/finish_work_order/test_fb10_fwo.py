# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 10 (7 Dec 2026), point 2.1: the mill does not keep billet
pieces, so Pieces on the Finish Work Order's raw-material rows is optional.

PEN-WO-00660 (demo) could not be saved: "In Raw Materials, Pieces is required
in every row".
"""

import frappe
from frappe.tests.utils import FrappeTestCase


class TestRawMaterialPiecesOptional(FrappeTestCase):
	def test_field_is_not_required(self):
		self.assertFalse(frappe.get_meta("Raw Material Items").get_field("pieces").reqd)

	def test_row_without_pieces_is_not_missing_anything_for_pieces(self):
		doc = frappe.new_doc("Finish Work Order")
		row = doc.append("raw_materials", {
			"source_warehouse": "Raw Material RD - MUPL", "item_code": "RM000085", "qty": 3.753,
		})
		missing = " ".join(str(m) for m in row._get_missing_mandatory_fields())
		self.assertNotIn("Pieces", missing)
