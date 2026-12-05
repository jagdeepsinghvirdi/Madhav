"""One-time: run the PO Sheet and the three reports built on it directly again
(team feedback 6, 2 Dec 2026).

They were Prepared Reports: slow runs (72-224 s) made Frappe switch them, and
the three new reports shipped that way on 30 Nov. Queued on the one long-queue
worker they took up to an hour. With the bulk lookups a run takes seconds.
Report sync keeps a site's own prepared_report value, so it is set here; the
report files turn Frappe's automatic switch off.
"""

import frappe

REPORTS = ("PO Sheet", "FG Pending To Roll", "Pending Sales Order Sheet", "SO Consolidated Status")


def execute():
	for name in REPORTS:
		if frappe.db.exists("Report", name):
			frappe.db.set_value(
				"Report", name,
				{"prepared_report": 0, "disable_prepared_report_automation": 1},
				update_modified=False,
			)
