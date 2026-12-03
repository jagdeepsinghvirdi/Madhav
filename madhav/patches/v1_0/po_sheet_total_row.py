# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""PO Sheet: Total row (team feedback 7, 3 Dec 2026).

The report has had no Total row since July. Frappe keeps a standard report's
add_total_row when the app is updated, so it is set here directly. The FG
Pending To Roll view has its own totals and skips the report's Total row.
"""

import frappe


def execute():
	if frappe.db.exists("Report", "PO Sheet"):
		frappe.db.set_value("Report", "PO Sheet", "add_total_row", 1, update_modified=False)
