# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""SO Consolidated Status: one row per order / customer PO (team, 30 Nov 2026).

Order, Ready and Dispatch Qty are the sums of the PO Sheet's line figures;
Order Balance = Order Qty - Dispatch Qty, as in the team's format.
"""

from madhav.madhav.report.po_sheet import sales_status


def execute(filters=None):
	filters = filters or {}
	lines = sales_status.po_sheet_lines(filters, open_orders_only=filters.get("order_status") == "Incomplete")
	orders = sales_status.filter_orders(sales_status.consolidate_by_order(lines), filters.get("order_status"))
	return get_columns(), orders


def get_columns():
	return [
		{"label": "Customer Name", "fieldname": "party_name", "fieldtype": "Data", "width": 220},
		{"label": "Customer PO No.", "fieldname": "po_no", "fieldtype": "Data", "width": 140},
		{"label": "Customer PO Date", "fieldname": "po_date", "fieldtype": "Date", "width": 110},
		{"label": "Sales Order", "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 140},
		{"label": "SO Date", "fieldname": "so_date", "fieldtype": "Date", "width": 100},
		{"label": "Order Qty", "fieldname": "order_qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "Ready Qty", "fieldname": "ready_qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "Dispatch Qty", "fieldname": "dispatch_qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "Order Balance Qty", "fieldname": "balance_qty", "fieldtype": "Float", "precision": 3, "width": 130},
	]
