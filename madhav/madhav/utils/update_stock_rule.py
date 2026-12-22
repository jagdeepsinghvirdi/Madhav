# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-244 (team, 22 Dec 2026): when a Purchase Invoice must have Update Stock ticked.

"It has allowed to save the purchase invoice before the quality in the test case
RDPRM/26-27-00876. Please also enforce the following rules for the Update Stock checkbox:
* Direct Invoice: Update Stock must be ticked.
* Invoice Against Purchase Receipt: Allow booking without Update Stock ticked.
* Value Credit Note / Debit Note: Update Stock must not be ticked."

RDPRM/26-27-00876 had a billet, no Purchase Receipt and Update Stock off: no stock moved, so
ERPNext asked for no Quality Inspection. With the tick on, ERPNext itself asks for one.

Checked on Save (and so on Submit), on rows of stock items only:
* direct invoice: a row without a Purchase Receipt needs the tick;
* value credit note: the credit note series (RMCN, OSCN, MUPCN, RDPCN), which the team books as an
  ordinary invoice that only adds value: never ticked;
* value debit note: a return whose stock rows all have qty 0: never ticked. A return with a qty may
  be goods sent back (ticked) or a rate or weight difference (not ticked); both are allowed.

Not checked: opening invoices, invoices from our own units (MAD-229: the goods move with our own
Delivery Note), subcontracting, fixed assets, items the supplier sends straight to the customer.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

VALUE_CREDIT_NOTE_SERIES = ("RMCN/", "OSCN/", "MUPCN/", "RDPCN/")


def is_value_credit_note(doc):
	"""By the naming series: these are not returns, they add value to an earlier purchase."""
	return not cint(doc.get("is_return")) and (doc.get("naming_series") or doc.get("name") or "").startswith(
		VALUE_CREDIT_NOTE_SERIES)


def is_exempt(doc):
	return (
		doc.get("is_opening") == "Yes"
		or cint(doc.get("is_internal_supplier"))
		or cint(doc.get("is_subcontracted"))
		or frappe.flags.in_patch
		or frappe.flags.in_migrate
	)


def stock_rows(doc):
	return [
		d
		for d in doc.get("items") or []
		if d.get("item_code")
		and not cint(d.get("is_fixed_asset"))
		and not cint(d.get("delivered_by_supplier"))
		and cint(frappe.get_cached_value("Item", d.item_code, "is_stock_item"))
	]


def validate(doc, method=None):
	"""Purchase Invoice validate."""
	if cint(doc.docstatus) == 2 or is_exempt(doc):
		return
	rows = stock_rows(doc)
	if not rows:
		return
	ticked = cint(doc.get("update_stock"))

	if is_value_credit_note(doc):
		if ticked:
			_refuse_ticked(_("a credit note that only changes the value"))
		return
	if cint(doc.get("is_return")):
		if ticked and not any(flt(d.qty) for d in rows):
			_refuse_ticked(_("a debit note that only changes the value (every qty is 0)"))
		return
	if ticked:
		return
	direct = [d for d in rows if not (d.get("purchase_receipt") or d.get("pr_detail"))]
	if not direct:
		return
	message = _("Tick <b>Update Stock</b>: this invoice brings in stock without a Purchase Receipt ({0}).").format(
		", ".join(_("row {0} {1}").format(d.idx, d.item_code) for d in direct[:5]) + (" …" if len(direct) > 5 else "")
	)
	if len(direct) < len(rows):
		message += "<br><br>" + _(
			"The other rows are against a Purchase Receipt and cannot have Update Stock. Book the direct rows on their own invoice."
		)
	else:
		message += "<br><br>" + _(
			"If the goods came in on a Purchase Receipt, use Get Items From › Purchase Receipt instead."
		)
	frappe.throw(message, title=_("Update Stock is needed"))


def _refuse_ticked(what):
	frappe.throw(
		_("Untick <b>Update Stock</b>: this is {0}, no goods move.").format(what),
		title=_("Update Stock must be off"),
	)
