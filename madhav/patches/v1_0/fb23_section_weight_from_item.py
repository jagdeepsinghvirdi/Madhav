"""Team feedback 23 (24 Dec 2026, point 5): Section Weight on a Purchase Receipt comes from the item.

The site's Client Script "Section Weight calculation" worked it out from qty, pieces and length each time
one of them changed. It is switched off (not deleted); purchase_receipt.js and
doc_events/purchase_receipt.set_section_weight take its place."""

import frappe

SCRIPT = "Section Weight calculation"


def execute():
	if frappe.db.get_value("Client Script", SCRIPT, "dt") == "Purchase Receipt":
		frappe.db.set_value("Client Script", SCRIPT, "enabled", 0)
		frappe.clear_cache(doctype="Purchase Receipt")
