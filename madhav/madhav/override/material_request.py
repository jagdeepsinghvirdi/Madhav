"""Purchase Order from a Material Request takes only what is not on another order yet (MAD-243).

Team, 17 Dec 2026: "When a Material [Request] is partially linked to a Purchase Order, creating a
subsequent Purchase Order from that Material [Request] should fetch only the remaining pending
quantity rather than the full original quantity."

ERPNext maps Material Request qty less its Ordered Qty, and Ordered Qty counts submitted Purchase
Orders only: with a draft order already holding part of a row (demo RDMR26-01056: SS002531 and
SS001571 on draft MUPORD26-02125), the next order took the whole row again and Save then refused
it ("over limit"). Now the qty on every Purchase Order that is not cancelled (draft or submitted)
is taken off; a row with nothing left is not brought in, and when nothing at all is left the user
is told which orders hold it. Both ways in use the same mapping: Material Request > Create >
Purchase Order, and Purchase Order > Get Items From > Material Request.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext.stock.doctype.material_request import material_request as erpnext_mr


def on_purchase_orders(mr_items, exclude=None):
	"""{Material Request Item: {"qty": stock qty, "orders": [(Purchase Order, docstatus)]}} over
	Purchase Orders that are not cancelled, leaving out ``exclude`` (the order being made)."""
	if not mr_items:
		return {}
	rows = frappe.db.sql(
		"""select poi.material_request_item, poi.parent, po.docstatus, sum(poi.stock_qty) as qty,
			sum(ifnull(poi.pieces, 0)) as pieces
		from `tabPurchase Order Item` poi
		join `tabPurchase Order` po on po.name = poi.parent
		where poi.material_request_item in %(items)s and po.docstatus < 2 and po.name != %(exclude)s
		group by poi.material_request_item, poi.parent, po.docstatus
		order by po.creation""",
		{"items": tuple(mr_items), "exclude": exclude or ""},
		as_dict=True,
	)
	out = {}
	for r in rows:
		entry = out.setdefault(r.material_request_item, {"qty": 0.0, "pieces": 0, "orders": []})
		entry["qty"] += flt(r.qty)
		entry["pieces"] += cint(r.pieces)
		entry["orders"].append((r.parent, r.docstatus))
	return out


def order_names(orders):
	return ", ".join(
		"{0} ({1})".format(name, _("draft") if docstatus == 0 else _("submitted")) for name, docstatus in orders
	)


def _existing_row_names(target_doc):
	if not target_doc:
		return set(), None
	if isinstance(target_doc, str):
		target_doc = json.loads(target_doc)
	if isinstance(target_doc, dict):
		return {d.get("name") for d in target_doc.get("items") or [] if d.get("name")}, target_doc.get("name")
	return {d.name for d in target_doc.get("items") or [] if d.name}, target_doc.name


def keep_pending_only(doc, existing, source_name):
	"""Rows just mapped from ``source_name`` take only the qty not on another Purchase Order."""
	new_rows = [
		d for d in doc.get("items") or []
		if d.get("material_request_item") and d.get("material_request") == source_name and d.name not in existing
	]
	if not new_rows:
		return doc
	mr_items = {d.material_request_item for d in new_rows}
	exclude = doc.name if doc.name and not doc.is_new() else None
	held = on_purchase_orders(mr_items, exclude)
	requested = {
		r.name: r
		for r in frappe.get_all(
			"Material Request Item",
			{"name": ["in", list(mr_items)]},
			["name", "item_code", "stock_qty", "ordered_qty", "received_qty", "stock_uom", "pieces"],
		)
	}
	# rows of this order that were there before the mapping
	in_doc, pieces_in_doc = {}, {}
	for d in doc.get("items") or []:
		if d.get("material_request_item") in mr_items and d.name in existing:
			in_doc[d.material_request_item] = in_doc.get(d.material_request_item, 0) + flt(d.stock_qty)
			pieces_in_doc[d.material_request_item] = pieces_in_doc.get(d.material_request_item, 0) + cint(d.get("pieces"))

	removed, reduced = [], []
	for d in new_rows:
		mr = requested.get(d.material_request_item)
		if not mr:
			continue
		precision = d.precision("stock_qty") or 3
		taken = max(
			flt(held.get(d.material_request_item, {}).get("qty")) + flt(in_doc.get(d.material_request_item)),
			flt(mr.ordered_qty or mr.received_qty),
		)
		left = flt(flt(mr.stock_qty) - taken, precision)
		mapped = flt(d.stock_qty, precision)
		if left <= 0:
			removed.append((d, mr, held.get(d.material_request_item)))
			continue
		# Pieces too (team feedback 18, 18 Dec: RDMROS26-00003, 350 pcs, 110 on RDPOOS26-00191: the next
		# order took 350 instead of 240): the Material Request's pieces less those on other orders.
		if cint(mr.pieces) > 0:
			pieces_left = max(
				cint(mr.pieces)
				- cint(held.get(d.material_request_item, {}).get("pieces"))
				- cint(pieces_in_doc.get(d.material_request_item)),
				0,
			)
			if cint(d.get("pieces")) > pieces_left:
				d.pieces = pieces_left
			pieces_in_doc[d.material_request_item] = cint(pieces_in_doc.get(d.material_request_item)) + cint(d.get("pieces"))
		if left < mapped:
			d.stock_qty = left
			d.qty = flt(left / (flt(d.conversion_factor) or 1), d.precision("qty"))
			reduced.append((d, mr, mapped, held.get(d.material_request_item)))
		in_doc[d.material_request_item] = flt(in_doc.get(d.material_request_item)) + flt(d.stock_qty)

	if not removed and not reduced:
		return doc

	for d, _mr, _held in removed:
		doc.remove(d)
	for i, d in enumerate(doc.get("items") or [], 1):
		d.idx = i

	if removed and not doc.get("items"):
		lines = [
			_("{0}: {1} {2} already on {3}").format(
				frappe.bold(mr.item_code), flt(mr.stock_qty), mr.stock_uom, order_names((h or {}).get("orders") or [])
				or _("this order")
			)
			for _d, mr, h in removed
		]
		frappe.throw(
			_("Nothing is left to order on Material Request {0}:").format(frappe.bold(source_name))
			+ "<br>" + "<br>".join(lines),
			title=_("Already ordered"),
		)

	lines = [
		_("{0}: {1} of {2} {3} taken; the rest is on {4}").format(
			frappe.bold(d.item_code), flt(d.stock_qty), flt(mr.stock_qty), mr.stock_uom,
			order_names((h or {}).get("orders") or []) or _("this order"),
		)
		for d, mr, _mapped, h in reduced
	] + [
		_("{0}: left out, all of it is on {1}").format(
			frappe.bold(mr.item_code), order_names((h or {}).get("orders") or []) or _("this order")
		)
		for _d, mr, h in removed
	]
	text = (
		_("Only the qty of Material Request {0} not on another Purchase Order was taken:").format(frappe.bold(source_name))
		+ "<br>" + "<br>".join(lines)
	)
	# Create > Purchase Order opens the new order, and Frappe closes the message
	# dialog on that route change (local browser check, 18 Dec): the order also
	# carries the text, and its form shows it at the top until it is saved.
	doc.set_onload(ONLOAD_KEY, text)
	_note(text)
	doc.run_method("calculate_taxes_and_totals")
	return doc


ONLOAD_KEY = "madhav_mr_note"


def _note(text):
	frappe.msgprint(text, title=_("Already on a Purchase Order"), indicator="blue")


@frappe.whitelist()
def make_purchase_order(source_name, target_doc=None, args=None):
	"""Material Request > Create > Purchase Order, and Purchase Order > Get Items From >
	Material Request."""
	existing, _name = _existing_row_names(target_doc)
	doc = erpnext_mr.make_purchase_order(source_name, target_doc, args)
	return keep_pending_only(doc, existing, source_name)


@frappe.whitelist()
def make_purchase_order_based_on_supplier(source_name, target_doc=None, args=None):
	"""Purchase Order > Get Items From > Material Request (of the supplier's items)."""
	existing, _name = _existing_row_names(target_doc)
	doc = erpnext_mr.make_purchase_order_based_on_supplier(source_name, target_doc, args)
	return keep_pending_only(doc, existing, source_name)
