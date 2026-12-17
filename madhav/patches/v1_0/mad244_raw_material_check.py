"""MAD-244 (team, 17 Dec 2026): raw-material Purchase Receipts and Purchase Invoices are
checked by Tilak ji before Submit. See madhav/madhav/utils/rm_verification.py.

Adds (kept in fixtures too):
* Buying Settings: "Raw material check from" (empty = off) and "Raw material check item
  groups" (filled with the default groups when empty);
* Purchase Receipt and Purchase Invoice: a "Raw material check" section with Verified by /
  Verified on (read only), and two hidden fields;
* the role Raw Material Verifier, with read access to Purchase Receipt and Purchase Invoice,
  given to tilak@madhavudyog.com when that user exists and is enabled.

The check stays off until a date is set in Buying Settings."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from madhav.madhav.utils import rm_verification as rv

VERIFIER_USER = "tilak@madhavudyog.com"


def _document_fields(after):
	return [
		{
			"fieldname": "madhav_rm_check_section",
			"label": "Raw material check",
			"fieldtype": "Section Break",
			"insert_after": after,
			"depends_on": f"eval:doc.{rv.CHECK_NEEDED} || doc.{rv.VERIFIED_BY}",
			"module": "Madhav",
		},
		{
			"fieldname": rv.VERIFIED_BY,
			"label": "Verified by",
			"fieldtype": "Link",
			"options": "User",
			"insert_after": "madhav_rm_check_section",
			"read_only": 1,
			"no_copy": 1,
			"allow_on_submit": 0,
			"description": "MAD-244: raw-material rows checked (role Raw Material Verifier, Verify button).",
			"module": "Madhav",
		},
		{
			"fieldname": "madhav_rm_check_column",
			"fieldtype": "Column Break",
			"insert_after": rv.VERIFIED_BY,
			"module": "Madhav",
		},
		{
			"fieldname": rv.VERIFIED_ON,
			"label": "Verified on",
			"fieldtype": "Datetime",
			"insert_after": "madhav_rm_check_column",
			"read_only": 1,
			"no_copy": 1,
			"module": "Madhav",
		},
		{
			"fieldname": rv.CHECK_NEEDED,
			"label": "Raw material check needed",
			"fieldtype": "Check",
			"insert_after": rv.VERIFIED_ON,
			"read_only": 1,
			"hidden": 1,
			"no_copy": 1,
			"module": "Madhav",
		},
		{
			"fieldname": rv.VERIFIED_ROWS,
			"label": "Verified item codes",
			"fieldtype": "Small Text",
			"insert_after": rv.CHECK_NEEDED,
			"read_only": 1,
			"hidden": 1,
			"no_copy": 1,
			"module": "Madhav",
		},
	]


CUSTOM_FIELDS = {
	"Buying Settings": [
		{
			"fieldname": "madhav_rm_check_section",
			"label": "Raw material check (MAD-244)",
			"fieldtype": "Section Break",
			"insert_after": "allow_zero_qty_in_purchase_order",
			"module": "Madhav",
		},
		{
			"fieldname": rv.FROM_FIELD,
			"label": "Raw material check from",
			"fieldtype": "Date",
			"insert_after": "madhav_rm_check_section",
			"description": (
				"Madhav (MAD-244): from this posting date, a Purchase Receipt or Purchase Invoice "
				"with an item of the groups below is submitted only after a user with the role "
				"Raw Material Verifier has clicked Verify. Returns and invoices made from a "
				"checked receipt are left alone. Empty = off."
			),
			"module": "Madhav",
		},
		{
			"fieldname": rv.GROUPS_FIELD,
			"label": "Raw material check item groups",
			"fieldtype": "Table MultiSelect",
			"options": rv.GROUP_DOCTYPE,
			"insert_after": rv.FROM_FIELD,
			"description": "Items whose Item Group is exactly one of these (sub-groups are not included).",
			"module": "Madhav",
		},
	],
	"Purchase Receipt": _document_fields("items"),
	"Purchase Invoice": _document_fields("items"),
}


def ensure_role():
	if not frappe.db.exists("Role", rv.ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": rv.ROLE, "desk_access": 1}).insert(ignore_permissions=True)


def ensure_read_access():
	"""Read on Purchase Receipt and Purchase Invoice for the role (the verifier may have no
	other role that reads invoices: Tilak ji on live has none)."""
	from frappe.permissions import add_permission

	for doctype in rv.DOCTYPES:
		if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": rv.ROLE, "permlevel": 0, "if_owner": 0}):
			add_permission(doctype, rv.ROLE, 0, "read")


def ensure_default_groups():
	"""Fill the item-group list with the default groups that exist, when it is empty."""
	filters = {"parent": rv.SETTINGS, "parenttype": rv.SETTINGS, "parentfield": rv.GROUPS_FIELD}
	if frappe.get_all(rv.GROUP_DOCTYPE, filters=filters, limit=1):
		return
	for idx, group in enumerate([g for g in rv.DEFAULT_ITEM_GROUPS if frappe.db.exists("Item Group", g)], 1):
		frappe.get_doc({"doctype": rv.GROUP_DOCTYPE, "idx": idx, "item_group": group, **filters}).db_insert()


def ensure_verifier():
	if frappe.db.get_value("User", VERIFIER_USER, "enabled"):
		if not frappe.db.exists("Has Role", {"parent": VERIFIER_USER, "parenttype": "User", "role": rv.ROLE}):
			frappe.get_doc("User", VERIFIER_USER).add_roles(rv.ROLE)


def execute():
	frappe.reload_doc("madhav", "doctype", "raw_material_check_item_group")
	create_custom_fields(CUSTOM_FIELDS, update=True)
	ensure_role()
	ensure_read_access()
	ensure_default_groups()
	ensure_verifier()
