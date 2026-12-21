"""Round and Flat trading items sold by weight only (team, 21 Dec 2026).

"Round and Flat items are billed strictly in tonnage, with only the bundle count and tonnage
mentioned on the invoice. Accordingly, the length requirement should be skipped for these
items." See madhav/madhav/utils/weight_only.py.

Fixtures are synced after the patches, so the fields are made here first (same definitions as
in fixtures/custom_field.json):
* Item: "Sold by Weight Only" (Check);
* Delivery Note Item and Sales Invoice Item: "Bundles" (Int).

Then the items of the team's two lists (fb21_weight_only_items.json, committed with the app:
66 flat, 49 round) are ticked. Codes not on the site are skipped. No other item is changed,
and an item ticked by hand stays ticked.
"""

import json
import os

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from madhav.madhav.utils.weight_only import BUNDLES_FIELD, ITEM_FIELD

LIST_FILE = os.path.join(os.path.dirname(__file__), "fb21_weight_only_items.json")


def execute():
	create_custom_fields(custom_fields(), update=True)
	flag_items(item_codes())


def custom_fields():
	bundles = {
		"fieldname": BUNDLES_FIELD,
		"label": "Bundles",
		"fieldtype": "Int",
		"non_negative": 1,
		"description": "Number of bundles: Round and Flat trading items, sold by weight only.",
		"module": "Madhav",
	}
	return {
		"Item": [
			{
				"fieldname": ITEM_FIELD,
				"label": "Sold by Weight Only",
				"fieldtype": "Check",
				"insert_after": "required_stock_in_pieces",
				"description": (
					"Round and Flat trading items: bought and sold in tonnes with a bundle count. "
					"No length or pieces are asked for, and no length rule applies when reserving."
				),
				"module": "Madhav",
			}
		],
		"Delivery Note Item": [dict(bundles, insert_after="sw_qty")],
		"Sales Invoice Item": [dict(bundles, insert_after="qty")],
	}


def item_codes(path=LIST_FILE):
	"""Item codes of the team's flat and round lists, in file order, without repeats."""
	with open(path, encoding="utf-8") as f:
		data = json.load(f)
	codes = [row[0].strip() for key in ("flat", "round") for row in data.get(key) or []]
	return list(dict.fromkeys(c for c in codes if c))


def flag_items(codes):
	"""Tick "Sold by Weight Only" on the listed items that exist. Returns the codes ticked."""
	ticked = []
	for code in codes:
		if not frappe.db.exists("Item", code):
			continue
		frappe.db.set_value("Item", code, ITEM_FIELD, 1, update_modified=False)
		ticked.append(code)
	missing = sorted(set(codes) - set(ticked))
	if missing:
		print(f"fb21_weight_only_items: not on this site, skipped: {', '.join(missing)}")
	return ticked
