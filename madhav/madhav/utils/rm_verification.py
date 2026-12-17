"""MAD-244 (team, 17 Dec 2026): raw-material Purchase Receipts and Purchase Invoices are
checked by Tilak ji before Submit.

"Raw material Purchase Receipts and Purchase Invoices are occasionally booked under an
incorrect item code, causing issues during production entries. [...] adding a mandatory
verification step by Tilak Ji prior to finalizing these entries."

* **Raw-material row**: a row whose item's Item Group is one of the groups listed in
  Buying Settings > "Raw material check item groups" (exact group, sub-groups are not
  included). Default (patch ``mad244_raw_material_check``): RAW MATERIAL and its RM groups
  (billets/blooms, angles, beams, channels, flats, pipes, plates, rounds, structure); not
  zinc, MIG wire or HDG nut bolts.
* **When**: Buying Settings > "Raw material check from" (posting date). Empty = off.
* **Who**: users with the role ``Raw Material Verifier`` see a **Verify** button on a saved
  draft that needs the check. Verify records who and when (``madhav_rm_verified_by`` /
  ``madhav_rm_verified_on``) and a comment listing the rows. It writes the two fields
  directly, so the verifier needs only read access and the Purchase Invoice Workflow's
  "allow edit" roles do not matter.
* **Editing after the check**: the item codes of the raw-material rows are kept with the
  check (``madhav_rm_verified_rows``). Changing an item code, or adding or removing a
  raw-material row, clears the check on Save. Quantity changes do not: QC changes the
  quantities after the check (Quality Inspection), and the team's problem is the item code.
* **Submit** (also a workflow transition that submits, e.g. "Approve" in the Purchase
  Invoice Workflow) is refused until the check is done.
* **Not checked**: returns (debit notes), opening entries, internal-supplier receipts and
  invoices (made from our own Delivery Note), documents posted before the start date,
  submitted or cancelled documents, and Purchase Invoice rows made from a Purchase Receipt
  row with the same item code when that Purchase Receipt was checked (or was posted before
  the start date). A Purchase Invoice with Update Stock is a receipt itself, so its
  raw-material rows are checked.
"""

import json

import frappe
from frappe import _
from frappe.utils import get_fullname, getdate, nowdate, now_datetime

ROLE = "Raw Material Verifier"
DOCTYPES = ("Purchase Receipt", "Purchase Invoice")
SETTINGS = "Buying Settings"
FROM_FIELD = "madhav_rm_check_from"
GROUPS_FIELD = "madhav_rm_check_item_groups"
GROUP_DOCTYPE = "Raw Material Check Item Group"

VERIFIED_BY = "madhav_rm_verified_by"
VERIFIED_ON = "madhav_rm_verified_on"
VERIFIED_ROWS = "madhav_rm_verified_rows"
CHECK_NEEDED = "madhav_rm_check_needed"

DEFAULT_ITEM_GROUPS = (
	"RAW MATERIAL",
	"RM BILLET/BLOOM",
	"RM STRUCTURE",
	"RM PLATE",
	"RM ANGLE",
	"RM BEAM",
	"RM CHANNEL",
	"RM FLAT",
	"RM PIPE",
	"RM ROUND",
)


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------


def check_from():
	"""The posting date from which the check applies, or None (off)."""
	if not frappe.get_meta(SETTINGS).has_field(FROM_FIELD):
		return None
	# Raw value: get_single_value casts an empty Date to 0001-01-01.
	value = frappe.db.sql(
		"select value from `tabSingles` where doctype = %s and field = %s", (SETTINGS, FROM_FIELD)
	)
	value = value[0][0] if value else None
	return getdate(value) if value else None


def check_item_groups():
	"""The item groups whose items are raw material for this check."""
	if not frappe.get_meta(SETTINGS).has_field(GROUPS_FIELD):
		return set()
	return set(
		frappe.get_all(
			GROUP_DOCTYPE,
			filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": GROUPS_FIELD},
			pluck="item_group",
		)
	)


# ----------------------------------------------------------------------
# Which rows need the check
# ----------------------------------------------------------------------


def _applies(doc, start):
	if doc.doctype not in DOCTYPES or not start:
		return False
	if doc.get("is_return") or doc.get("is_opening") == "Yes" or doc.get("is_internal_supplier"):
		return False
	return getdate(doc.get("posting_date") or nowdate()) >= start


def raw_material_rows(doc, groups=None):
	"""Rows of the document whose item is in a checked item group."""
	groups = check_item_groups() if groups is None else groups
	rows = [d for d in doc.get("items") or [] if d.item_code]
	if not rows or not groups:
		return []
	item_group = dict(
		frappe.get_all(
			"Item",
			filters={"name": ["in", list({d.item_code for d in rows})]},
			fields=["name", "item_group"],
			as_list=True,
		)
	)
	return [d for d in rows if item_group.get(d.item_code) in groups]


def _covered_by_receipt(row, start):
	"""A Purchase Invoice row made from a Purchase Receipt row with the same item code, when
	that receipt was checked or was posted before the check started."""
	if not (row.get("purchase_receipt") and row.get("pr_detail")):
		return False
	pr_item = frappe.db.get_value("Purchase Receipt Item", row.pr_detail, ["parent", "item_code"], as_dict=True)
	if not pr_item or pr_item.parent != row.purchase_receipt or pr_item.item_code != row.item_code:
		return False
	pr = frappe.db.get_value(
		"Purchase Receipt", row.purchase_receipt, ["docstatus", "posting_date"], as_dict=True
	)
	if not pr or pr.docstatus != 1:
		return False
	return getdate(pr.posting_date) < start or receipt_checked(row.purchase_receipt)


def receipt_checked(purchase_receipt):
	"""Whether the Purchase Receipt's raw-material rows were checked (Verified by set)."""
	if not frappe.get_meta("Purchase Receipt").has_field(VERIFIED_BY):
		return False
	return bool(frappe.db.get_value("Purchase Receipt", purchase_receipt, VERIFIED_BY))


def check_state(doc):
	"""(raw-material rows, rows that need the check). Both empty when the check is off or
	does not apply to the document."""
	start = check_from()
	if not _applies(doc, start):
		return [], []
	rm_rows = raw_material_rows(doc)
	if doc.doctype == "Purchase Invoice":
		needed = [d for d in rm_rows if not _covered_by_receipt(d, start)]
	else:
		needed = list(rm_rows)
	return rm_rows, needed


def rows_key(rm_rows):
	"""What the check covers: the item codes of the raw-material rows (order does not matter)."""
	return json.dumps(sorted(d.item_code for d in rm_rows))


def is_verified(doc, rm_rows):
	return bool(doc.get(VERIFIED_BY)) and doc.get(VERIFIED_ROWS) == rows_key(rm_rows)


def verifier_names():
	"""Full names of the enabled users with the role (Administrator left out)."""
	users = frappe.db.sql(
		"""select distinct u.name from `tabHas Role` hr inner join `tabUser` u on u.name = hr.parent
		where hr.parenttype = 'User' and hr.role = %s and u.enabled = 1
		and u.name not in ('Administrator', 'Guest') order by u.name""",
		ROLE,
	)
	return [get_fullname(u[0]) for u in users]


# ----------------------------------------------------------------------
# Hooks
# ----------------------------------------------------------------------


def validate(doc, method=None):
	"""Purchase Receipt / Purchase Invoice validate (Save and Submit): mark whether the check
	is needed, and clear a check whose raw-material rows have changed since."""
	if doc.docstatus == 2 or getattr(doc, "_action", None) in ("update_after_submit", "cancel"):
		return
	rm_rows, needed = check_state(doc)
	if doc.meta.has_field(CHECK_NEEDED):
		doc.set(CHECK_NEEDED, 1 if needed else 0)
	if doc.get(VERIFIED_BY) and doc.get(VERIFIED_ROWS) != rows_key(rm_rows):
		by = get_fullname(doc.get(VERIFIED_BY))
		doc.set(VERIFIED_BY, None)
		doc.set(VERIFIED_ON, None)
		doc.set(VERIFIED_ROWS, None)
		if needed:
			frappe.msgprint(
				_("The raw-material rows changed after {0} checked them. The check is cleared: ask for it again.").format(
					by
				),
				title=_("Raw material check"),
				indicator="orange",
			)
		if not doc.is_new():
			doc.add_comment("Info", _("Raw material check by {0} cleared: the raw-material rows changed.").format(by))


def before_submit(doc, method=None):
	"""Purchase Receipt / Purchase Invoice before_submit (also a workflow transition that
	submits): refused until the raw-material rows are checked."""
	rm_rows, needed = check_state(doc)
	if not needed or is_verified(doc, rm_rows):
		return
	names = verifier_names()
	who = ", ".join(names) if names else _("a user with the role {0}").format(frappe.bold(ROLE))
	listed = "".join(
		"<li>{0}</li>".format(_("Row {0}: {1} {2}").format(d.idx, frappe.bold(d.item_code), d.item_name or ""))
		for d in needed
	)
	frappe.throw(
		_(
			"Raw-material rows must be checked before Submit:<ul>{0}</ul>"
			"Save the {1}, then ask {2} to open it and click <b>Verify</b>."
		).format(listed, _(doc.doctype), who),
		title=_("Raw material check"),
	)


# ----------------------------------------------------------------------
# Verify (button)
# ----------------------------------------------------------------------


def _get_draft(doctype, name):
	if doctype not in DOCTYPES:
		frappe.throw(_("Only Purchase Receipts and Purchase Invoices are checked here."))
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	return doc


def _row_dict(d, needs_check):
	return {
		"idx": d.idx,
		"item_code": d.item_code,
		"item_name": d.item_name,
		"qty": d.qty,
		"uom": d.uom,
		"warehouse": d.get("warehouse"),
		"purchase_receipt": d.get("purchase_receipt"),
		"needs_check": needs_check,
	}


@frappe.whitelist()
def rows_to_verify(doctype, name):
	"""The raw-material rows of a draft, for the Verify dialog."""
	doc = _get_draft(doctype, name)
	rm_rows, needed = check_state(doc)
	needed_names = {d.name for d in needed}
	return {
		"can_verify": ROLE in frappe.get_roles(),
		"verified": is_verified(doc, rm_rows),
		"rows": [_row_dict(d, d.name in needed_names) for d in rm_rows],
	}


@frappe.whitelist()
def verify(doctype, name):
	"""Record that the raw-material rows of a saved draft were checked (role Raw Material
	Verifier)."""
	if ROLE not in frappe.get_roles():
		frappe.throw(_("Only a user with the role {0} can verify.").format(frappe.bold(ROLE)), frappe.PermissionError)
	doc = _get_draft(doctype, name)
	if doc.docstatus != 0:
		frappe.throw(_("Only a draft can be verified."))
	rm_rows, needed = check_state(doc)
	if not needed:
		frappe.throw(_("No raw-material rows on this {0} need a check.").format(_(doctype)))
	for d in rm_rows:
		if frappe.db.get_value("Item", d.item_code, "disabled"):
			frappe.throw(_("Row {0}: item {1} is disabled.").format(d.idx, frappe.bold(d.item_code)))

	user = frappe.session.user
	when = now_datetime()
	# Direct write: the verifier needs only read access, and a workflow state's "allow edit"
	# role does not apply. modified changes, so a form opened before must be reloaded
	# before it can be saved (no silent overwrite of the check).
	frappe.db.set_value(
		doctype,
		name,
		{VERIFIED_BY: user, VERIFIED_ON: when, VERIFIED_ROWS: rows_key(rm_rows)},
		update_modified=True,
	)
	listed = ", ".join("{0} {1}".format(d.item_code, d.item_name or "").strip() for d in rm_rows)
	doc.add_comment("Info", _("Raw-material rows checked by {0}: {1}").format(get_fullname(user), listed))
	return {VERIFIED_BY: user, VERIFIED_ON: when}
