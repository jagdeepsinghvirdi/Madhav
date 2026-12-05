# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""FG Pending To Roll: weight still to be rolled, by section, size and grade.

Team feedback 7 (3 Dec 2026), "FG Pending to Roll View (Inside the PO Sheet)":
only Section | Sizes | one column per grade | Total. Section comes from the
item name's prefix (A = ANGLE, MC = CHANNEL, MB = BEAM ...), Sizes is the first
two dimensions (200X200X20 -> 200x200), each cell is the Pending To Ready Qty
in tons of the incomplete order lines (the PO Sheet column of the same name),
with a Total column and a Total row. The PO Sheet's View = FG Pending To Roll
shows the same layout.
"""

import re
from collections import defaultdict

import frappe
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet, sales_status

# Item name prefix -> Section. Any other prefix is shown as written.
SECTION_NAMES = {
	"A": "ANGLE",
	"MC": "CHANNEL",
	"ISMC": "CHANNEL",
	"C CHANNEL": "CHANNEL",
	"CHANNEL": "CHANNEL",
	"MB": "BEAM",
	"ISMB": "BEAM",
	"BEAM": "BEAM",
}
# The team's order first; other sections alphabetically after them.
SECTION_ORDER = ["ANGLE", "CHANNEL", "BEAM"]
NO_GRADE = "No Grade"


def execute(filters=None):
	filters = dict(filters or {})
	filters["type"] = "Manufacturing"
	lines = sales_status.po_sheet_lines(filters, open_orders_only=True)
	return pivot(pending_lines(lines))


def pending_lines(lines):
	"""Order lines with weight still to be rolled: incomplete, Pending To Ready Qty > 0."""
	return [
		r for r in lines
		if flt(r.get("pending_ready_weight")) > 0.0005 and not po_sheet.line_is_complete(r)
	]


def section_and_size(section_text):
	""""A 200X200X20" -> ("ANGLE", "200x200").

	section_text is the item name without the grade (the PO Sheet row's
	section). The words before the first word with a digit are the prefix; that
	word is the size, of which the first two dimensions are kept.
	"""
	text = re.sub(r"-(?=\w*\d)", " ", (section_text or "").strip())
	words = text.split()
	at = next((i for i, w in enumerate(words) if re.search(r"\d", w)), len(words))
	prefix = " ".join(words[:at]).upper()
	size = ""
	if at < len(words):
		dims = [d for d in re.split(r"[xX×*]", words[at].rstrip(".")) if d]
		size = "x".join(dims[:2])
	return SECTION_NAMES.get(prefix, prefix), size


def _section_key(section):
	if section in SECTION_ORDER:
		return (0, SECTION_ORDER.index(section), "")
	return (1, 0, section)


def _size_key(size):
	numbers = []
	for d in size.split("x"):
		m = re.search(r"\d+(?:\.\d+)?", d)
		numbers.append(float(m.group()) if m else float("inf"))
	return (not size, numbers, size)


def pivot(lines):
	"""One row per section + size, a column per grade, a Total column and row."""
	cells = defaultdict(lambda: defaultdict(float))
	grades = set()
	for r in lines:
		grade = r.get("grade") or NO_GRADE
		grades.add(grade)
		cells[section_and_size(r.get("section"))][grade] += flt(r.get("pending_ready_weight"))

	grades = sorted(grades, key=lambda g: (g == NO_GRADE, g.upper()))
	fields = _grade_fields(grades)
	columns = [
		{"label": "Section", "fieldname": "section", "fieldtype": "Data", "width": 110},
		{"label": "Sizes", "fieldname": "size", "fieldtype": "Data", "width": 100},
	]
	columns += [
		{"label": g, "fieldname": fields[g], "fieldtype": "Float", "precision": 3, "width": 120}
		for g in grades
	]
	columns.append({"label": "Total", "fieldname": "total", "fieldtype": "Float", "precision": 3, "width": 120})

	rows = []
	for key in sorted(cells, key=lambda k: (_section_key(k[0]), _size_key(k[1]))):
		row = frappe._dict(section=key[0], size=key[1])
		for g in grades:
			row[fields[g]] = cells[key].get(g, 0.0)
		row.total = sum(cells[key].values())
		rows.append(row)
	if rows:
		total = frappe._dict(section="Total", size="", is_group=1)  # is_group: bold in both reports
		for f in [fields[g] for g in grades] + ["total"]:
			total[f] = sum(r[f] for r in rows)
		rows.append(total)
	return columns, rows


def _grade_fields(grades):
	"""A fieldname per grade column, unique even when two grades differ only in punctuation."""
	fields, used = {}, set()
	for g in grades:
		base = "grade_" + (re.sub(r"\W+", "_", g.lower()).strip("_") or "blank")
		name, n = base, 1
		while name in used:
			n += 1
			name = f"{base}_{n}"
		used.add(name)
		fields[g] = name
	return fields
