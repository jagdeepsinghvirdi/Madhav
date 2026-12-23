"""MAD-254 (team, 21 Dec 2026): production planned on Advance Madhav Stelco's orders is extra
stock. Its Finish Work Order puts it in For Mill (EXTRA) as free stock: no reservation for the
order, no Quality Inspection. See madhav/madhav/utils/extra_production.py.

Fixtures are synced after the patches, so the Manufacturing Settings fields are made here first
(same definitions as in fixtures/custom_field.json). Then "Extra Production Customer" is set to
Advance Madhav Stelco (STP00617) when it is empty and that customer is on the site.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from madhav.madhav.utils.extra_production import (
	CUSTOMER_FIELD,
	DEFAULT_CUSTOMER,
	DEFAULT_CUSTOMER_NAME,
	SECTION_FIELD,
	SETTINGS,
	extra_production_customer,
)


def execute():
	create_custom_fields(custom_fields(), update=True)
	set_default_customer()


def custom_fields():
	return {
		SETTINGS: [
			{
				"fieldname": SECTION_FIELD,
				"label": "Extra Production (For Mill)",
				"fieldtype": "Section Break",
				"collapsible": 1,
				"insert_after": "madhav_scrap_sale_rate_items",
				"module": "Madhav",
			},
			{
				"fieldname": CUSTOMER_FIELD,
				"label": "Extra Production Customer",
				"fieldtype": "Link",
				"options": "Customer",
				"insert_after": SECTION_FIELD,
				"description": (
					"Production planned on this customer's Sales Orders is extra stock (MAD-254): the "
					"Finish Work Order puts it in For Mill (EXTRA) as free stock, with no reservation "
					"for the order and no Quality Inspection. Empty: off."
				),
				"module": "Madhav",
			},
		]
	}


def set_default_customer():
	if extra_production_customer():
		return None
	name = frappe.db.get_value("Customer", DEFAULT_CUSTOMER, "customer_name")
	if name != DEFAULT_CUSTOMER_NAME:
		print(f"mad254_extra_production_customer: {DEFAULT_CUSTOMER} ({DEFAULT_CUSTOMER_NAME}) not on this site, left empty")
		return None
	frappe.db.set_single_value(SETTINGS, CUSTOMER_FIELD, DEFAULT_CUSTOMER)
	return DEFAULT_CUSTOMER
