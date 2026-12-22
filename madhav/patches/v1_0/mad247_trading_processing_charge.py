"""MAD-247 (team, 22 Dec 2026): processing charges of the trading suppliers, and a Purchase Receipt
row's rate made from a Blanket Order. See madhav/madhav/utils/blanket_receipt.py.

* Purchase Receipt Item: the row's Blanket Order and the two parts of its rate (kept in fixtures too);
* the master Trading Processing Charge filled with the team's table of 22 Dec, 23 rows. A supplier
  that already has a row is left alone, so running it again changes nothing.

Suppliers were looked up on live on 23 Dec 2026. Three are called Neelkanth: only Neelkanth
Multimetals has ever supplied angles or channels (Neelkanth Rolling Mills: flats and rounds,
Neelkanth Structures: nothing). A supplier whose record is missing, disabled or has another name is
left out and named.

Valid from 1 Nov 2026: of the 916 rates of November-December trading receipts the table covers,
861 are the ingot rate on their order + this charge; before October the orders were priced
another way."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

DOCTYPE = "Trading Processing Charge"
VALID_FROM = "2026-11-01"

# vendor in the team's table: (Supplier, its name on live, freight term)
SUPPLIERS = {
	"JB ROLLING": ("RAW00110", "J B ROLLING MILLS LTD", "FOR"),
	"MODERN": ("RAW00057", "Modern Concast", "EX"),
	"NEELKANTH": ("RAW00058", "Neelkanth Multimetals", "EX"),
	"ECO": ("RAW00127", "Eco Special Plates & Flats Private Limited", "EX"),
	"DASMESH": ("RAW00042", "Dasmesh Castings Pvt.Ltd.", "EX"),
}

# vendor, grade, section, sizes, what is added to the ingot rate (as the team wrote it)
TABLE = [
	("JB ROLLING", "E250A", "Angle", "40 TO 90", "5300"),
	("JB ROLLING", "E350A", "Angle", "40 TO 90", "5300 + 4950"),
	("JB ROLLING", "E250A", "Angle", "100", "5500"),
	("JB ROLLING", "E350A", "Angle", "100", "5500 + 4950"),
	("JB ROLLING", "E250A", "Angle", "110", "5700"),
	("JB ROLLING", "E350A", "Angle", "110", "5700 + 4950"),
	("JB ROLLING", "E250A", "Angle", "45X30", "5300 + 1500"),
	("JB ROLLING", "E350A", "Angle", "45X30", "5300 + 1500 + 4950"),
	("MODERN", "E250A", "Angle", "40X5, 45 TO 65", "5300"),
	("MODERN", "E350A", "Angle", "40X5, 45 TO 65", "5300 + 4500"),
	("MODERN", "E250A", "Angle", "35X4, 35X5", "5300 + 1000"),
	("MODERN", "E350A", "Angle", "35X4, 35X5", "5300 + 1000 + 4500"),
	("MODERN", "E250A", "Angle", "40X4, 50X3", "5300 + 800"),
	("MODERN", "E350A", "Angle", "40X4, 50X3", "5300 + 800 + 4500"),
	("NEELKANTH", "E250A", "Angle", "45 TO 75", "5000"),
	("NEELKANTH", "E350A", "Angle", "45 TO 75", "5000 + 4500"),
	("NEELKANTH", "E250A", "Channel", "75, 100", "5500"),
	("NEELKANTH", "E350A", "Channel", "75, 100", "5500 + 4500"),
	("NEELKANTH", "MS COPPER", "Channel", "75, 100", "5500 + 6500"),
	("ECO", "E250A", "Angle", "45 TO 50", "4700"),
	("ECO", "E250A", "Channel", "75, 100", "5200"),
	# As the team wrote it. The receipts of December paid 10,700 (5200 + 5500): asked.
	("ECO", "MS COPPER", "Channel", "75, 100", "5500"),
	("DASMESH", "E250A", "Channel", "75, 100", "5500"),
]


def _field(fieldname, label, fieldtype, after, **extra):
	return {
		"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "insert_after": after,
		"read_only": 1, "print_hide": 1, "module": "Madhav", **extra,
	}


CUSTOM_FIELDS = {
	"Purchase Receipt Item": [
		_field(
			"madhav_blanket_section", "Rate from Blanket Order", "Section Break", "is_free_item",
			depends_on="eval:doc.madhav_blanket_order", read_only=0,
		),
		_field(
			"madhav_blanket_order", "Blanket Order", "Link", "madhav_blanket_section",
			options="Blanket Order", search_index=1,
			description="Chosen with Get Items From > Blanket Order.",
		),
		_field("madhav_blanket_order_item", "Blanket Order Item", "Data", "madhav_blanket_order", hidden=1),
		_field(
			"madhav_ingot_rate", "Ingot Rate per Tonne", "Currency", "madhav_blanket_order_item",
			options="currency",
		),
		_field(
			"madhav_processing_charge", "Processing Charge per Tonne", "Currency", "madhav_ingot_rate",
			options="currency",
		),
		_field("madhav_blanket_column", "", "Column Break", "madhav_processing_charge", read_only=0),
		_field("madhav_rate_note", "How the Rate Was Made", "Small Text", "madhav_blanket_column"),
		_field("madhav_rate_basis", "Rate Basis", "Small Text", "madhav_rate_note", hidden=1),
	]
}


def execute():
	frappe.reload_doc("madhav", "doctype", "trading_processing_charge")
	create_custom_fields(CUSTOM_FIELDS, update=True)
	return fill_table()


def fill_table():
	"""Add the team's rows. Returns (rows added, vendors left out)."""
	added, left_out, vendors = [], [], []
	for vendor, (supplier, name, _freight) in SUPPLIERS.items():
		record = frappe.db.get_value("Supplier", supplier, ["supplier_name", "disabled"], as_dict=True)
		if not record or record.disabled or (record.supplier_name or "").strip().lower() != name.lower():
			left_out.append(vendor)
			print(f"MAD-247: {vendor}: Supplier {supplier} ({name}) not found or disabled, its charges are left out")
		elif not frappe.db.exists(DOCTYPE, {"supplier": supplier}):
			vendors.append(vendor)
	for vendor, grade, section, sizes, parts in TABLE:
		if vendor not in vendors:
			continue
		supplier, _name, freight_term = SUPPLIERS[vendor]
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE, "supplier": supplier, "grade": grade, "section": section, "sizes": sizes,
				"charge": sum(int(p) for p in parts.split("+")), "charge_details": parts,
				"freight_term": freight_term, "valid_from": VALID_FROM,
			}
		)
		doc.flags.ignore_permissions = True
		added.append(doc.insert().name)
	return added, left_out
