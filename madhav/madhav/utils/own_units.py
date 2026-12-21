# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-229: goods between Madhav's own units are internal transfers, not sales.

Madhav Udyog Pvt Ltd is one company with two GST registrations in Punjab: Unit 1,
Unit 2 and Rolling Division on 03AACCM7698B1ZI, Unit 3 and its godowns on
03AACCM7698B2ZH. Goods from one registration to the other need a GST tax
invoice and an e-way bill. Until now Unit 3 invoiced customer STP00231 (Unit 1)
and Rolling invoiced STP00578 (Unit-3); the other side booked a purchase from
supplier GEN00329 (Unit-3) or RAW00066 (Unit 1). ERPNext booked each one as a
sale and a purchase: about Rs 187 crore since April.

ERPNext's own way is the internal customer / supplier: a party whose
"Represents Company" is the company itself. An invoice or delivery note to it
books no income and no debtor, only the GST (against the company's Unrealized
Profit / Loss account, INTERUNIT - MUPL); its stock moves at cost to the
Target Warehouse. The receiving unit makes its Purchase Invoice from it with
one click (Sales Invoice > Create > Internal Purchase Invoice): GST input
against the same account, no creditor and no expense.

ERPNext allows ONE internal customer per company (a unique key in the
database) and one internal supplier; India Compliance takes each GSTIN from
the address. So the units are one customer (STP00578, "Madhav Udyog Pvt.
Ltd.") and one supplier (RAW00066, "Madhav Udyog Pvt Ltd"), each with an
address per GSTIN: the billing address picks the unit. That is why the team's
April try failed: STP00231 and STP00578 could not both be internal, so they
were marked by turns, and the purchase side was never internal (see the
patch ``mad229_own_units_internal``).

What this module adds:

* **A start date** (Accounts Settings "Own units: internal transfers from",
  ``madhav_own_units_internal_from``). Before it, or when it is empty,
  documents of the internal parties are sales and purchases as before. A
  document follows the one it comes from: a return its invoice, an invoice its
  Delivery Notes, a purchase the unit's invoice. Nothing dated before the
  start changes, and a return of an old sale stays a sale.
* **Challans stay as they are.** TRF / DCO / DC / DCI Delivery Notes (not
  invoiced, Closed on Submit, MAD-159) are not made internal: their route is
  MAD-228's Material Transfer.
* **The goods move.** An internal Delivery Note, or an internal invoice with
  Update Stock, needs a Target Warehouse at the receiving unit (the header's
  "Set Target Warehouse" fills empty rows), at the GSTIN it is billed to. An
  internal invoice of stock items comes from a Delivery Note or uses Update
  Stock.
* **The old unit parties are not used for new documents.** From the start
  date, a sale billed to one of our own GSTINs must go to the internal
  customer, and a purchase from one of our own GSTINs must be made from the
  unit's invoice. A document that follows one from before the start (a return,
  an invoice of an old note, a purchase for an old invoice) is left alone.
* **The one-click Purchase Invoice** gets the receiving unit's address and
  GSTIN from the Target Warehouse, the sending unit's address from the
  invoice's GSTIN, Supplier Invoice No / Date from the invoice, and the unit's
  cost center. When the invoice already moved the stock into the receiving
  unit's warehouse, the Purchase Invoice does not move it again (Update Stock
  off); only through a Transit warehouse does it.
"""

import frappe
from frappe import _
from frappe.utils import cint, formatdate, get_link_to_form, getdate, nowdate

DATE_FIELD = "madhav_own_units_internal_from"  # Accounts Settings

# doctype -> (party field, party doctype, flag field, counterpart GSTIN field)
PARTY = {
	"Sales Invoice": ("customer", "Customer", "is_internal_customer", "billing_address_gstin"),
	"Delivery Note": ("customer", "Customer", "is_internal_customer", "billing_address_gstin"),
	"Purchase Invoice": ("supplier", "Supplier", "is_internal_supplier", "supplier_gstin"),
	"Purchase Receipt": ("supplier", "Supplier", "is_internal_supplier", "supplier_gstin"),
}

TITLE = "Own unit transfer"


# ----------------------------------------------------------------------
# The start date and the parties
# ----------------------------------------------------------------------


def internal_from():
	"""The date from which own-unit documents are internal transfers, or None (off)."""
	# Raw value: get_single_value casts an empty Date to 0001-01-01.
	value = frappe.db.sql(
		"select value from `tabSingles` where doctype = 'Accounts Settings' and field = %s", DATE_FIELD
	)
	value = value[0][0] if value else None
	return getdate(value) if value else None


def is_own_unit(party_type, party, company):
	"""Is the party the company's internal customer / supplier (representing the company)?"""
	if not (party and company):
		return False
	flag = "is_internal_customer" if party_type == "Customer" else "is_internal_supplier"
	values = frappe.db.get_value(party_type, party, [flag, "represents_company"], as_dict=True)
	return bool(values and cint(values.get(flag)) and values.represents_company == company)


def internal_party(party_type, company):
	"""The company's (enabled) internal customer / supplier, or None."""
	flag = "is_internal_customer" if party_type == "Customer" else "is_internal_supplier"
	return frappe.db.get_value(party_type, {flag: 1, "represents_company": company, "disabled": 0}, "name")


def _flag_of(doctype, name):
	flag = PARTY[doctype][2]
	return cint(frappe.db.get_value(doctype, name, flag)) if name else 0


def _active(doc):
	start = internal_from()
	return bool(start and getdate(doc.get("posting_date") or nowdate()) >= start)


def _is_challan(doc):
	if doc.doctype != "Delivery Note":
		return False
	from madhav.madhav.utils.close_challans import is_not_invoiced_challan

	return is_not_invoiced_challan(doc.get("name") if not doc.is_new() else doc.get("naming_series"))


def _own_gstin(gstin, company):
	"""Is the GSTIN one of the company's own registrations (same PAN)?"""
	gstin = (gstin or "").strip().upper()
	pan = (frappe.get_cached_value("Company", company, "pan") or "").strip().upper()
	return bool(pan and len(gstin) == 15 and gstin[2:12] == pan)


# ----------------------------------------------------------------------
# before_validate: is this document an internal transfer?
# ----------------------------------------------------------------------


def set_internal_transfer(doc, method=None):
	"""Sales Invoice, Delivery Note, Purchase Invoice, Purchase Receipt: before_validate.

	For the company's internal party, decide whether this document is an internal transfer (from
	the start date, following the document it comes from) and set its flag; then check the goods
	move to the receiving unit. For another party billed at one of our own GSTINs, from the start
	date, point to the internal party."""
	if doc.doctype not in PARTY or cint(doc.docstatus) == 2 or not doc.get("company"):
		return
	party_field, party_type, flag, _gstin_field = PARTY[doc.doctype]
	party = doc.get(party_field)
	if not party:
		return

	if not is_own_unit(party_type, party, doc.company):
		_refuse_old_unit_party(doc)
		return

	internal = _is_internal(doc)
	doc.set(flag, 1 if internal else 0)
	if not internal:
		return
	doc.represents_company = doc.company

	if doc.doctype == "Delivery Note" or (doc.doctype == "Sales Invoice" and cint(doc.get("update_stock"))):
		_check_target_warehouses(doc)
	elif doc.doctype == "Sales Invoice":
		_check_goods_move(doc)


def _is_internal(doc):
	if not _active(doc):
		return False

	# A return follows the document it returns.
	if cint(doc.get("is_return")):
		if doc.get("return_against"):
			return bool(_flag_of(doc.doctype, doc.return_against))
		return True

	if doc.doctype == "Delivery Note":
		return not _is_challan(doc)
	if doc.doctype == "Sales Invoice":
		return _invoice_follows_its_notes(doc)
	if doc.doctype == "Purchase Invoice":
		return _purchase_invoice_is_internal(doc)
	return _purchase_receipt_is_internal(doc)


def _invoice_follows_its_notes(doc):
	"""An invoice made from Delivery Notes is internal when its notes are. Notes of both kinds
	(sales from before the start date, transfers after it) can't share one invoice."""
	notes = {d.delivery_note for d in doc.get("items") or [] if d.get("delivery_note")}
	if not notes:
		return True
	flags = {note: _flag_of("Delivery Note", note) for note in sorted(notes)}
	if len(set(flags.values())) > 1:
		frappe.throw(
			_(
				"Delivery Notes {0} are sales (made before {1} or challans) and {2} are transfers "
				"between our own units. Please invoice them on separate invoices."
			).format(
				", ".join(n for n, f in flags.items() if not f),
				formatdate(internal_from()),
				", ".join(n for n, f in flags.items() if f),
			),
			title=_(TITLE),
		)
	return bool(set(flags.values()).pop())


def _named_document(doctype, name, company):
	"""A submitted document of the company named in a free-text field (Supplier Invoice No)."""
	name = (name or "").strip()
	if not name:
		return None
	flag = PARTY[doctype][2]
	return frappe.db.get_value(
		doctype, {"name": name, "docstatus": 1, "company": company}, ["name", flag], as_dict=True
	)


def _purchase_invoice_is_internal(doc):
	if doc.get("inter_company_invoice_reference"):
		return True
	receipts = {d.purchase_receipt for d in doc.get("items") or [] if d.get("purchase_receipt")}
	if receipts:
		return any(_flag_of("Purchase Receipt", pr) for pr in receipts)
	sales_invoice = _named_document("Sales Invoice", doc.get("bill_no"), doc.company)
	if sales_invoice and not cint(sales_invoice.is_internal_customer):
		return False  # the unit's invoice was a sale (before the start date): this stays a purchase
	_refuse_typed_purchase(doc, sales_invoice)


def _purchase_receipt_is_internal(doc):
	note = doc.get("inter_company_reference")
	if note:
		targets = frappe.get_all(
			"Delivery Note Item", {"parent": note, "target_warehouse": ["is", "set"]}, pluck="target_warehouse"
		)
		if _all_transit(targets):
			return True  # the goods wait in a Transit warehouse: this receipt brings them in
		frappe.throw(
			_(
				"Delivery Note {0} already put the goods in {1}: no Purchase Receipt is needed. Book the "
				"GST from its Sales Invoice: <b>Create &gt; Internal Purchase Invoice</b>."
			).format(get_link_to_form("Delivery Note", note), ", ".join(sorted(set(targets)))),
			title=_(TITLE),
		)
	for doctype in ("Delivery Note", "Sales Invoice"):
		found = _named_document(doctype, doc.get("supplier_delivery_note"), doc.company)
		if found and not cint(found.get(PARTY[doctype][2])):
			return False  # a sale from before the start date: this stays a purchase
	frappe.throw(
		_(
			"{0} is our own unit. From {1} its goods arrive with its Delivery Note or invoice, which "
			"puts them in your warehouse: no Purchase Receipt is needed. Book the GST from the unit's "
			"Sales Invoice: <b>Create &gt; Internal Purchase Invoice</b>."
		).format(frappe.bold(doc.supplier), formatdate(internal_from())),
		title=_(TITLE),
	)


def _refuse_typed_purchase(doc, sales_invoice=None):
	frappe.throw(
		_(
			"{0} is our own unit. From {1} its goods come on an internal transfer: make this purchase "
			"from the unit's Sales Invoice{2}: open it, then <b>Create &gt; Internal Purchase Invoice</b>. "
			"A purchase typed by hand books stock and a creditor that the sending unit never booked."
		).format(
			frappe.bold(doc.supplier),
			formatdate(internal_from()),
			" " + get_link_to_form("Sales Invoice", sales_invoice.name) if sales_invoice else "",
		),
		title=_(TITLE),
	)


# ----------------------------------------------------------------------
# The old unit parties (STP00231, GEN00329, ...) from the start date
# ----------------------------------------------------------------------


def _follows_older_document(doc):
	"""Does the document follow one made before the start date (or a challan)?"""
	if cint(doc.get("is_return")) and doc.get("return_against"):
		return True
	if _is_challan(doc):
		return True
	if doc.doctype == "Sales Invoice":
		return any(d.get("delivery_note") for d in doc.get("items") or [])
	if doc.doctype == "Purchase Invoice":
		if any(d.get("purchase_receipt") for d in doc.get("items") or []):
			return True
		found = _named_document("Sales Invoice", doc.get("bill_no"), doc.company)
		return bool(found and not cint(found.is_internal_customer))
	if doc.doctype == "Purchase Receipt":
		for doctype in ("Delivery Note", "Sales Invoice"):
			found = _named_document(doctype, doc.get("supplier_delivery_note"), doc.company)
			if found and not cint(found.get(PARTY[doctype][2])):
				return True
	return False


def _refuse_old_unit_party(doc):
	"""From the start date, a document billed to / from one of our own GSTINs goes through the
	company's internal party."""
	_party_field, party_type, _flag, gstin_field = PARTY[doc.doctype]
	if not _active(doc) or not _own_gstin(doc.get(gstin_field), doc.company):
		return
	internal = internal_party(party_type, doc.company)
	if not internal or _follows_older_document(doc):
		return
	if party_type == "Customer":
		message = _(
			"GSTIN {0} is our own unit. From {1} goods to our own units go to customer {2} with the "
			"receiving unit's billing address: no sale is booked, only the GST, and the stock moves at "
			"cost to the Target Warehouse. {3} stays for older documents."
		).format(
			doc.get(gstin_field),
			formatdate(internal_from()),
			get_link_to_form("Customer", internal),
			frappe.bold(doc.customer),
		)
	elif doc.doctype == "Purchase Invoice":
		_refuse_typed_purchase(doc, _named_document("Sales Invoice", doc.get("bill_no"), doc.company))
		return
	else:
		message = _(
			"GSTIN {0} is our own unit. From {1} its goods arrive with its Delivery Note or invoice: "
			"no Purchase Receipt is needed. Book the GST from the unit's Sales Invoice: "
			"<b>Create &gt; Internal Purchase Invoice</b>."
		).format(doc.get(gstin_field), formatdate(internal_from()))
	frappe.throw(message, title=_(TITLE))


# ----------------------------------------------------------------------
# The goods move to the receiving unit
# ----------------------------------------------------------------------


def _check_target_warehouses(doc):
	from madhav.madhav.utils.own_transfer import place_of

	header = doc.get("set_target_warehouse")
	original_field = "sales_invoice_item" if doc.doctype == "Sales Invoice" else "dn_detail"
	missing = []
	for row in doc.get("items") or []:
		if not row.get("item_code"):
			continue
		if not row.get("target_warehouse") and cint(doc.get("is_return")) and row.get(original_field):
			# A return takes the goods back from where its invoice / note put them (ERPNext's
			# invoice return leaves the Target Warehouse empty).
			row.target_warehouse = frappe.db.get_value(
				doc.doctype + " Item", row.get(original_field), "target_warehouse"
			)
		if not row.get("target_warehouse") and header:
			row.target_warehouse = header
		if not row.get("target_warehouse"):
			missing.append(row)
	if missing:
		frappe.throw(
			_(
				"{0} is our own unit, so the goods move to its warehouse at cost (no sale is booked). "
				"Fill <b>Target Warehouse</b> (the warehouse at the receiving unit) for row {1}, or "
				"<b>Set Target Warehouse</b> at the top."
			).format(frappe.bold(doc.customer), ", ".join(str(r.idx) for r in missing)),
			title=_(TITLE),
		)

	# The receiving warehouse is at the GSTIN the document is billed to.
	billed_to = (doc.get("billing_address_gstin") or "").strip()
	if not billed_to or cint(doc.get("is_return")):
		return
	for row in doc.get("items") or []:
		place = place_of(row.get("target_warehouse"))
		if place and place.gstin and place.gstin != billed_to:
			frappe.throw(
				_(
					"Row {0}: Target Warehouse {1} is at GSTIN {2}, but this {3} is billed to GSTIN {4}. "
					"Pick the billing address of the receiving unit, or a warehouse there."
				).format(
					row.idx, frappe.bold(row.target_warehouse), place.gstin, _(doc.doctype), billed_to
				),
				title=_(TITLE),
			)


def _check_goods_move(doc):
	"""An internal invoice without Update Stock moves no stock itself: its stock rows come from a
	Delivery Note."""
	if cint(doc.get("is_return")) or cint(doc.get("is_debit_note")):
		return
	rows = [d for d in doc.get("items") or [] if d.get("item_code") and not d.get("delivery_note")]
	if not rows:
		return
	stock = set(
		frappe.get_all(
			"Item", {"name": ["in", list({d.item_code for d in rows})], "is_stock_item": 1}, pluck="name"
		)
	)
	rows = [d for d in rows if d.item_code in stock]
	if not rows:
		return
	frappe.throw(
		_(
			"{0} is our own unit, so this invoice moves the goods to its warehouse. Make it from the "
			"Delivery Note (Delivery Note &gt; Create &gt; Sales Invoice), or tick <b>Update Stock</b> "
			"and fill Target Warehouse. Rows without a Delivery Note: {1}."
		).format(frappe.bold(doc.customer), ", ".join(str(d.idx) for d in rows)),
		title=_(TITLE),
	)


# ----------------------------------------------------------------------
# Sales Invoice > Create > Internal Purchase Invoice
# ----------------------------------------------------------------------


@frappe.whitelist()
def make_inter_company_purchase_invoice(source_name, target_doc=None):
	"""ERPNext's mapper, then, for a transfer between our own units: the receiving unit's
	address and GSTIN, the sending unit's address, the Supplier Invoice No / Date, the unit's cost
	center, and Update Stock only when the goods still have to leave a Transit warehouse."""
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import (
		make_inter_company_transaction,
		update_address,
		update_taxes,
	)

	pi = make_inter_company_transaction("Sales Invoice", source_name, target_doc)
	si = frappe.get_doc("Sales Invoice", source_name)
	if not si.is_internal_transfer():
		return pi

	pi.bill_no = pi.get("bill_no") or si.name
	pi.bill_date = pi.get("bill_date") or si.posting_date

	targets = _target_warehouses(si)
	if cint(pi.get("update_stock")) and not _all_transit(targets):
		# The invoice already put the goods in the receiving unit's warehouse.
		pi.update_stock = 0
		pi.set_from_warehouse = None
		for row in pi.items:
			row.from_warehouse = None

	address = _receiving_address(si, targets)
	if address:
		update_address(pi, "billing_address", "billing_address_display", address)
		update_address(pi, "shipping_address", "shipping_address_display", address)
	supplier_address = _supplier_address(pi.supplier, si.company_gstin, si.company_address)
	if supplier_address:
		update_address(pi, "supplier_address", "address_display", supplier_address)
	if address or supplier_address:
		update_taxes(
			pi,
			party=pi.supplier,
			party_type="Supplier",
			company=pi.company,
			doctype=pi.doctype,
			party_address=pi.supplier_address,
			company_address=pi.shipping_address,
		)

	cost_center = _cost_center_of(targets)
	if cost_center:
		_set_receiving_unit(pi, cost_center)
	pi.run_method("set_missing_values")
	pi.run_method("calculate_taxes_and_totals")
	return pi


def _set_receiving_unit(pi, cost_center):
	"""Cost center, branch and naming series of the receiving unit: the ones its purchase
	invoices use most (Unit 3: MUP/, Fabrication/Galvanization; Rolling: RDP/, Rolling Division).
	The site's series rules check them on Save."""
	pi.cost_center = cost_center
	usual = frappe.db.sql(
		"""select naming_series, branch from `tabPurchase Invoice`
		where docstatus = 1 and company = %s and cost_center = %s and is_return = 0
			and ifnull(naming_series, '') != ''
		group by naming_series, branch order by count(*) desc limit 1""",
		(pi.company, cost_center),
		as_dict=True,
	)
	usual = usual[0] if usual else frappe._dict()
	if usual.get("naming_series"):
		pi.naming_series = usual.naming_series
	branch = usual.get("branch") if pi.meta.has_field("branch") else None
	if branch:
		pi.branch = branch
	for row in list(pi.items) + list(pi.get("taxes") or []):
		row.cost_center = cost_center
		if branch and row.meta.has_field("branch"):
			row.branch = branch


def _target_warehouses(si):
	"""Where the invoice's goods went: its rows' Target Warehouse, or their Delivery Note rows'."""
	targets = []
	for row in si.items:
		target = row.get("target_warehouse")
		if not target and row.get("dn_detail"):
			target = frappe.db.get_value("Delivery Note Item", row.dn_detail, "target_warehouse")
		if target:
			targets.append(target)
	return targets


def _all_transit(warehouses):
	warehouses = set(warehouses)
	if not warehouses:
		return False
	types = frappe.get_all("Warehouse", {"name": ["in", list(warehouses)]}, pluck="warehouse_type")
	return len(types) == len(warehouses) and all(t == "Transit" for t in types)


def _receiving_address(si, targets):
	"""The receiving unit's company address: the Target Warehouse's place of business when its
	GSTIN is the one billed; else a company address with that GSTIN."""
	from madhav.madhav.utils.own_transfer import place_of

	gstin = (si.get("billing_address_gstin") or "").strip()
	for warehouse in targets:
		place = place_of(warehouse)
		if place and (not gstin or place.gstin == gstin):
			return place.address
	if not gstin:
		return None
	found = frappe.db.sql(
		"""select a.name from `tabAddress` a
		join `tabDynamic Link` dl on dl.parent = a.name and dl.parenttype = 'Address'
			and dl.link_doctype = 'Company' and dl.link_name = %s
		where a.gstin = %s and ifnull(a.disabled, 0) = 0
		order by ifnull(a.is_primary_address, 0) desc, a.name limit 1""",
		(si.company, gstin),
	)
	return found[0][0] if found else None


def _supplier_address(supplier, gstin, preferred=None):
	"""An address of the supplier with the sending unit's GSTIN (the invoice's own address when
	it is linked to the supplier)."""
	if not (supplier and gstin):
		return None
	names = frappe.db.sql_list(
		"""select a.name from `tabAddress` a
		join `tabDynamic Link` dl on dl.parent = a.name and dl.parenttype = 'Address'
			and dl.link_doctype = 'Supplier' and dl.link_name = %s
		where a.gstin = %s and ifnull(a.disabled, 0) = 0
		order by ifnull(a.is_primary_address, 0) desc, a.name""",
		(supplier, gstin),
	)
	if preferred in names:
		return preferred
	return names[0] if names else None


def _cost_center_of(warehouses):
	"""The unit's cost center: the warehouse group named like it (Unit 1 - MUPL holds
	Raw Material U1 - MUPL), as the scrap warehouses are found."""
	for warehouse in warehouses:
		parent = frappe.db.get_value("Warehouse", warehouse, "parent_warehouse")
		if parent and frappe.db.exists("Cost Center", {"name": parent, "is_group": 0}):
			return parent
	return None


@frappe.whitelist()
def switch_on_internal_units(start_date=None):
	"""MAD-229 set-up by hand (System Manager only): the patch no longer runs it on deploy (Harsh,
	20 Dec: it waits for the team's CA). Used on demo after a refresh from live."""
	if "System Manager" not in frappe.get_roles():
		raise frappe.PermissionError(_("Only a System Manager can switch the own-unit set-up on."))
	from madhav.patches.v1_0.mad229_own_units_internal import switch_on

	switch_on(start_date)
	return frappe.db.get_single_value("Accounts Settings", DATE_FIELD)
