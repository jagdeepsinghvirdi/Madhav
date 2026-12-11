# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-170: switch off the report "General Ledger Madhav" (team answer 10 Dec 2026: remove it; the other
seven copies were switched off on live on 12 Dec). It is a standard report of this app, so it cannot be
changed from the desk; its JSON is also set to disabled so a later sync keeps it off. Not deleted:
switching it back on is one field.
"""

import frappe


def execute():
	if frappe.db.exists("Report", "General Ledger Madhav"):
		frappe.db.set_value("Report", "General Ledger Madhav", "disabled", 1, update_modified=False)
