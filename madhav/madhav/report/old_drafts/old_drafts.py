# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

"""Old Drafts (audit 12 Dec 2026, gap 8): drafts older than N days (default 7) of the documents
that hold or move stock or money. Drafts hold no stock, but they lead to two people making the
same load, and to drafts used as look-up screens. Only a list: nothing is deleted or mailed
(that waits for the Madhav team's decision). Each user sees only what they may read."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, getdate, now_datetime

DOCTYPES = (
	"Delivery Note",
	"Sales Invoice",
	"Stock Entry",
	"Batch Wise Reservation Tool",
	"Payment Entry",
	"Finish Work Order",
	"Stock Transfer",
)
DEFAULT_DAYS = 7


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns():
	return [
		{"label": _("Document Type"), "fieldname": "doctype", "fieldtype": "Link", "options": "DocType", "width": 190},
		{"label": _("Document"), "fieldname": "name", "fieldtype": "Dynamic Link", "options": "doctype", "width": 200},
		{"label": _("Owner"), "fieldname": "owner", "fieldtype": "Link", "options": "User", "width": 220},
		{"label": _("Created"), "fieldname": "creation", "fieldtype": "Datetime", "width": 160},
		{"label": _("Last Changed"), "fieldname": "modified", "fieldtype": "Datetime", "width": 160},
		{"label": _("Days Old"), "fieldname": "days_old", "fieldtype": "Int", "width": 90},
	]


def get_data(filters):
	days = cint(filters.get("days")) if filters.get("days") not in (None, "") else DEFAULT_DAYS
	cutoff = add_days(now_datetime(), -max(days, 0))
	doctypes = [filters.document_type] if filters.get("document_type") in DOCTYPES else DOCTYPES
	today = getdate()
	rows = []
	for doctype in doctypes:
		if not frappe.db.exists("DocType", doctype) or not frappe.has_permission(doctype, "read"):
			continue
		conditions = {"docstatus": 0, "creation": ["<", cutoff]}
		if filters.get("owner"):
			conditions["owner"] = filters.owner
		for d in frappe.get_list(doctype, filters=conditions, fields=["name", "owner", "creation", "modified"]):
			d.doctype = doctype
			d.days_old = date_diff(today, getdate(d.creation))
			rows.append(d)
	rows.sort(key=lambda r: (-r.days_old, r.doctype, r.name))
	return rows
