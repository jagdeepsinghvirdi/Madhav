# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""One-time: put Work Orders raised by Finish Work Order back to their plan
figure (team answer 2.3, 1 Dec 2026).

From 7 Nov, Finish Work Order raised Qty To Manufacture to what the mill made
even when ERPNext's over-production allowance (100 %) already accepted it, so
Qty To Manufacture and Manufactured showed the same figure. The team wants
Qty To Manufacture at the plan, as on every Work Order before.

Only a submitted Work Order made from a Production Plan whose qty is above
its Planned Qty (Production Plan), and whose production fits inside the
allowance at the plan figure, is changed. Its Sales Order line's Work Order
Qty is recounted. Stock Entries, status and produced qty are not touched.
"""

import frappe
from frappe.utils import flt


def raised_work_orders():
	pct = flt(frappe.db.get_single_value("Manufacturing Settings", "overproduction_percentage_for_work_order"))
	return frappe.db.sql(
		"""
		select name, qty, planned_qty_from_pp, produced_qty, sales_order_item
		from `tabWork Order`
		where docstatus = 1 and ifnull(planned_qty_from_pp, 0) > 0
			and qty > planned_qty_from_pp + 0.0005
			and produced_qty <= planned_qty_from_pp * %(multiplier)s + 0.0005
		""",
		{"multiplier": 1 + pct / 100.0},
		as_dict=True,
	)


def execute():
	if not frappe.db.has_column("Work Order", "planned_qty_from_pp"):
		return
	from madhav.madhav.override.work_order import recount_line_work_order_qty

	lines = set()
	for wo in raised_work_orders():
		values = {"qty": flt(wo.planned_qty_from_pp, 3)}
		if frappe.db.has_column("Work Order", "pending_qty"):
			values["pending_qty"] = flt(max(flt(wo.planned_qty_from_pp) - flt(wo.produced_qty), 0), 3)
		frappe.db.set_value("Work Order", wo.name, values, update_modified=False)
		if wo.sales_order_item:
			lines.add(wo.sales_order_item)
	for line in lines:
		recount_line_work_order_qty(line)
