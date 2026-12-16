# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-228: link each place of business's address to its warehouses.

A Material Transfer between Madhav's own places under one GSTIN needs to know
where each warehouse is and its GSTIN (``madhav.madhav.utils.own_transfer``).
No address was linked to any warehouse. The company addresses the Delivery
Notes already use for these warehouses (checked on the 16 Dec copy) are
linked here, to the warehouse group when the whole group is one place:

* Unit 3 - MUPL (group)           -> MADHAV UDYOG PRIVATE LIMITED - Unit 3   (03AACCM7698B2ZH)
* Godown (MUPL-4) - MUPL          -> Madhav Udyog Pvt. Ltd. (Unit-3 Godown)  (03AACCM7698B2ZH)
* Godown (MUPL-5) - MUPL          -> Madhav Udyog Pvt Ltd (Godown-5)         (03AACCM7698B2ZH)
* Unit 1 - MUPL (group)           -> MADHAV UDYOG PRIVATE LIMITED - Unit-1   (03AACCM7698B1ZI)
* Rolling Division - MUPL (group) -> MADHAV UDYOG PRIVATE LIMITED - Rolling Division (03AACCM7698B1ZI)

Unit 2 is left out on purpose: its address carries 03AACCM7698B1ZI (Unit 1's
GSTIN), which would refuse the RFG U3 <-> Raw Material U2 Material Transfers
MAD-219 asks for. It waits for the team's answer on Unit 2's GSTIN.

Only a Dynamic Link row is added to each address (the address itself is not
saved again, so no address validation runs). A missing address or warehouse
is skipped; running it again changes nothing.
"""

import frappe

LINKS = (
	("MADHAV UDYOG PRIVATE LIMITED - Unit 3", "Unit 3 - MUPL"),
	("Madhav Udyog Pvt. Ltd. (Unit-3 Godown)", "Godown (MUPL-4) - MUPL"),
	("Madhav Udyog Pvt Ltd (Godown-5)", "Godown (MUPL-5) - MUPL"),
	("MADHAV UDYOG PRIVATE LIMITED - Unit-1", "Unit 1 - MUPL"),
	("MADHAV UDYOG PRIVATE LIMITED - Rolling Division", "Rolling Division - MUPL"),
)


def execute():
	for address, warehouse in LINKS:
		link(address, warehouse)


def link(address, warehouse):
	if not frappe.db.exists("Address", address) or not frappe.db.exists("Warehouse", warehouse):
		return False
	if frappe.db.exists(
		"Dynamic Link",
		{"parenttype": "Address", "parent": address, "link_doctype": "Warehouse", "link_name": warehouse},
	):
		return False
	idx = frappe.db.sql(
		"select ifnull(max(idx), 0) from `tabDynamic Link` where parenttype = 'Address' and parent = %s",
		address,
	)[0][0]
	row = frappe.get_doc(
		{
			"doctype": "Dynamic Link",
			"parenttype": "Address",
			"parentfield": "links",
			"parent": address,
			"idx": int(idx) + 1,
			"link_doctype": "Warehouse",
			"link_name": warehouse,
			"link_title": warehouse,
		}
	)
	row.db_insert()
	return True
