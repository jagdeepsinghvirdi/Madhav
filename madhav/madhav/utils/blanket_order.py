"""Blanket Order picker on Purchase Orders and Sales Orders.

Team item 7 (16 Dec 2026): "In Trading PO against Blanket order window Rate should also be
displayed because as per the trading team they recognize the Blanket order from the Rate of
order." The Blanket Order drop-down (the order's "Against Blanket Order" field and the item
rows' Blanket Order) shows each order's rate, its end date and the party.
"""

import frappe
from frappe import _
from frappe.utils import flt, fmt_money, formatdate

PARTY_FIELD = {"Purchasing": ("supplier", "supplier_name"), "Selling": ("customer", "customer_name")}
MAX_RATES_SHOWN = 3


def rate_text(rows, item=None):
	"""'Rate 52,000.00' for the item (or the order's only item); for an order of several
	items without one asked for, 'ITEM 52,000.00; ITEM2 51,000.00' (first three)."""
	if item:
		rows = [r for r in rows if r.item_code == item] or rows
	if len(rows) == 1:
		return _("Rate {0}").format(fmt_money(flt(rows[0].rate), precision=2))
	shown = "; ".join(f"{r.item_code} {fmt_money(flt(r.rate), precision=2)}" for r in rows[:MAX_RATES_SHOWN])
	if len(rows) > MAX_RATES_SHOWN:
		shown += " …"
	return shown


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def blanket_order_query(doctype, txt, searchfield, start, page_len, filters):
	"""Submitted Blanket Orders of the party, with rate, end date and party name.

	filters: blanket_order_type (Purchasing / Selling), party, and optionally company and
	item (the item rows pass both, as ERPNext's own query did; the Purchase Order's header
	field passes neither, as before)."""
	filters = frappe._dict(filters or {})
	bo_type = filters.get("blanket_order_type") or "Purchasing"
	party_field, party_name_field = PARTY_FIELD.get(bo_type, PARTY_FIELD["Purchasing"])

	bo_filters = [
		["docstatus", "=", 1],
		["blanket_order_type", "=", bo_type],
		["name", "like", f"%{txt}%"],
	]
	if filters.get("party"):
		bo_filters.append([party_field, "=", filters.party])
	if filters.get("company"):
		bo_filters.append(["company", "=", filters.company])
	if filters.get("item"):
		parents = frappe.get_all(
			"Blanket Order Item",
			filters={"item_code": filters.item, "parenttype": "Blanket Order"},
			pluck="parent",
			distinct=True,
		)
		bo_filters.append(["name", "in", parents or [""]])

	orders = frappe.get_list(
		"Blanket Order",
		filters=bo_filters,
		fields=["name", "to_date", party_name_field + " as party_name", party_field + " as party"],
		order_by="creation desc",
		limit_start=start,
		limit_page_length=page_len,
	)
	if not orders:
		return []

	items = {}
	for row in frappe.get_all(
		"Blanket Order Item",
		filters={"parent": ["in", [o.name for o in orders]], "parenttype": "Blanket Order"},
		fields=["parent", "item_code", "rate", "idx"],
		order_by="idx asc",
	):
		items.setdefault(row.parent, []).append(row)

	return [
		(
			o.name,
			rate_text(items.get(o.name, []), filters.get("item")) if items.get(o.name) else "",
			_("till {0}").format(formatdate(o.to_date)) if o.to_date else "",
			o.party_name or o.party,
		)
		for o in orders
	]
