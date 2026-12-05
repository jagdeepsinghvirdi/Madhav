# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Tick "Is Rejected Warehouse" on the company's Rejected warehouse (team
feedback 7, 3 Dec 2026).

The PO Sheet's rejected column counts stock in warehouses with
is_rejected_warehouse = 1. "Rejected - MUPL" had it unticked on production
(and on demo until it was ticked by hand on 3 Dec), so the column was always 0.
Only leaf warehouses whose name is exactly "Rejected" are ticked; nothing
else changes. Running it again changes nothing.
"""

import frappe


def execute():
	for name in rejected_warehouses():
		frappe.db.set_value("Warehouse", name, "is_rejected_warehouse", 1, update_modified=False)


def rejected_warehouses():
	"""Leaf "Rejected - <abbr>" warehouses that are not ticked yet."""
	if not frappe.db.has_column("Warehouse", "is_rejected_warehouse"):
		return []
	return frappe.get_all(
		"Warehouse",
		filters={"warehouse_name": "Rejected", "is_group": 0, "is_rejected_warehouse": 0},
		pluck="name",
		order_by="name",
	)
