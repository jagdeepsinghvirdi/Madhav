# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""SO Consolidated Status: one row per order / customer PO (team, 30 Nov 2026).

Order, RFD and Dispatch Qty are the sums of the PO Sheet's line figures, and
Order Balance Qty the sum of its lines' SO Balance Qty (sales_status.consolidate_by_order).
With or without Summarize Party-Wise the figures are the same: a party row is the
sum of its order rows (MAD-245, 21 Dec 2026).
"""

from madhav.madhav.report.po_sheet import sales_status


from frappe.utils import cint, flt


def execute(filters=None):
	filters = filters or {}
	lines = sales_status.po_sheet_lines(filters, open_orders_only=filters.get("order_status") == "Incomplete")
	orders = sales_status.filter_orders(sales_status.consolidate_by_order(lines), filters.get("order_status"))
	if cint(filters.get("summarize_party_wise")):
		kept = {o.sales_order for o in orders}
		return get_party_columns(), summarize_by_party([r for r in lines if r.get("sales_order") in kept])
	return get_columns(), orders


def summarize_by_party(lines):
	"""MAD-245 (team feedback 18, 18 Dec 2026): one row per customer, for MD sir's overview, from the
	PO Sheet lines of the orders the filters keep, without order or item lines. Largest balance first.

	Team feedback 20 (20 Dec 2026): Ready Qty is the PO Sheet's RFD Qty (Ready for Dispatch: it counts
	stock reserved from For Mill and leaves out QC rejections), not its Ready Qty (what was made).
	Balance Qty is the PO Sheet's SO Balance Qty of each line (settled by pieces). Each line's RFD
	and balance count from 0 up, so an over-dispatched line does not reduce the party's total
	(sales_status.line_total_figure, as Pending Sales Order Sheet). Order and Dispatch Qty are the
	plain sums, as before.

	21 Dec 2026: the per-order view (tick off) now uses the same RFD and balance rule, so the party row
	is the sum of the party's order rows (sales_status.consolidate_by_order); both views call the
	column RFD QTY."""
	parties = {}
	for o in sales_status.consolidate_by_order(lines):
		key = o.get("customer") or o.get("party_name")
		p = parties.get(key)
		if p is None:
			p = parties[key] = {
				"customer": o.get("customer"), "party_name": o.get("party_name"), "orders": 0,
				"order_qty": 0.0, "ready_qty": 0.0, "dispatch_qty": 0.0, "balance_qty": 0.0,
			}
		p["orders"] += 1
		for f in ("order_qty", "ready_qty", "dispatch_qty", "balance_qty"):
			p[f] += flt(o.get(f))
	return sorted(parties.values(), key=lambda p: (-flt(p["balance_qty"]), p["party_name"] or ""))


def get_party_columns():
	return [
		{"label": "Customer Name", "fieldname": "party_name", "fieldtype": "Data", "width": 260},
		{"label": "Customer", "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 110},
		{"label": "Orders", "fieldname": "orders", "fieldtype": "Int", "width": 80},
		{"label": "Order Qty", "fieldname": "order_qty", "fieldtype": "Float", "precision": 3, "width": 120},
		{"label": "RFD QTY", "fieldname": "ready_qty", "fieldtype": "Float", "precision": 3, "width": 130},
		{"label": "Dispatch Qty", "fieldname": "dispatch_qty", "fieldtype": "Float", "precision": 3, "width": 120},
		{"label": "Order Balance Qty", "fieldname": "balance_qty", "fieldtype": "Float", "precision": 3, "width": 140},
	]


def get_columns():
	return [
		{"label": "Customer Name", "fieldname": "party_name", "fieldtype": "Data", "width": 220},
		{"label": "Customer PO No.", "fieldname": "po_no", "fieldtype": "Data", "width": 140},
		{"label": "Customer PO Date", "fieldname": "po_date", "fieldtype": "Date", "width": 110},
		{"label": "Sales Order", "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 140},
		{"label": "SO Date", "fieldname": "so_date", "fieldtype": "Date", "width": 100},
		{"label": "Order Qty", "fieldname": "order_qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "RFD QTY", "fieldname": "ready_qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "Dispatch Qty", "fieldname": "dispatch_qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "Order Balance Qty", "fieldname": "balance_qty", "fieldtype": "Float", "precision": 3, "width": 130},
	]
