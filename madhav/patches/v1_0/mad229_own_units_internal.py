# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-229: set Madhav's own units up as ERPNext's internal customer and supplier.

See ``madhav.madhav.utils.own_units``. ERPNext allows one internal customer per
company (a unique key in the database) and one internal supplier; India
Compliance takes each GSTIN from the document's address. So the units become
one customer and one supplier, with an address for each GSTIN:

* customer STP00578 (was "Madhav Udyog Pvt. Ltd. (Unit-3)", 270 invoices since
  October) is the internal customer, named "Madhav Udyog Pvt. Ltd." (the legal
  name of both registrations: it prints on the tax invoice and e-invoice). It
  keeps its Unit 3 addresses (03AACCM7698B2ZH) and gets Unit 1's customer
  addresses (03AACCM7698B1ZI) from STP00231;
* supplier RAW00066 ("Madhav Udyog Pvt Ltd", 265 purchase invoices since
  October) is the internal supplier. It keeps its Unit 1 / Rolling / Unit 2
  addresses (03AACCM7698B1ZI) and gets Unit 3's supplier addresses
  (03AACCM7698B2ZH) from GEN00329;
* STP00231 and GEN00329 are not changed: they keep their balances and older
  documents; from the start date new documents go to STP00578 / RAW00066.

Also:

* Accounts Settings "Own units: internal transfers from"
  (``madhav_own_units_internal_from``), set to the day the patch runs when
  empty: documents dated before it stay sales and purchases;
* the company's Unrealized Profit / Loss account is kept (INTERUNIT - MUPL on
  live), or set: INTERUNIT - MUPL if it exists, else a new
  "Own Unit Transfers - MUPL" under Current Liabilities;
* Stock Settings "Allow Internal Transfers at Arm's Length Price" is ticked, so
  the GST invoice keeps the transfer price the team types (the stock still
  moves at cost);
* the Purchase Invoice Repack Item / Repack Warehouse fields (and their
  "mandatory" rule) are hidden on transfers inside the company: they were made
  for purchases from another company's internal supplier and would block every
  Internal Purchase Invoice. Never used on live.

A party, address or account is touched only when it exists (and a party only
when it is enabled, belongs to Madhav Udyog and has the GSTIN listed), and no
other internal customer / supplier of the company exists. Running it again
changes nothing.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import cint, nowdate

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
DATE_FIELD = "madhav_own_units_internal_from"

# (doctype, internal party, its GSTIN, new name or None, party whose addresses it also gets, their GSTIN)
UNITS = (
	("Customer", "STP00578", "03AACCM7698B2ZH", "Madhav Udyog Pvt. Ltd.", "STP00231", "03AACCM7698B1ZI"),
	("Supplier", "RAW00066", "03AACCM7698B1ZI", None, "GEN00329", "03AACCM7698B2ZH"),
)
OLD_CUSTOMER_NAME = "Madhav Udyog Pvt. Ltd. (Unit-3)"
UNREALIZED = "INTERUNIT - MUPL"
NEW_ACCOUNT_NAME = "Own Unit Transfers"

REPACK_FIELDS = ("Purchase Invoice-repack_item", "Purchase Invoice-repack_warehouse")
REPACK_CONDITION = "eval:doc.internal_supplier && doc.represents_company != doc.company"


def execute():
	"""Only adds the date field (empty = off). Harsh, 20 Dec: the set-up waits for the team's CA,
	the start date and the item codes, so a deploy must not switch it on. When they agree, run
	``switch_on()`` from the bench console (bench --site <site> execute
	madhav.patches.v1_0.mad229_own_units_internal.switch_on)."""
	add_date_field()


def switch_on(start_date=None):
	"""The full MAD-229 set-up (as this patch did on demo on 18 Dec)."""
	if not frappe.db.exists("Company", COMPANY):
		return
	set_up(COMPANY)
	frappe.clear_cache(doctype="Purchase Invoice")
	if not frappe.db.sql(
		"select value from `tabSingles` where doctype = 'Accounts Settings' and field = %s and ifnull(value, '') != ''",
		DATE_FIELD,
	):
		frappe.db.set_single_value("Accounts Settings", DATE_FIELD, start_date or nowdate())
	frappe.db.commit()


def add_date_field():
	create_custom_fields(
		{
			"Accounts Settings": [
				{
					"fieldname": DATE_FIELD,
					"label": "Own units: internal transfers from",
					"fieldtype": "Date",
					"insert_after": "maintain_same_internal_transaction_rate",
					"description": (
						"Madhav (MAD-229): from this posting date, invoices and delivery notes between "
						"our own units (the company's internal customer and supplier, one address per "
						"GSTIN) are internal transfers: GST invoice and e-way bill as before, no sale and no "
						"purchase booked, the stock moves at cost to the receiving unit's warehouse. "
						"Documents dated before it, and their returns, stay as they were. Empty = off."
					),
					"module": "Madhav",
				}
			]
		},
		update=True,
	)


def set_up(company):
	"""Everything but the custom field and the date (the tests run this inside a rollback)."""
	for doctype, name, gstin, new_name, other, other_gstin in UNITS:
		if mark_internal(doctype, name, gstin, company):
			if new_name and frappe.db.get_value(doctype, name, "customer_name") == OLD_CUSTOMER_NAME:
				frappe.db.set_value(doctype, name, "customer_name", new_name, update_modified=False)
			link_addresses(other, other_gstin, doctype, name)
	ensure_unrealized_account(company)
	frappe.db.set_single_value("Stock Settings", "allow_internal_transfer_at_arms_length_price", 1)
	for name in REPACK_FIELDS:
		if frappe.db.exists("Custom Field", name):
			frappe.db.set_value(
				"Custom Field",
				name,
				{"depends_on": REPACK_CONDITION, "mandatory_depends_on": REPACK_CONDITION},
			)


def mark_internal(doctype, name, gstin, company):
	flag = "is_internal_customer" if doctype == "Customer" else "is_internal_supplier"
	name_field = "customer_name" if doctype == "Customer" else "supplier_name"
	values = frappe.db.get_value(doctype, name, [name_field, "gstin", "disabled"], as_dict=True)
	if not values or cint(values.disabled):
		return False
	if (values.gstin or "").strip() != gstin or "MADHAV UDYOG" not in (values.get(name_field) or "").upper():
		return False

	existing = frappe.db.get_value(doctype, {flag: 1, "represents_company": company, "name": ("!=", name)}, "name")
	if existing:
		return False  # ERPNext allows one internal party per company
	frappe.db.set_value(doctype, name, {flag: 1, "represents_company": company}, update_modified=False)
	if not frappe.db.exists(
		"Allowed To Transact With", {"parenttype": doctype, "parent": name, "company": company}
	):
		idx = frappe.db.sql(
			"select ifnull(max(idx), 0) from `tabAllowed To Transact With` where parenttype = %s and parent = %s",
			(doctype, name),
		)[0][0]
		frappe.get_doc(
			{
				"doctype": "Allowed To Transact With",
				"parenttype": doctype,
				"parentfield": "companies",
				"parent": name,
				"idx": int(idx) + 1,
				"company": company,
			}
		).db_insert()
	return True


def link_addresses(from_party, gstin, doctype, to_party):
	"""Link the enabled addresses of ``from_party`` with ``gstin`` to ``to_party`` too (a Dynamic
	Link row only: the address itself is not saved again)."""
	if not frappe.db.exists(doctype, from_party):
		return
	addresses = frappe.db.sql_list(
		"""select a.name from `tabAddress` a
		join `tabDynamic Link` dl on dl.parent = a.name and dl.parenttype = 'Address'
			and dl.link_doctype = %s and dl.link_name = %s
		where a.gstin = %s and ifnull(a.disabled, 0) = 0""",
		(doctype, from_party, gstin),
	)
	for address in addresses:
		if frappe.db.exists(
			"Dynamic Link",
			{"parenttype": "Address", "parent": address, "link_doctype": doctype, "link_name": to_party},
		):
			continue
		idx = frappe.db.sql(
			"select ifnull(max(idx), 0) from `tabDynamic Link` where parenttype = 'Address' and parent = %s",
			address,
		)[0][0]
		frappe.get_doc(
			{
				"doctype": "Dynamic Link",
				"parenttype": "Address",
				"parentfield": "links",
				"parent": address,
				"idx": int(idx) + 1,
				"link_doctype": doctype,
				"link_name": to_party,
			}
		).db_insert()


def ensure_unrealized_account(company):
	if frappe.db.get_value("Company", company, "unrealized_profit_loss_account"):
		return
	account = UNREALIZED if frappe.db.exists("Account", {"name": UNREALIZED, "company": company}) else None
	if not account:
		abbr = frappe.db.get_value("Company", company, "abbr")
		account = f"{NEW_ACCOUNT_NAME} - {abbr}"
		if not frappe.db.exists("Account", account):
			parent = frappe.db.get_value(
				"Account",
				{"company": company, "account_name": "Current Liabilities", "is_group": 1},
				"name",
			)
			if not parent:
				return
			frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": NEW_ACCOUNT_NAME,
					"parent_account": parent,
					"company": company,
					"is_group": 0,
					"root_type": "Liability",
				}
			).insert(ignore_permissions=True)
	frappe.db.set_value("Company", company, "unrealized_profit_loss_account", account)
