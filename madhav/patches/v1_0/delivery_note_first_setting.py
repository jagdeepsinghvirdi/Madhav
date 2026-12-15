from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	"""Ensure Selling Settings.madhav_dn_first_from (Delivery Note first from) exists.

	MAD-216 / MAD-158 (team answer, 15 Dec 2026): from 21 Dec 2026 every sales invoice is made
	from a Delivery Note. Empty = off; the date is set in Selling Settings, not here. Kept in
	fixtures too."""
	create_custom_fields(
		{
			"Selling Settings": [
				{
					"fieldname": "madhav_dn_first_from",
					"label": "Delivery Note first from",
					"fieldtype": "Date",
					"insert_after": "dn_required",
					"description": (
						"Madhav (MAD-216): from this posting date, every Sales Invoice of MADHAV UDYOG "
						"PRIVATE LIMITED takes its stock items from a Delivery Note (Delivery Note > "
						"Create > Sales Invoice), unless Update Stock is ticked (scrap). Returns, credit "
						"and debit notes are left alone. Empty = off."
					),
					"module": "Madhav",
				}
			]
		},
		update=True,
	)
