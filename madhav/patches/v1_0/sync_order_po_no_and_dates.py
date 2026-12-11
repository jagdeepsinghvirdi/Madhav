# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""One-time catch-up for madhav.madhav.utils.order_reference_sync (audit 8 Dec 2026, MAD-172):
plan rows and Work Orders take their order's current PO number, open Work Orders their line's
delivery date. On the 4 Dec copy of live: 594 Work Orders and 637 plan rows with an old PO
number, 76 open Work Orders with another delivery date. Running it again changes nothing.
"""

import frappe

from madhav.madhav.utils.order_reference_sync import sync_order_references


def execute():
	orders = frappe.db.sql_list(
		"""select distinct so.name from `tabSales Order` so
		where so.docstatus = 1 and (
			exists (select 1 from `tabWork Order` wo where wo.sales_order = so.name and wo.docstatus < 2)
			or exists (select 1 from `tabProduction Plan Item` ppi where ppi.sales_order = so.name))"""
	)
	total = {}
	for so in orders:
		for k, v in sync_order_references(so).items():
			total[k] = total.get(k, 0) + v
	print(f"order references synced on {len(orders)} orders: {total}")
