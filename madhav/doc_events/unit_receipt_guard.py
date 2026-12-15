"""Material Receipts into Unit 2 and Unit 3 warehouses (MAD-219, team answer 15 Dec 2026).

Unit 2 processes plates only: Unit 3 sends plates to Unit 2, which returns them after processing.
Since 1 Nov these moves were booked as Material Receipts (31 into Raw Material U2, 32 into RFG U3),
which make new stock out of nothing. The right entry is a Material Transfer each way:
RFG U3 → Raw Material U2, Unit 2's production, then RFG U2 → RFG U3.
Finance Head may still submit a real receipt.
"""

import frappe
from frappe import _

GUARDED_WAREHOUSES = ("Raw Material U2 - MUPL", "RFG U3 - MUPL")
OVERRIDE_ROLE = "Finance Head"


def guarded_rows(doc):
	if doc.get("purpose") != "Material Receipt":
		return []
	return [d for d in doc.get("items") or [] if d.get("t_warehouse") in GUARDED_WAREHOUSES]


def refuse_unit_material_receipt(doc, method=None):
	"""Stock Entry before_submit."""
	rows = guarded_rows(doc)
	if not rows:
		return
	listed = "".join(
		"<li>{0}</li>".format(_("Row {0}: {1} into {2}").format(d.idx, frappe.bold(d.item_code), d.t_warehouse))
		for d in rows
	)
	message = _(
		"A Material Receipt makes new stock with no purchase or production behind it:<ul>{0}</ul>"
		"Plates sent from Unit 3 to Unit 2 and back are a <b>Material Transfer</b>: "
		"RFG U3 - MUPL → Raw Material U2 - MUPL, then after processing RFG U2 - MUPL → RFG U3 - MUPL."
	).format(listed)
	if OVERRIDE_ROLE in frappe.get_roles():
		frappe.msgprint(
			message + "<br><br>" + _("You have {0}, so this receipt is allowed.").format(OVERRIDE_ROLE),
			title=_("Use a Material Transfer"),
			indicator="orange",
		)
		return
	frappe.throw(
		message + "<br><br>" + _("Only {0} can submit this receipt.").format(OVERRIDE_ROLE),
		title=_("Use a Material Transfer"),
	)
