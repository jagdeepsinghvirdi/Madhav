# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Stock Upload (team requirement, 30 Nov 2026). Scenario checks on real data:
tools/stock_upload_check.py in the project notes."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.doctype.stock_upload import stock_upload as su

TEAM_SHEET = [
	["Name - Stock Report-Sales", None, None],
	["CUSTOMER ID", "CUSTOMER NAME", "CUSTOMER PO NUMBER", "SALE ORDER ID", "ITEM CODE", "ITEM NAME", "LENGTH",
		"Assorted Length", "PCS ", "QUANTITY/MT", "WARE HOUSE", "Section Weight", "Rate"],
	["STP00012", "Action Construction", 12345, "MU-SO26-00600", "FG002699", "A 90X90X10", 6.75, None, 110, 10,
		"Finished Goods RD - MUPL", "12.1", 56000],
	[None, None, None, None, None, None, None, None, None, None],
	[None, None, None, None, None, None, None, "TOTAL", 110, 10],
	["", "", "", "", "FG003792", "MC 200X75", "", "F/L", "61", "15", "Quality Inspection RD - MUPL", "", "52000"],
]


class TestParseRows(FrappeTestCase):
	def test_reads_the_team_stock_report_headings(self):
		rows = su.parse_rows(TEAM_SHEET)
		self.assertEqual(len(rows), 2)  # title, blank and TOTAL rows skipped
		a, b = rows
		self.assertEqual((a["customer"], a["po_no"], a["sales_order"], a["item_code"]),
			("STP00012", "12345", "MU-SO26-00600", "FG002699"))
		self.assertEqual((a["length"], a["pieces"], a["qty"], a["warehouse"], a["section_weight"], a["rate"]),
			(6.75, 110, 10.0, "Finished Goods RD - MUPL", 12.1, 56000.0))
		self.assertEqual((b.get("sales_order"), b["assorted_length"], b["pieces"], b["qty"], b["length"]),
			(None, "F/L", 61, 15.0, 0.0))

	def test_our_own_report_headings_work_too(self):
		rows = su.parse_rows([["Sales Order", "Item Code", "Pcs", "Quantity (MT)", "Warehouse"],
			["SO-1", "FG1", 4, 1.5, "FG"]])
		self.assertEqual((rows[0]["sales_order"], rows[0]["qty"], rows[0]["pieces"]), ("SO-1", 1.5, 4))

	def test_file_without_headings_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			su.parse_rows([["a", "b"], [1, 2]])


class TestWholeBars(FrappeTestCase):
	def test_only_whole_bars_are_reserved(self):
		# 40 bars, 10 t: 0.25 t a bar. 7.6 t fits 30 bars = 7.5 t.
		self.assertEqual(su.whole_bars(10, 40, 7.6), (7.5, 30))

	def test_all_fits_or_nothing_fits(self):
		self.assertEqual(su.whole_bars(10, 40, 12), (10, 40))
		self.assertEqual(su.whole_bars(10, 40, 0), (0, 0))
		self.assertEqual(su.whole_bars(10, 40, 0.2), (0.0, 0))  # less than one bar

	def test_without_pieces_weight_is_split(self):
		self.assertEqual(su.whole_bars(10, 0, 7.6), (7.6, 0))


class TestStagedOverflow(FrappeTestCase):
	def test_rows_past_the_ordered_qty_use_the_order_allowance(self):
		doc = frappe.new_doc("Stock Upload")
		with patch.object(su.frappe.db, "get_value", return_value=(10.0, "SO-1")), \
			patch.object(su.frappe.db, "sql", return_value=[[8.0]]):
			# 8 t already reserved on a 10 t line; this upload stages 3.5 t more: 1.5 t past the line.
			self.assertEqual(doc._staged_overflow("SO-1", {"L1": 3.5}), 1.5)
			self.assertEqual(doc._staged_overflow("SO-2", {"L1": 3.5}), 0)  # another order's line
		self.assertEqual(doc._staged_overflow("SO-1", {}), 0)


class TestCancelFromTheForm(FrappeTestCase):
	def test_own_reservations_do_not_block_cancel(self):
		# Cancel All on the form cancelled the reservation first, which its link to
		# the still-submitted upload refused (demo, 30 Nov 2026).
		doc = frappe.new_doc("Stock Upload")
		doc.before_cancel()
		self.assertIn("Stock Reservation Entry", doc.ignore_linked_doctypes)

	def test_form_leaves_reservations_out_of_cancel_all(self):
		import os

		js = open(os.path.join(os.path.dirname(su.__file__), "stock_upload.js")).read()
		self.assertIn('ignore_doctypes_on_cancel_all = ["Stock Reservation Entry", "Stock Entry"]', js)
