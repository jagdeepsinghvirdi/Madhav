import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	"""Blanket Order.madhav_status: Open / On Hold / Closed (team item 8, 16 Dec 2026).

	ERPNext 15's Blanket Order has no status. Set from the form's Status menu
	(madhav.madhav.utils.blanket_order.set_blanket_order_status). Kept in fixtures too
	(fixtures are synced after the patches, so the field is made here first). Existing
	orders are Open."""
	create_custom_fields(custom_fields(), update=True)
	frappe.db.sql(
		"update `tabBlanket Order` set madhav_status = 'Open' where ifnull(madhav_status, '') = ''"
	)


def custom_fields():
	return {
		"Blanket Order": [
			{
				"fieldname": "madhav_status",
				"label": "Status",
				"fieldtype": "Select",
				"options": "Open\nOn Hold\nClosed",
				"default": "Open",
				"insert_after": "blanket_order_type",
				"read_only": 1,
				"allow_on_submit": 1,
				"no_copy": 1,
				"in_list_view": 1,
				"in_standard_filter": 1,
				"print_hide": 1,
				"description": (
					"Set from Status > Hold / Close / Re-open on a submitted order. An order "
					"On Hold or Closed is not offered on Purchase or Sales Orders."
				),
				"module": "Madhav",
			}
		]
	}
