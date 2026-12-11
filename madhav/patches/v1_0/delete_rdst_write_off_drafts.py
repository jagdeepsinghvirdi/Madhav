# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Delete the two old drafts of the 20 Sep stock write-off (team answer, 1 Dec 2026).

RDST26-00224-1 and RDST26-00225-1 are Material Issue drafts made by erp@ on 23 Sep (2,946 and
498 rows). They were never submitted and the team said they can be deleted. Only drafts are
deleted; a submitted or missing entry is left alone. Running it again changes nothing.
"""

import frappe

DRAFTS = ("RDST26-00224-1", "RDST26-00225-1")


def execute():
	for name in DRAFTS:
		if frappe.db.get_value("Stock Entry", name, "docstatus") == 0:
			frappe.delete_doc("Stock Entry", name, ignore_permissions=True, force=True)
			print(f"deleted draft {name}")
