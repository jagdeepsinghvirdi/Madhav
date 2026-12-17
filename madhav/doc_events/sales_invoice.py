# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Sales Invoice rules.

Scrap invoices take the scrap out of stock (team answer D2, sheet 8, 5 Dec 2026).
Since June, 37 Rolling scrap invoices (372 t) were made without Update Stock and without
a Delivery Note, so Scrap RD kept growing in the ERP (1,519 t against about 28 t in the yard).
Every other scrap invoice already used Update Stock from its unit's scrap warehouse.

A direct invoice while a Delivery Note of the same customer, item and length waits to be billed
is refused (audit 12 Dec 2026, gap 1; the length since MAD-209, 15 Dec), and a stock credit note
keeps the link to the invoice it corrects (gap 7); Finance Head may go ahead.

From the date in Selling Settings "Delivery Note first from" (21 Dec 2026, MAD-216), stock items
are invoiced only from a Delivery Note, with no override.
"""

import re

import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate, get_link_to_form, getdate, nowdate

# By-products (Melting Scrap, Zinc Ash, Zinc Dross, Wastage) are sold like scrap: with Update Stock
# from the unit's scrap warehouse (team feedback 14, 15 Dec 2026).
SCRAP_ITEM_GROUPS = ("SCRAP", "BY PRODUCT")


def _scrap_items(item_codes):
	if not item_codes:
		return set()
	return set(
		frappe.get_all(
			"Item",
			filters={"name": ["in", list(item_codes)], "item_group": ["in", list(SCRAP_ITEM_GROUPS)]},
			pluck="name",
		)
	)


def scrap_warehouse_for(cost_center):
	"""The unit's scrap warehouse: a 'Scrap …' warehouse under the warehouse group that has the
	cost center's name (Rolling Division - MUPL → Scrap RD - MUPL, Unit 3 - MUPL → Scrap U3 - MUPL)."""
	if not cost_center:
		return None
	found = frappe.get_all(
		"Warehouse",
		filters={"parent_warehouse": cost_center, "is_group": 0, "disabled": 0, "name": ["like", "Scrap%"]},
		pluck="name",
		limit=2,
	)
	return found[0] if len(found) == 1 else None


def scrap_takes_stock(doc, method=None):
	"""A scrap invoice not made from a Delivery Note always uses Update Stock.

	- Returns follow their invoice (ERPNext copies Update Stock from it), so they are left alone.
	- Rows already made from a Delivery Note took the stock out there.
	- Scrap and other items can't share an invoice that has no Delivery Note: Update Stock is
	  for the whole invoice, and other items would then leave stock too.
	- A blank warehouse on a scrap row becomes the unit's scrap warehouse.
	"""
	if doc.docstatus != 0 or doc.get("is_return"):
		return
	rows = [d for d in doc.get("items") or [] if d.item_code]
	scrap = _scrap_items({d.item_code for d in rows})
	scrap_rows = [d for d in rows if d.item_code in scrap and not d.get("delivery_note")]
	if not scrap_rows:
		return

	other = [d for d in rows if d.item_code not in scrap and not d.get("delivery_note")]
	if other and not doc.get("update_stock"):
		frappe.throw(
			_(
				"Scrap and by-products ({0}) must be invoiced on their own invoice, which takes them out of stock. "
				"Please move {1} to another invoice."
			).format(
				", ".join(sorted({d.item_code for d in scrap_rows})),
				", ".join(sorted({d.item_code for d in other})),
			),
			title=_("Scrap on its own invoice"),
		)

	if not doc.get("update_stock"):
		doc.update_stock = 1

	cost_center = doc.get("cost_center") or next((d.cost_center for d in scrap_rows if d.get("cost_center")), None)
	default_wh = doc.get("set_warehouse") or scrap_warehouse_for(cost_center)
	for d in scrap_rows:
		if not d.get("warehouse") and default_wh:
			d.warehouse = default_wh


# ----------------------------------------------------------------------
# A direct invoice while a Delivery Note waits to be billed (audit 12 Dec 2026, gap 1)
# ----------------------------------------------------------------------

NOTE_WINDOW_DAYS = 7
OVERRIDE_ROLE = "Finance Head"  # the role that may change a locked order rate
LENGTH_PRECISION = 3


def _length(value):
	"""A length in metres, to 3 decimals (the precision of the Length Size fields)."""
	return flt(value, LENGTH_PRECISION)


def _same_product_line(row, note_row):
	"""Is the note row the same product line as the invoice row typed without a note?

	MAD-209 (team, 14 Dec 2026): FG002776 at 6.200 m is not FG002776 at 5.620 m.
	* Same item, and the same length to 3 decimals: the invoice's Length Size against the
	  note row's Length Size or its order line's length (Length Size SO). When either side
	  has no length, the lengths can't tell the lines apart, so the item alone decides (as before).
	* When both rows have a Sales Order line, it must be the same line."""
	if row.item_code != note_row.item_code:
		return False
	if row.get("so_detail") and note_row.so_detail and row.so_detail != note_row.so_detail:
		return False
	length = _length(row.get("length_size"))
	note_lengths = {_length(note_row.length_size), _length(note_row.length_sizeso)} - {0}
	if not length or not note_lengths:
		return True
	return length in note_lengths


def _row_label(item_code, length):
	return "{0} ({1:.3f} m)".format(item_code, length) if length else item_code


def notes_waiting_to_be_billed(doc):
	"""Submitted Delivery Notes of the invoice's customer, not Closed and not fully billed,
	posted within 7 days of the invoice (for the own-unit customer, MAD-229: notes of the invoice's
	own GSTIN only), that have a row still unbilled for the same product line
	as a direct row of this invoice (a row without a Delivery Note): same item and length, and the
	same order line when both have one (see _same_product_line). Notes this invoice already bills
	are left out. Returns [{name, posting_date, items, closed_orders}]; items are labels such as
	"FG002776 (5.620 m)"."""
	if doc.get("is_return") or not doc.get("customer"):
		return []
	direct = [d for d in doc.get("items") or [] if d.item_code and not d.get("delivery_note")]
	if not direct:
		return []
	billed_here = {d.delivery_note for d in doc.get("items") or [] if d.get("delivery_note")}
	posting_date = getdate(doc.get("posting_date") or nowdate())
	rows = frappe.db.sql(
		"""select dn.name, dn.posting_date, dni.item_code, dni.length_size, dni.length_sizeso,
			dni.so_detail, if(so.status = 'Closed', so.name, null) as closed_order
		from `tabDelivery Note` dn
		join `tabDelivery Note Item` dni on dni.parent = dn.name
		left join `tabSales Order` so on so.name = dni.against_sales_order
		where dn.docstatus = 1 and dn.is_return = 0 and dn.status != 'Closed'
			and dn.per_billed < 100
			and dn.customer = %(customer)s and dn.company = %(company)s
			and (%(own_gstin)s = '' or ifnull(dn.company_gstin, '') = %(own_gstin)s)
			and dn.posting_date between %(from_date)s and %(to_date)s
			and dni.item_code in %(items)s
			and (dni.amount = 0 or dni.billed_amt < dni.amount - 0.01)
		order by dn.posting_date, dn.name, dni.idx""",
		{
			"customer": doc.customer,
			"company": doc.company,
			# MAD-229: the own-unit customer is billed by every unit; only this unit's notes count.
			"own_gstin": (doc.get("company_gstin") or "") if doc.get("is_internal_customer") else "",
			"from_date": add_days(posting_date, -NOTE_WINDOW_DAYS),
			"to_date": add_days(posting_date, NOTE_WINDOW_DAYS),
			"items": tuple({d.item_code for d in direct}),
		},
		as_dict=True,
	)
	notes = {}
	for r in rows:
		if r.name in billed_here or not any(_same_product_line(d, r) for d in direct):
			continue
		note = notes.setdefault(
			r.name, frappe._dict(name=r.name, posting_date=r.posting_date, items=[], closed_orders=[])
		)
		label = _row_label(r.item_code, _length(r.length_size) or _length(r.length_sizeso))
		if label not in note["items"]:
			note["items"].append(label)
		if r.closed_order and r.closed_order not in note["closed_orders"]:
			note["closed_orders"].append(r.closed_order)
	return list(notes.values())


def refuse_direct_invoice_when_note_waits(doc, method=None):
	"""Sales Invoice validate: a row typed without a Delivery Note, for an item and length the
	customer has on a Delivery Note still waiting to be billed, is refused. Billing it directly leaves the note
	"To Bill" for ever and its stock in the ERP (MAD-051). Finance Head may go ahead."""
	if doc.docstatus != 0:
		return
	notes = notes_waiting_to_be_billed(doc)
	if not notes:
		return
	lines = "".join(
		"<li>{0} ({1}): {2}</li>".format(
			get_link_to_form("Delivery Note", n.name), formatdate(n.posting_date), ", ".join(n["items"])
		)
		for n in notes
	)
	message = _(
		"{0} has a Delivery Note waiting to be billed for the same item and length:<ul>{1}</ul>"
		"Make the invoice from the note: open the Delivery Note, then <b>Create &gt; Sales Invoice</b>. "
		"An invoice typed separately leaves the note To Bill and its stock in the ERP."
	).format(frappe.bold(doc.customer), lines)
	closed = sorted({o for n in notes for o in n["closed_orders"]})
	if closed:
		# ERPNext makes no invoice from a note whose order is Closed ("Sales Order … is Closed").
		message += "<br><br>" + _(
			"Order {0} is Closed: re-open it first (Sales Order &gt; Status &gt; Re-open), "
			"make the invoice from the note, then close the order again."
		).format(", ".join(get_link_to_form("Sales Order", o) for o in closed))
	if OVERRIDE_ROLE in frappe.get_roles():
		frappe.msgprint(
			message + "<br><br>" + _("You have {0}, so this invoice is allowed.").format(OVERRIDE_ROLE),
			title=_("Delivery Note waiting to be billed"),
			indicator="orange",
		)
		return
	frappe.throw(
		message + "<br><br>" + _("Only {0} can invoice it directly.").format(OVERRIDE_ROLE),
		title=_("Delivery Note waiting to be billed"),
	)


# ----------------------------------------------------------------------
# Credit notes keep the link to the invoice they correct (audit 12 Dec 2026, gap 7)
# ----------------------------------------------------------------------

INVOICE_NO = re.compile(r"[A-Z0-9]+(?:/[A-Z0-9-]+){2,}")


def _stock_items(item_codes):
	if not item_codes:
		return set()
	return set(frappe.get_all("Item", {"name": ["in", list(item_codes)], "is_stock_item": 1}, pluck="name"))


def invoices_named_in(text, customer):
	"""Submitted Sales Invoices of the customer whose number appears in the text."""
	candidates = set(INVOICE_NO.findall((text or "").upper()))
	if not candidates:
		return []
	return frappe.get_all(
		"Sales Invoice",
		{"name": ["in", list(candidates)], "docstatus": 1, "is_return": 0, "customer": customer},
		pluck="name",
	)


def credit_note_link_problem(doc):
	"""Why this credit note can't be saved without a link to its invoice, or None.

	* It takes quantity back on a stock item (Update Stock, or a stock-item row with Qty below
	  0): Return Against is needed.
	* It changes only the value (every Qty 0) of stock items, a rate-difference note: ERPNext
	  refuses Return Against on such a note ("Atleast one item should be entered with negative
	  quantity"), so the Remarks must name the invoice, as the team already writes it
	  ("Agst Inv No. MU/RM/26-27/3584").
	Credit notes on non-stock items only (service, job work) are left alone."""
	if not doc.get("is_return") or doc.get("return_against"):
		return None
	rows = [d for d in doc.get("items") or [] if d.item_code]
	stock = _stock_items({d.item_code for d in rows})
	stock_rows = [d for d in rows if d.item_code in stock]
	if not stock_rows:
		return None
	items = ", ".join(sorted({d.item_code for d in stock_rows}))
	if doc.get("update_stock") or any(flt(d.qty) < 0 for d in stock_rows):
		return _(
			"This credit note takes back {0} but has no <b>Return Against</b>. Make it from the "
			"invoice it returns (Sales Invoice &gt; Create &gt; Return / Credit Note), or fill "
			"Return Against with that invoice."
		).format(frappe.bold(items))
	if all(not flt(d.qty) for d in rows) and not invoices_named_in(doc.get("remarks"), doc.customer):
		return _(
			"This credit note changes only the value of {0} (Qty 0), so ERPNext can't link it with "
			"Return Against. Write the invoice it corrects in <b>Remarks</b>, for example "
			"\"Agst Inv No. MU/RM/26-27/3584\": a submitted invoice of {1}."
		).format(frappe.bold(items), frappe.bold(doc.customer))
	return None


def credit_note_needs_its_invoice(doc, method=None):
	"""Sales Invoice validate: a stock credit note keeps the link to its invoice.
	Finance Head may go ahead."""
	if doc.docstatus != 0:
		return
	problem = credit_note_link_problem(doc)
	if not problem:
		return
	if OVERRIDE_ROLE in frappe.get_roles():
		frappe.msgprint(
			problem + "<br><br>" + _("You have {0}, so this credit note is allowed.").format(OVERRIDE_ROLE),
			title=_("Credit note without its invoice"),
			indicator="orange",
		)
		return
	frappe.throw(
		problem + "<br><br>" + _("Only {0} can save it without the invoice.").format(OVERRIDE_ROLE),
		title=_("Credit note without its invoice"),
	)


# ----------------------------------------------------------------------
# Delivery Note first (MAD-216 / MAD-158, team answer 15 Dec 2026)
# ----------------------------------------------------------------------

DN_FIRST_COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
DN_FIRST_FIELD = "madhav_dn_first_from"  # Selling Settings, "Delivery Note first from"


def delivery_note_first_from():
	"""The date from which every invoice is made from a Delivery Note, or None (off)."""
	if not frappe.get_meta("Selling Settings").has_field(DN_FIRST_FIELD):
		return None
	# Raw value: get_single_value casts an empty Date to 0001-01-01.
	value = frappe.db.sql(
		"select value from `tabSingles` where doctype = 'Selling Settings' and field = %s", DN_FIRST_FIELD
	)
	value = value[0][0] if value else None
	return getdate(value) if value else None


def rows_without_delivery_note(doc):
	"""Rows that should have come from a Delivery Note: on an invoice of MADHAV UDYOG PRIVATE
	LIMITED posted on or after "Delivery Note first from", a row of a stock item without a
	Delivery Note row (delivery_note and dn_detail).

	Left alone: the rule off (date empty), invoices before the date (an old one amended keeps
	its date), other companies, returns / credit notes, debit notes, opening invoices, invoices
	with Update Stock (how scrap is sold, see scrap_takes_stock), non-stock items. No customer
	exceptions (team answer)."""
	start = delivery_note_first_from()
	if not start or doc.get("company") != DN_FIRST_COMPANY:
		return []
	if doc.get("is_return") or doc.get("is_debit_note") or doc.get("update_stock"):
		return []
	if doc.get("is_opening") == "Yes":
		return []
	if getdate(doc.get("posting_date") or nowdate()) < start:
		return []
	rows = [
		d for d in doc.get("items") or [] if d.item_code and not (d.get("delivery_note") and d.get("dn_detail"))
	]
	stock = _stock_items({d.item_code for d in rows})
	return [d for d in rows if d.item_code in stock]


def delivery_note_first(doc, method=None):
	"""Sales Invoice validate (Save and Submit): from "Delivery Note first from" (Selling
	Settings), stock items are invoiced only from a Delivery Note. No override: the team
	raises the note first for every customer."""
	rows = rows_without_delivery_note(doc)
	if not rows:
		return
	listed = "".join(
		"<li>{0}</li>".format(_("Row {0}: {1}").format(d.idx, frappe.bold(d.item_code))) for d in rows
	)
	frappe.throw(
		_(
			"From {0} every sales invoice is made from a Delivery Note. These rows have no "
			"Delivery Note:<ul>{1}</ul>Make the Delivery Note first, then the invoice from it: "
			"open the Delivery Note, then <b>Create &gt; Sales Invoice</b>. "
			"Scrap and by-products are sold with <b>Update Stock</b> ticked."
		).format(formatdate(delivery_note_first_from()), listed),
		title=_("Delivery Note first"),
	)
