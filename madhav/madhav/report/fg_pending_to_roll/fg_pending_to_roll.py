# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""FG Pending To Roll: weight still to be rolled, by size and grade (team, 30 Nov 2026).

Opened from the PO Sheet. Pending To Ready Weight is the PO Sheet column of
the same name; each size + grade row has its order lines under it.
"""

from frappe.utils import flt

from madhav.madhav.report.po_sheet import sales_status


def execute(filters=None):
	filters = dict(filters or {})
	filters["type"] = "Manufacturing"
	rows = sales_status.pending_to_roll(sales_status.po_sheet_lines(filters, open_orders_only=True))
	groups = [r for r in rows if r.is_group]
	if groups:
		rows.append({
			"section": "Total", "indent": 0, "is_group": 1,
			"pending_pcs": sum(flt(r.pending_pcs) for r in groups),
			"pending_weight": sum(flt(r.pending_weight) for r in groups),
		})
	return get_columns(), rows


def get_columns():
	return [
		{"label": "Size", "fieldname": "section", "fieldtype": "Data", "width": 200},
		{"label": "Grade", "fieldname": "grade", "fieldtype": "Data", "width": 140},
		{"label": "Sales Order", "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 140},
		{"label": "Party Name", "fieldname": "party_name", "fieldtype": "Data", "width": 200},
		{"label": "Customer PO No.", "fieldname": "po_no", "fieldtype": "Data", "width": 120},
		{"label": "SO Length", "fieldname": "length", "fieldtype": "Float", "precision": 2, "width": 90},
		{"label": "Delivery Date", "fieldname": "delivery_date", "fieldtype": "Date", "width": 100},
		{"label": "Pending To Ready Pcs", "fieldname": "pending_pcs", "fieldtype": "Float", "precision": 0, "width": 120},
		{"label": "Pending To Ready Weight", "fieldname": "pending_weight", "fieldtype": "Float", "precision": 3, "width": 140},
	]
