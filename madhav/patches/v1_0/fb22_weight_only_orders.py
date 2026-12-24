"""Round and flat items on a Sales Order: Qty only, no length (MAD-252, team, 22 Dec 2026).

"While creating a Sales Order for FS000628 and FS001979, the system asked for a length size.
For Flat items (codes starting with F) and Round items (codes starting with R), only Qty should
be required without length." Both items were already ticked "Sold by Weight Only": the Sales
Order row itself made Assorted Length mandatory whenever Length Size is 0.

* Sales Order Item gets the item's tick (hidden, taken from the item), and Assorted Length is
  no longer mandatory on such a row. Other rows keep the rule.
* The tick is put on the existing rows of those items.
* The round and flat items made after the team's lists (FS001989 to FS001993, 22 Dec) are ticked
  too. New ones are ticked when they are made (doc_events/item.py: tick_round_and_flat).
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from madhav.madhav.utils.weight_only import ITEM_FIELD, is_round_or_flat_trading_item

LENGTH_FIELD = "Sales Order Item-assorted_length"
OLD_RULE = "eval:doc.length_size==0"
NEW_RULE = f"eval:doc.length_size==0 && !doc.{ITEM_FIELD}"


def execute():
	create_custom_fields(custom_fields(), update=True)
	relax_length_rule()
	tick_missing_items()
	mark_order_rows()


def custom_fields():
	return {
		"Sales Order Item": [
			{
				"fieldname": ITEM_FIELD,
				"label": "Sold by Weight Only",
				"fieldtype": "Check",
				"insert_after": "assorted_length",
				"fetch_from": f"item_code.{ITEM_FIELD}",
				"hidden": 1,
				"read_only": 1,
				"print_hide": 1,
				"report_hide": 1,
				"description": "From the item: round and flat items take Qty only, no length (MAD-252).",
				"module": "Madhav",
			}
		]
	}


def relax_length_rule():
	"""The field was made on the site, not by the app: only its rule is changed, and only from the known one."""
	rule = frappe.db.get_value("Custom Field", LENGTH_FIELD, "mandatory_depends_on")
	if (rule or "").replace(" ", "") != OLD_RULE:
		if rule != NEW_RULE:
			print(f"fb22_weight_only_orders: {LENGTH_FIELD} has the rule {rule!r}, left as it is")
		return False
	frappe.db.set_value("Custom Field", LENGTH_FIELD, "mandatory_depends_on", NEW_RULE, update_modified=False)
	frappe.clear_cache(doctype="Sales Order")
	return True


def tick_missing_items():
	ticked = []
	for item in frappe.get_all("Item", filters={ITEM_FIELD: 0, "item_group": "TRADING"},
		fields=["name", "item_name", "item_group"]):
		if is_round_or_flat_trading_item(item):
			frappe.db.set_value("Item", item.name, ITEM_FIELD, 1, update_modified=False)
			ticked.append(item.name)
	frappe.clear_cache(doctype="Item")
	return ticked


def mark_order_rows():
	frappe.db.sql(
		f"""update `tabSales Order Item` soi join `tabItem` i on i.name = soi.item_code
		set soi.`{ITEM_FIELD}` = 1 where i.`{ITEM_FIELD}` = 1 and ifnull(soi.`{ITEM_FIELD}`, 0) = 0"""
	)
