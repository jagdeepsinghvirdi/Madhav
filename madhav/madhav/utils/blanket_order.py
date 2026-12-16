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
	] + open_filter()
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


# ── Hold / Close (team item 8, 16 Dec 2026) ──────────────────────────────────
# "There is no option to close or hold a submitted Blanket Order (only Create and Cancel
# are available)." ERPNext 15's Blanket Order has no status. Madhav keeps one in the
# custom field madhav_status (Open / On Hold / Closed): set from the form's Status menu,
# recorded in the document's version history (who and when). An order On Hold or Closed is
# left out of the Blanket Order drop-downs and of Get Items From, cannot be turned into a
# new order, and a Purchase or Sales Order that names it is refused on Save and Submit until
# it is re-opened. Orders already submitted against it are left as they are.

STATUS_FIELD = "madhav_status"
OPEN = "Open"
STOPPED_STATUSES = ("On Hold", "Closed")
STATUSES = (OPEN,) + STOPPED_STATUSES


def has_status_field():
	return frappe.get_meta("Blanket Order").has_field(STATUS_FIELD)


def blanket_order_status(name):
	"""Open, On Hold or Closed (blank is Open)."""
	if not name or not has_status_field():
		return OPEN
	return frappe.db.get_value("Blanket Order", name, STATUS_FIELD) or OPEN


def open_filter():
	"""get_list filter keeping On Hold / Closed orders out (none before the field exists)."""
	if not has_status_field():
		return []
	return [[STATUS_FIELD, "not in", list(STOPPED_STATUSES)]]  # Frappe reads blank as not in


@frappe.whitelist()
def set_blanket_order_status(name, status):
	"""Hold, close or re-open a submitted Blanket Order. Saved as an update after submit, so
	the version history shows who changed it and when."""
	if status not in STATUSES:
		frappe.throw(_("Status must be one of {0}").format(", ".join(STATUSES)))
	if not has_status_field():
		frappe.throw(_("Blanket Order has no Status field on this site yet (run the update)."))
	doc = frappe.get_doc("Blanket Order", name)
	doc.check_permission("write")
	if doc.docstatus != 1:
		frappe.throw(_("Only a submitted Blanket Order can be put On Hold, Closed or re-opened."))
	if (doc.get(STATUS_FIELD) or OPEN) == status:
		return status
	doc.set(STATUS_FIELD, status)
	doc.save(ignore_version=False)  # always keep the version (who and when)
	return status


def refuse_stopped_blanket_order(name, against=None):
	"""Throw if the Blanket Order is On Hold or Closed."""
	status = blanket_order_status(name)
	if status in STOPPED_STATUSES:
		frappe.throw(
			_("Blanket Order {0} is {1}. Re-open it first (Blanket Order > Status > Re-open){2}.").format(
				frappe.bold(name), _(status), (" " + _("to use it on {0}").format(against)) if against else ""
			),
			title=_("Blanket Order {0}").format(_(status)),
		)


def validate_order_blanket_orders(doc, method=None):
	"""Purchase Order / Sales Order validate: no On Hold or Closed Blanket Order on Save or
	Submit. Update after submit (e.g. a changed delivery date) is left alone."""
	if doc.get("_action") == "update_after_submit" or not has_status_field():
		return
	names = []
	if doc.get("blanket_order"):
		names.append(doc.blanket_order)
	for row in doc.get("items") or []:
		if row.get("blanket_order") and row.blanket_order not in names:
			names.append(row.blanket_order)
	if not names:
		return
	stopped = frappe.get_all(
		"Blanket Order",
		filters={"name": ["in", names], STATUS_FIELD: ["in", list(STOPPED_STATUSES)]},
		fields=["name", STATUS_FIELD + " as status"],
	)
	if stopped:
		frappe.throw(
			_("This {0} uses Blanket Order {1}. Re-open it first (Blanket Order > Status > Re-open), or remove it from the order.").format(
				_(doc.doctype), ", ".join(f"{frappe.bold(s.name)} ({_(s.status)})" for s in stopped)
			),
			title=_("Blanket Order on hold or closed"),
		)
