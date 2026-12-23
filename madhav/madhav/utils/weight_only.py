# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Round and Flat trading items: sold by weight only (team, 21 Dec 2026).

"Round and Flat items are billed strictly in tonnage, with only the bundle
count and tonnage mentioned on the invoice. Accordingly, the length
requirement should be skipped for these items." The items carry the Item
check "Sold by Weight Only" (set by patch fb21_weight_only_items for the
team's two lists, 66 flat and 49 round items).

For such an item:
* a Deliver-as-Qty Delivery Note row is not stopped for a missing length /
  section weight (delivery_note._block_blank_pieces_without_dimensions);
* no length rule when reserving for an order line: the Reserve button, the
  order's own reservation checks and Party Transfer take any length, as on a
  line with Variation Allowed (assorted_length.line_takes_any_length,
  stock_reservation_entry._get_batch_constraints,
  batch_wise_reservation_tool.get_auto_reserve_length_window);
* the Sales Order row asks no length (its own hidden tick, taken from the item; patch
  fb22_weight_only_orders, team feedback 22);
* the bundle count goes in "Bundles" on the Delivery Note / Sales Invoice
  row, not in Length/Pieces.

Every other item keeps its length and piece rules.
"""

import re

import frappe
from frappe.utils import cint

ITEM_FIELD = "sold_by_weight_only"
BUNDLES_FIELD = "bundles"


def is_weight_only(item_code):
	"""True when the Item is ticked "Sold by Weight Only"."""
	if not item_code or not frappe.db.has_column("Item", ITEM_FIELD):
		return False
	return bool(cint(frappe.get_cached_value("Item", item_code, ITEM_FIELD)))


def line_is_weight_only(sales_order_item):
	"""True when the Sales Order line's item is sold by weight only."""
	if not sales_order_item:
		return False
	item_code = frappe.db.get_value("Sales Order Item", sales_order_item, "item_code")
	return is_weight_only(item_code)


# "F 75X8", "R 40MM": the names of the flat and round items in the item group TRADING.
ROUND_OR_FLAT_NAME = re.compile(r"^[FR]\s*\d", re.IGNORECASE)


# The item templates every flat (FS000624) and round (FS000812) size is made from.
ROUND_AND_FLAT_TEMPLATES = ("FS000624", "FS000812")


def is_round_or_flat_trading_item(item):
	"""A variant of the flat or the round template (team feedback 23, 24 Dec 2026: "every variant of
	Flat and Round will be routed through these only"), or an item of the group TRADING named as they
	name them (feedback 22: "Flat items (codes starting with F) and Round items (codes starting with R)")."""
	if item.get("variant_of") in ROUND_AND_FLAT_TEMPLATES or item.get("name") in ROUND_AND_FLAT_TEMPLATES:
		return True
	return item.get("item_group") == "TRADING" and bool(ROUND_OR_FLAT_NAME.match((item.get("item_name") or "").strip()))
