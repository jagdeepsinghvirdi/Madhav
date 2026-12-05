# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""One-time: fill Planned Qty (Production Plan) on existing Work Orders
(team feedback 5, C1, 30 Nov 2026).

Each Work Order made from a Production Plan points at one plan row, and no
plan row has two Work Orders, so the row's Planned Qty is the Work Order's
plan figure. Only blank Work Orders are filled; no other field changes.
"""

import frappe


def execute():
	if not frappe.db.has_column("Work Order", "planned_qty_from_pp"):
		# On a first deploy the fixtures (custom fields) are synced after the
		# patches; create the field now.
		from frappe.utils.fixtures import sync_fixtures

		sync_fixtures("madhav")
		frappe.clear_cache(doctype="Work Order")
	if not frappe.db.has_column("Work Order", "planned_qty_from_pp"):
		return

	frappe.db.sql(
		"""
		update `tabWork Order` wo
		join `tabProduction Plan Item` ppi on ppi.name = wo.production_plan_item
		set wo.planned_qty_from_pp = ppi.planned_qty
		where ifnull(wo.planned_qty_from_pp, 0) = 0
		"""
	)
