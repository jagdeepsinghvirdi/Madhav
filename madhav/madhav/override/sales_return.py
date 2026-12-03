# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

"""Customer returns go to the Rejected warehouse (team feedback 7, Q6, 3 Dec 2026).

The team: rejected material cannot be counted as delivered, on the order or in
the PO Sheet. ERPNext already takes a return off the order line's Delivered Qty
(and puts it in Returned Qty) and leaves the order's reservations alone. What it
did not do: the return went back into the warehouse it was delivered from
(Finished Goods), as free stock any order could reserve.

A return made with Create > Return now starts with its order lines in the
Rejected warehouse. The user can still change a row before saving, e.g. to put
good material back in Finished Goods. Rows not linked to an order line (the G3
unit's returns) and invoices that do not move stock keep ERPNext's warehouse.
"""

import frappe
from frappe.utils import cint


def rejected_warehouse(company):
	"""The company's Rejected warehouse: the one flagged Rejected, else "Rejected - <abbr>".

	On production `Rejected - MUPL` is not flagged (is_rejected_warehouse = 0,
	feedback 7 triage), so the name is the fallback.
	"""
	if not company:
		return None
	flagged = frappe.get_all(
		"Warehouse",
		filters={"company": company, "is_rejected_warehouse": 1, "is_group": 0, "disabled": 0},
		pluck="name",
		order_by="name",
		limit=1,
	)
	if flagged:
		return flagged[0]
	abbr = frappe.get_cached_value("Company", company, "abbr")
	name = f"Rejected - {abbr}" if abbr else None
	if name and frappe.db.exists("Warehouse", {"name": name, "is_group": 0, "disabled": 0}):
		return name
	return None


def send_order_returns_to_rejected(doc):
	"""Put a return's order lines in the Rejected warehouse."""
	if not cint(doc.get("is_return")):
		return doc
	if doc.doctype == "Sales Invoice" and not cint(doc.get("update_stock")):
		return doc
	warehouse = None
	for row in doc.get("items") or []:
		if not row.get("so_detail"):
			continue
		warehouse = warehouse or rejected_warehouse(doc.get("company"))
		if not warehouse:
			return doc
		row.warehouse = warehouse
	return doc


def scale_invoice_return_pieces(doc, method=None):
	"""A partial credit note that moves stock takes back its share of the pieces.

	The return copies the invoice row's Pieces. A Delivery Note return already
	scales them to the qty returned (doc_events.delivery_note); an invoice made
	with Update Stock did not, so returning 0.5 t of a 1 t / 8 pcs row took all
	8 pieces off the order line. A count the user typed is kept.
	"""
	from madhav.doc_events.delivery_note import return_row_pieces

	if not cint(doc.get("is_return")) or not cint(doc.get("update_stock")):
		return
	for row in doc.get("items") or []:
		if not row.get("sales_invoice_item"):
			continue
		original = frappe.db.get_value(
			"Sales Invoice Item", row.sales_invoice_item, ["pieces", "qty"], as_dict=True
		)
		if not original or cint(original.pieces) <= 0:
			continue
		current = cint(row.get("pieces"))
		if current and current != cint(original.pieces):
			continue
		row.pieces = return_row_pieces(original.pieces, original.qty, row.qty)


@frappe.whitelist()
def make_delivery_note_return(source_name, target_doc=None):
	from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

	return send_order_returns_to_rejected(make_sales_return(source_name, target_doc))


@frappe.whitelist()
def make_sales_invoice_return(source_name, target_doc=None):
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

	return send_order_returns_to_rejected(make_sales_return(source_name, target_doc))
