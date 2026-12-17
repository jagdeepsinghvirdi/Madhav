# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

"""Billing Readiness (feedback 14, 15 Dec 2026): what to clear before "Delivery Note first"
starts (Selling Settings "Delivery Note first from", check in doc_events/sales_invoice.py).
From that date an invoice of MADHAV UDYOG PRIVATE LIMITED for a stock item is made from a
Delivery Note, or has Update Stock ticked (scrap and by-products). One row per finding.
Read-only: nothing is changed."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from madhav.doc_events.sales_invoice import DN_FIRST_COMPANY, delivery_note_first_from

DEFAULT_LOOK_BACK = 30
SCRAP_GROUPS = ("SCRAP", "BY PRODUCT")
TRADING = "TRADING"

DRAFT_DN = _("1. Draft Delivery Note")
UNBILLED_DN = _("2. Delivery Note not fully billed")
NO_STOCK = _("3a. Sold without Delivery Note, no stock")
TRADING_SOLD = _("3b. Trading item sold without Delivery Note")
SCRAP_STOCK = _("4. Scrap / by-product stock")
DRAFT_SI = _("5. Draft invoice would be refused")
CHECKS = (DRAFT_DN, UNBILLED_DN, NO_STOCK, TRADING_SOLD, SCRAP_STOCK, DRAFT_SI)


@frappe.whitelist()
def default_start_date():
	return str(delivery_note_first_from() or getdate(today()))


def execute(filters=None):
	filters = frappe._dict(filters or {})
	filters.company = filters.get("company") or DN_FIRST_COMPANY
	filters.start_date = getdate(filters.get("start_date") or default_start_date())
	days = filters.get("look_back_days")
	filters.since = add_days(today(), -cint(DEFAULT_LOOK_BACK if days in (None, "") else days))

	data = (
		draft_delivery_notes(filters)
		+ unbilled_delivery_notes(filters)
		+ sold_without_delivery_note(filters)
		+ scrap_stock(filters)
		+ draft_invoices_refused(filters)
	)
	return get_columns(), data, None, None, get_summary(data)


def get_columns():
	return [
		{"label": _("Check"), "fieldname": "check", "fieldtype": "Data", "width": 260},
		{"label": _("Document Type"), "fieldname": "doctype", "fieldtype": "Link", "options": "DocType", "width": 130},
		{"label": _("Document"), "fieldname": "document", "fieldtype": "Dynamic Link", "options": "doctype", "width": 170},
		{"label": _("Item"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 110},
		{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
		{"label": _("Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 180},
		{"label": _("Qty (t)"), "fieldname": "qty", "fieldtype": "Float", "precision": 3, "width": 100},
		{"label": _("Note"), "fieldname": "note", "fieldtype": "Data", "width": 420},
	]


def get_summary(data):
	summary = []
	for check in CHECKS:
		rows = [r for r in data if r.check == check]
		value = len(rows)
		if check == SCRAP_STOCK:
			value = sum(1 for r in rows if r.needs_count)
		summary.append(
			{"label": check, "value": value, "datatype": "Int", "indicator": "Red" if value else "Green"}
		)
	return summary


def row(check, doctype=None, document=None, item_code=None, item_name=None, warehouse=None, qty=None, note=None, **extra):
	return frappe._dict(
		check=check, doctype=doctype, document=document, item_code=item_code, item_name=item_name,
		warehouse=warehouse, qty=flt(qty, 3) if qty is not None else None, note=note, **extra,
	)


def uom_note(stock_uom):
	return "" if not stock_uom or stock_uom == "Tonne" else _(" (qty in {0})").format(stock_uom)


# 1
def draft_delivery_notes(filters):
	notes = frappe.db.sql(
		"""select name, posting_date, customer_name, total_qty, set_warehouse, owner
		from `tabDelivery Note` where docstatus = 0 and company = %s
		order by posting_date, name""",
		filters.company,
		as_dict=True,
	)
	return [
		row(
			DRAFT_DN, "Delivery Note", d.name, warehouse=d.set_warehouse, qty=d.total_qty,
			note=_("Draft dated {0}, {1}, made by {2}: submit it or delete it").format(
				d.posting_date, d.customer_name, d.owner
			),
		)
		for d in notes
	]


# 2
def unbilled_delivery_notes(filters):
	notes = frappe.db.sql(
		"""select name, posting_date, customer_name, total_qty, set_warehouse, per_billed, status
		from `tabDelivery Note`
		where docstatus = 1 and company = %s and is_return = 0
			and per_billed < 100 and status != 'Closed'
		order by posting_date, name""",
		filters.company,
		as_dict=True,
	)
	return [
		row(
			UNBILLED_DN, "Delivery Note", d.name, warehouse=d.set_warehouse, qty=d.total_qty,
			note=_("{0} dated {1}, {2}, billed {3}%: make the invoice from it, or close it").format(
				d.status, d.posting_date, d.customer_name, flt(d.per_billed, 1)
			),
		)
		for d in notes
	]


def actual_qty(company, item_code, warehouse=None):
	"""Current actual qty in the warehouse, or in all warehouses of the company."""
	condition = "and b.warehouse = %(warehouse)s" if warehouse else ""
	return flt(
		frappe.db.sql(
			f"""select sum(b.actual_qty) from `tabBin` b
			join `tabWarehouse` w on w.name = b.warehouse
			where b.item_code = %(item_code)s and w.company = %(company)s {condition}""",
			{"item_code": item_code, "warehouse": warehouse, "company": company},
		)[0][0]
	)


def sold_lines(filters, condition, values=None):
	"""Item rows of submitted invoices (not returns) in the look-back window, per item and warehouse."""
	return frappe.db.sql(
		f"""select sii.item_code, i.item_name, i.item_group, i.stock_uom, sii.warehouse,
			sum(sii.stock_qty) as sold, count(distinct si.name) as invoices
		from `tabSales Invoice Item` sii
		join `tabSales Invoice` si on si.name = sii.parent
		join `tabItem` i on i.name = sii.item_code
		where si.docstatus = 1 and si.company = %(company)s and si.is_return = 0
			and si.posting_date >= %(since)s and i.is_stock_item = 1 {condition}
		group by sii.item_code, sii.warehouse
		order by sii.item_code, sii.warehouse""",
		dict(values or {}, company=filters.company, since=filters.since),
		as_dict=True,
	)


# 3
def sold_without_delivery_note(filters):
	lines = sold_lines(
		filters,
		"""and si.update_stock = 0 and ifnull(sii.delivery_note, '') = ''
		and i.item_group not in %(scrap)s""",
		{"scrap": SCRAP_GROUPS},
	)
	rows = []
	for d in lines:
		stock = actual_qty(filters.company, d.item_code, d.warehouse)
		sold = _("Sold {0} on {1} invoice(s) since {2} without a Delivery Note{3}").format(
			flt(d.sold, 3), d.invoices, filters.since, uom_note(d.stock_uom)
		)
		if not d.warehouse:
			sold += _("; the invoice rows have no warehouse, qty is the stock in all warehouses")
		if d.item_group == TRADING:
			note = _("{0}. Trading items must now come on a Delivery Note").format(sold)
			if stock <= 0:
				note += _("; no stock to deliver from: needs the stock upload / a count")
			rows.append(row(TRADING_SOLD, None, None, d.item_code, d.item_name, d.warehouse, stock, note))
		elif stock <= 0:
			note = _("{0}. No stock to deliver from: needs the stock upload / a count").format(sold)
			rows.append(row(NO_STOCK, None, None, d.item_code, d.item_name, d.warehouse, stock, note))
	return rows


# 4
def scrap_stock(filters):
	"""Scrap and by-products sold in the window: stock in every warehouse of the company that
	has held the item (zero included) and in the warehouses it was sold from."""
	lines = sold_lines(filters, "and i.item_group in %(scrap)s", {"scrap": SCRAP_GROUPS})
	places = {}  # (item, warehouse) -> sold line or None
	for d in lines:
		places[(d.item_code, d.warehouse)] = d
	items = {d.item_code: d for d in lines}
	if items:
		bins = frappe.db.sql(
			"""select b.item_code, b.warehouse from `tabBin` b
			join `tabWarehouse` w on w.name = b.warehouse
			where b.item_code in %(items)s and w.company = %(company)s""",
			{"items": list(items), "company": filters.company},
			as_dict=True,
		)
		for b in bins:
			places.setdefault((b.item_code, b.warehouse), None)

	rows = []
	for (item_code, warehouse), sold in sorted(places.items(), key=lambda p: (p[0][0], p[0][1] or "")):
		item = items[item_code]
		stock = actual_qty(filters.company, item_code, warehouse)
		needs_count = stock <= 0
		if needs_count:
			note = _("No stock: needs a physical count before invoices with Update Stock can go through")
		else:
			note = _("Stock available")
		if sold:
			note += _(". Sold {0} on {1} invoice(s) since {2}{3}").format(
				flt(sold.sold, 3), sold.invoices, filters.since, uom_note(item.stock_uom)
			)
			if not warehouse:
				note += _("; the invoice rows have no warehouse, qty is the stock in all warehouses")
		rows.append(
			row(SCRAP_STOCK, None, None, item_code, item.item_name, warehouse, stock, note, needs_count=needs_count)
		)
	return rows


# 5
def draft_invoices_refused(filters):
	"""Drafts that the "Delivery Note first" check would refuse on submit. A draft without
	"Edit Posting Date and Time" takes the day it is submitted, so it counts whatever its date."""
	lines = frappe.db.sql(
		"""select si.name, si.posting_date, si.set_posting_time, si.customer_name, si.owner,
			sii.idx, sii.item_code, sii.item_name, sii.warehouse, sii.stock_qty, sii.stock_uom
		from `tabSales Invoice Item` sii
		join `tabSales Invoice` si on si.name = sii.parent
		join `tabItem` i on i.name = sii.item_code
		where si.docstatus = 0 and si.company = %(company)s and si.is_return = 0
			and si.is_debit_note = 0 and si.update_stock = 0 and ifnull(si.is_opening, 'No') != 'Yes'
			and (si.posting_date >= %(start)s or si.set_posting_time = 0)
			and i.is_stock_item = 1
			and (ifnull(sii.delivery_note, '') = '' or ifnull(sii.dn_detail, '') = '')
		order by si.posting_date, si.name, sii.idx""",
		{"company": filters.company, "start": filters.start_date},
		as_dict=True,
	)
	return [
		row(
			DRAFT_SI, "Sales Invoice", d.name, d.item_code, d.item_name, d.warehouse, d.stock_qty,
			_("Row {0} has no Delivery Note{1} ({2}, {3}, made by {4}): make it from a Delivery Note, or tick Update Stock for scrap").format(
				d.idx, uom_note(d.stock_uom), d.customer_name,
				_("dated {0}").format(d.posting_date) if d.set_posting_time else _("takes the date it is submitted"),
				d.owner,
			),
		)
		for d in lines
	]
