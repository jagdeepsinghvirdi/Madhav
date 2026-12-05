# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Pending Sales Order Sheet: weight still to dispatch per customer PO (team, 30 Nov 2026).

Opened from the PO Sheet. SO Balance Weight is the sum of the PO Sheet's
Balance Weight over the order's open lines (an over-delivered line does not
reduce the others).
"""

from madhav.madhav.report.po_sheet import sales_status


def execute(filters=None):
	return get_columns(), sales_status.pending_orders(sales_status.po_sheet_lines(filters, open_orders_only=True))


def get_columns():
	return [
		{"label": "Customer PO Date", "fieldname": "po_date", "fieldtype": "Date", "width": 110},
		{"label": "Party Name", "fieldname": "party_name", "fieldtype": "Data", "width": 240},
		{"label": "Customer PO No.", "fieldname": "po_no", "fieldtype": "Data", "width": 140},
		{"label": "Sales Order", "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 140},
		{"label": "SO Balance Weight", "fieldname": "balance_weight", "fieldtype": "Float", "precision": 3, "width": 140},
	]
