# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Sales Invoice rules.

Scrap invoices take the scrap out of stock (team answer D2, sheet 8, 5 Dec 2026).
Since June, 37 Rolling scrap invoices (372 t) were made without Update Stock and without
a Delivery Note, so Scrap RD kept growing in the ERP (1,519 t against about 28 t in the yard).
Every other scrap invoice already used Update Stock from its unit's scrap warehouse.

A stock credit note keeps the link to the invoice it corrects (audit 12 Dec 2026, gap 7);
Finance Head may go ahead.
"""

import re

import frappe
from frappe import _
from frappe.utils import flt

SCRAP_ITEM_GROUPS = ("SCRAP",)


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
				"Scrap ({0}) must be invoiced on its own invoice, which takes it out of stock. "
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


OVERRIDE_ROLE = "Finance Head"  # the role that may change a locked order rate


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
