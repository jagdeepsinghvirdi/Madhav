# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Sales Invoice rules.

Scrap invoices take the scrap out of stock (team answer D2, sheet 8, 5 Dec 2026).
Since June, 37 Rolling scrap invoices (372 t) were made without Update Stock and without
a Delivery Note, so Scrap RD kept growing in the ERP (1,519 t against about 28 t in the yard).
Every other scrap invoice already used Update Stock from its unit's scrap warehouse.
"""

import frappe
from frappe import _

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
