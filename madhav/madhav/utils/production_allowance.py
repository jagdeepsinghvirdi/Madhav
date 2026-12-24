# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""How much more than planned a Finish Work Order may make for a Sales Order (team feedback 22, point 4).

"Finish Work Order restricts extra production to 100% of the item line quantity. Expected Behavior: Align
Finish Work Order with the 20% ceiling condition used in the Batch-Wise Reservation Tool of the total sale
order qty."

For the rows of an order, the extra is what they make beyond what their order line still needs, added up over
the order. It may not pass what is left of the order's 20 % (the pool the Batch-Wise Reservation Tool uses,
get_remaining_tolerance_qty). So a small line may take more than double its qty when the order has room, and
a line may not when the order's 20 % is spent.

What a line still needs is the larger of the planned qty on the rows (a Work Order fetched is always allowed)
and the line's ordered qty not yet delivered, reserved or made (two part Work Orders of a line may be made in one).

The old rule (Qty + the over-production % of Manufacturing Settings, for qty and pieces) stays on rows that are
not the order's: Make it unplanned, a row into For Mill (EXTRA) or a rejected warehouse, a row without a Sales
Order and rows of the Extra Production Customer. The section weight check (±20 %) is on every row.
"""

import frappe
from frappe.utils import cint, flt

from madhav.madhav.utils.close_sales_order import is_for_mill


def row_uses_order_allowance(row):
	from madhav.madhav.utils.extra_production import is_extra_production_order
	from madhav.madhav.utils.qc_line import is_rejected_warehouse

	return bool(
		row.get("sales_order")
		and row.get("work_order")
		and not cint(row.get("make_it_unplanned"))
		and not is_for_mill(row.get("target_warehouse"))
		and not is_rejected_warehouse(row.get("target_warehouse"))
		and not is_extra_production_order(row.get("sales_order"))
	)


def rows_by_order(rows):
	out = {}
	for row in rows or []:
		if flt(row.get("ready_qty")) > 0 and row_uses_order_allowance(row):
			out.setdefault(row.sales_order, []).append(row)
	return out


def line_still_needs(sales_order_item):
	"""Ordered, less the larger of what was delivered and is reserved, and what its Work Orders have made
	(bars waiting for Quality Inspection are made, not reserved yet)."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import get_base_reserved_qty

	line = frappe.db.get_value(
		"Sales Order Item", sales_order_item, ["stock_qty", "delivered_qty", "conversion_factor"], as_dict=True
	)
	if not line:
		return 0
	covered = flt(line.delivered_qty) * (flt(line.conversion_factor) or 1) + get_base_reserved_qty(sales_order_item)
	made = flt(frappe.db.sql(
		"select sum(produced_qty) from `tabWork Order` where sales_order_item = %s and docstatus = 1", sales_order_item
	)[0][0])
	return max(0, flt(line.stock_qty) - max(covered, made))


def order_allowance(sales_order, rows):
	"""{extra, left, pool, ordered} for the rows of one order, in tonnes."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_remaining_tolerance_qty,
		get_so_total_qty,
		get_tolerance_pool,
	)

	lines = {}
	for row in rows:
		sales_order_item = frappe.db.get_value("Work Order", row.work_order, "sales_order_item")
		line = lines.setdefault(sales_order_item or row.work_order, {"made": 0, "planned": {}, "line": sales_order_item})
		line["made"] += flt(row.ready_qty)
		# A Work Order split over two rows carries its qty on both: counted once.
		line["planned"][row.work_order] = max(flt(row.qty), line["planned"].get(row.work_order, 0))
	extra = 0
	for line in lines.values():
		needed = max(sum(line["planned"].values()), line_still_needs(line["line"]) if line["line"] else 0)
		extra += max(0, line["made"] - needed)
	return frappe._dict(
		extra=flt(extra, 3),
		left=flt(get_remaining_tolerance_qty(sales_order), 3),
		pool=flt(get_tolerance_pool(sales_order), 3),
		ordered=flt(get_so_total_qty(sales_order), 3),
	)


@frappe.whitelist()
def row_limit(row):
	"""Finish Work Order form: the most Actual Ready Qty of one row on its own. The rows of an order together are
	checked on Save. None: the row follows the over-production % instead."""
	row = frappe._dict(frappe.parse_json(row))
	if not row.get("work_order"):
		return None
	frappe.has_permission("Work Order", "read", row.work_order, throw=True)
	if not row_uses_order_allowance(row):
		return None
	limit = order_allowance(row.sales_order, [frappe._dict(row, ready_qty=0)])
	sales_order_item = frappe.db.get_value("Work Order", row.work_order, "sales_order_item")
	needed = max(flt(row.qty), line_still_needs(sales_order_item) if sales_order_item else 0)
	return {"max_qty": flt(needed + limit.left, 3), "left": limit.left, "pool": limit.pool}
