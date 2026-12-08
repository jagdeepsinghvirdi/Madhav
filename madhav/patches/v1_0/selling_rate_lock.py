# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Lock order rates on Delivery Notes and invoices (team feedback 9, point 7; decided 5 Dec 2026,
Q9-5: Stop, only Finance Head may change a rate).

ERPNext's own Selling Settings rule: a note made from an order, or an invoice made from an order
or a note, must keep the rate of the row it came from. Users with Finance Head may change it.
Invoices typed without an order stay as they are (Q9-5c). Runs once; it only switches the rule
on if it is off.
"""

import frappe

ROLE = "Finance Head"


def execute():
	if not frappe.db.exists("Role", ROLE):
		print(f"role {ROLE} not found: rate lock not switched on")
		return
	if frappe.db.get_single_value("Selling Settings", "maintain_same_sales_rate"):
		return
	frappe.db.set_single_value(
		"Selling Settings",
		{
			"maintain_same_sales_rate": 1,
			"maintain_same_rate_action": "Stop",
			"role_to_override_stop_action": ROLE,
		},
	)
	frappe.clear_cache(doctype="Selling Settings")
	print(f"Selling Settings: same rate as the order / note, Stop, override role {ROLE}")
