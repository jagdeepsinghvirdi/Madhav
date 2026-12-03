# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 7 (3 Dec 2026): FG Pending To Roll as Section | Sizes |
a column per grade | Total, in the report and in the PO Sheet's FG view."""

import datetime
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.fg_pending_to_roll import fg_pending_to_roll as fg
from madhav.madhav.report.po_sheet import po_sheet, sales_status


def line(**k):
	base = dict(customer="C1", party_name="Party 1", sales_order="SO-1", so_status="To Deliver and Bill",
		so_date=datetime.date(2026, 10, 1), po_no="PO-1", section="A 200X200X20", grade="HT E410 BR",
		total_weight=10.0, ready_weight=6.0, dispatch_weight=4.0, balance_weight=6.0, balance_pcs=20,
		pending_ready_pc=10, pending_ready_weight=4.0)
	base.update(k)
	return frappe._dict(base)


LINES = [
	line(sales_order="SO-1", section="A 200X200X20", grade="HT E410 BR", pending_ready_weight=8.5),
	line(sales_order="SO-2", section="A 200X200X16", grade="HT E410 BR", pending_ready_weight=1.25),
	line(sales_order="SO-3", section="A 200X200X20", grade="HIGH CARBON", pending_ready_weight=2.0),
	line(sales_order="SO-4", section="A 90X90X10", grade="MS SAIL", pending_ready_weight=3.0),
	line(sales_order="SO-5", section="MC 150X75", grade="MS SAIL", pending_ready_weight=5.0),
	line(sales_order="SO-6", section="ISMC 150X76", grade="HIGH CARBON", pending_ready_weight=0.5),
	line(sales_order="SO-7", section="MB 250", grade="MS SAIL", pending_ready_weight=7.0),
	line(sales_order="SO-8", section="WB 200", grade="MS SAIL", pending_ready_weight=1.0),
	line(sales_order="SO-9", section="A 100X100X10", grade="MS SAIL", pending_ready_weight=0, pending_ready_pc=0),
	line(sales_order="SO-10", section="A 100X100X10", grade="MS SAIL", pending_ready_weight=2.0, so_status="Closed"),
]


class TestSectionAndSize(FrappeTestCase):
	def test_prefix_gives_the_section_and_thickness_is_dropped(self):
		cases = {
			"A 200X200X20": ("ANGLE", "200x200"),
			"A 90X90X10": ("ANGLE", "90x90"),
			"MC 150X75": ("CHANNEL", "150x75"),
			"MC-150X75": ("CHANNEL", "150x75"),
			"ISMC 150X76": ("CHANNEL", "150x76"),
			"C CHANNEL 161X55": ("CHANNEL", "161x55"),
			"MB 250": ("BEAM", "250"),
			"BEAM-200": ("BEAM", "200"),
			"BEAM W6X8.5": ("BEAM", "W6x8.5"),
			"HB 152x152": ("HB", "152x152"),
			"UA 45X30X3": ("UA", "45x30"),
			"CROSS RAIL 150X53": ("CROSS RAIL", "150x53"),
			"SLAB 177.5X64.5": ("SLAB", "177.5x64.5"),
			"WB 200": ("WB", "200"),
			"MC": ("CHANNEL", ""),
			"": ("", ""),
		}
		for text, expected in cases.items():
			self.assertEqual(fg.section_and_size(text), expected, text)


class TestPivot(FrappeTestCase):
	def test_layout_section_sizes_a_column_per_grade_and_total(self):
		columns, rows = fg.pivot(fg.pending_lines(LINES))
		self.assertEqual([c["label"] for c in columns],
			["Section", "Sizes", "HIGH CARBON", "HT E410 BR", "MS SAIL", "Total"])
		self.assertTrue(all(c["fieldtype"] == "Float" and c["precision"] == 3 for c in columns[2:]))
		f = {c["label"]: c["fieldname"] for c in columns}

		table = [(r.section, r.size, r[f["HIGH CARBON"]], r[f["HT E410 BR"]], r[f["MS SAIL"]], r.total) for r in rows]
		self.assertEqual(table, [
			("ANGLE", "90x90", 0, 0, 3.0, 3.0),  # sizes in number order: 90 before 200
			("ANGLE", "200x200", 2.0, 9.75, 0, 11.75),  # 200X200X20 and 200X200X16 together
			("CHANNEL", "150x75", 0, 0, 5.0, 5.0),
			("CHANNEL", "150x76", 0.5, 0, 0, 0.5),
			("BEAM", "250", 0, 0, 7.0, 7.0),
			("WB", "200", 0, 0, 1.0, 1.0),
			("Total", "", 2.5, 9.75, 16.0, 28.25),
		])
		self.assertTrue(rows[-1].is_group)  # bold in both reports
		self.assertFalse(any("sales_order" in r for r in rows))  # no order lines

	def test_lines_with_nothing_to_roll_or_complete_are_left_out(self):
		kept = fg.pending_lines(LINES)
		self.assertNotIn("SO-9", [r.sales_order for r in kept])  # nothing pending
		self.assertNotIn("SO-10", [r.sales_order for r in kept])  # order closed
		self.assertEqual(len(kept), 8)

	def test_same_tons_as_the_lines(self):
		kept = fg.pending_lines(LINES)
		rows = fg.pivot(kept)[1]
		self.assertAlmostEqual(rows[-1].total, sum(r.pending_ready_weight for r in kept))
		self.assertAlmostEqual(sum(r.total for r in rows[:-1]), rows[-1].total)

	def test_no_grade_and_grades_that_scrub_alike(self):
		columns, rows = fg.pivot([line(grade=""), line(grade="MS-SAIL"), line(grade="MS SAIL")])
		self.assertEqual([c["label"] for c in columns[2:]], ["MS SAIL", "MS-SAIL", "No Grade", "Total"])
		self.assertEqual(len({c["fieldname"] for c in columns}), len(columns))

	def test_nothing_pending(self):
		columns, rows = fg.pivot([])
		self.assertEqual([c["label"] for c in columns], ["Section", "Sizes", "Total"])
		self.assertEqual(rows, [])


class TestExecute(FrappeTestCase):
	def test_report_and_po_sheet_view_give_the_same_layout(self):
		with patch.object(sales_status, "po_sheet_lines", return_value=LINES) as lines:
			report = fg.execute({"party_name": ["C1"]})
			view = po_sheet.execute({"view": "FG Pending To Roll", "party_name": ["C1"]})
		self.assertEqual(lines.call_args[0][0]["type"], "Manufacturing")
		self.assertTrue(lines.call_args[1]["open_orders_only"])
		self.assertEqual([c["label"] for c in report[0]][:2], ["Section", "Sizes"])
		self.assertEqual(tuple(view[:2]), tuple(report[:2]))
		self.assertTrue(view[5])  # the view's own Total row: no report total

	def test_report_script_is_not_a_tree(self):
		path = os.path.join(frappe.get_app_path("madhav", "madhav", "report", "fg_pending_to_roll"),
			"fg_pending_to_roll.js")
		self.assertNotIn("tree: true", open(path).read())

	def test_local_data_totals_match_the_lines(self):
		cols, rows = fg.execute({})
		if not rows:
			return
		lines = fg.pending_lines(sales_status.po_sheet_lines({"type": "Manufacturing"}, open_orders_only=True))
		self.assertAlmostEqual(rows[-1].total, sum(r["pending_ready_weight"] for r in lines), places=3)
		grade_fields = [c["fieldname"] for c in cols[2:-1]]
		for r in rows:
			self.assertAlmostEqual(sum(r[f] for f in grade_fields), r.total, places=6)
