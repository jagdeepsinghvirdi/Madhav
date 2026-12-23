"""Team feedback 23 (24 Dec 2026, MAD-252): every variant of the templates FS000624 (flat) and FS000812
(round) is Sold by Weight Only, the templates too. Items unticked by hand since are few and recent: the
team asked for every variant."""

import frappe

from madhav.madhav.utils.weight_only import ITEM_FIELD, ROUND_AND_FLAT_TEMPLATES


def execute():
	if not frappe.db.has_column("Item", ITEM_FIELD):
		return
	for name in frappe.get_all(
		"Item", or_filters={"variant_of": ["in", ROUND_AND_FLAT_TEMPLATES], "name": ["in", ROUND_AND_FLAT_TEMPLATES]},
		filters={ITEM_FIELD: 0}, pluck="name",
	):
		frappe.db.set_value("Item", name, ITEM_FIELD, 1, update_modified=False)
	frappe.clear_cache(doctype="Item")
