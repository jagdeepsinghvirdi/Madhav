# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Pending Material Request (MAD-256, team ERP observation 21 Dec 2026, trading division).

One row per Material Request line: what was requested (qty, length, pieces) beside what came in on
Purchase Receipts (qty, pieces, lengths), with the excess and what is still pending.

A receipt row counts for a Material Request line when
  - the receipt row names the line itself (material_request_item): a receipt made straight from the
    Material Request, or from a Purchase Order that ERPNext mapped from it (the order copies the link on), or
  - the receipt row has no Material Request line but its Purchase Order row has one.
Each receipt row is counted once. Returns (is_return) take their qty and pieces off.

Received qty is the accepted qty in stock UOM, as ERPNext counts the Material Request's own Received Qty.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

PENDING, PARTLY, FULFILLED = "Pending", "Partly Received", "Fulfilled"
PRECISION = 3


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if filters.get("from_date") and filters.get("to_date") and filters.from_date > filters.to_date:
		frappe.throw(_("From Date must be before To Date"))
	lines = get_mr_lines(filters)
	names = [d.name for d in lines]
	receipts = get_receipts(names)
	orders = get_orders(names)
	whole_number_uoms = set(frappe.get_all("UOM", {"must_be_whole_number": 1}, pluck="name"))
	data = []
	for d in lines:
		row = make_row(d, receipts.get(d.name), orders.get(d.name), d.stock_uom in whole_number_uoms)
		if keep(row, filters):
			data.append(row)
	return get_columns(), data


def get_mr_lines(filters):
	# Only Purchase requests are met by Purchase Receipts (issues and transfers by Stock Entries).
	conditions = ["mr.docstatus = 1", "mr.material_request_type = 'Purchase'"]
	if filters.get("company"):
		conditions.append("mr.company = %(company)s")
	if filters.get("from_date"):
		conditions.append("mr.transaction_date >= %(from_date)s")
	if filters.get("to_date"):
		conditions.append("mr.transaction_date <= %(to_date)s")
	if filters.get("material_request"):
		conditions.append("mr.name = %(material_request)s")
	if cint(filters.get("against_sales_order")):
		conditions.append("ifnull(mri.sales_order, '') != ''")
	if filters.get("sales_order"):
		conditions.append("mri.sales_order = %(sales_order)s")
	if filters.get("item_code"):
		conditions.append("mri.item_code = %(item_code)s")
	if filters.get("customer"):
		# The line's Customer is a text copy of the order's customer name.
		filters["customer_name"] = frappe.db.get_value("Customer", filters.customer, "customer_name") or filters.customer
		conditions.append("(so.customer = %(customer)s or mri.customer in (%(customer)s, %(customer_name)s))")
	if filters.get("supplier"):
		# Material Requests have no supplier: keep lines that went to the supplier on an order or a receipt.
		conditions.append(
			"""(exists (select 1 from `tabPurchase Order Item` fpoi
				join `tabPurchase Order` fpo on fpo.name = fpoi.parent
				where fpoi.material_request_item = mri.name and fpo.docstatus = 1 and fpo.supplier = %(supplier)s)
			or exists (select 1 from `tabPurchase Receipt Item` fpri
				join `tabPurchase Receipt` fpr on fpr.name = fpri.parent
				where fpri.material_request_item = mri.name and fpr.docstatus = 1 and fpr.supplier = %(supplier)s))"""
		)

	return frappe.db.sql(
		"""select mri.name, mr.name as material_request, mr.transaction_date, mr.status as mr_status,
			mri.idx, mri.item_code, mri.item_name, mri.stock_uom,
			mri.stock_qty, mri.length_size, mri.pieces, mri.assorted_length,
			mri.sales_order, mri.po_no as line_po_no, mri.customer as line_customer,
			so.customer, so.customer_name, so.po_no as so_po_no
		from `tabMaterial Request Item` mri
		join `tabMaterial Request` mr on mr.name = mri.parent
		left join `tabSales Order` so on so.name = mri.sales_order
		where {0}
		order by mr.transaction_date desc, mr.name desc, mri.idx""".format(" and ".join(conditions)),
		filters,
		as_dict=True,
	)


def get_receipts(mr_items):
	"""{Material Request Item: {qty, pieces, lengths, receipts, suppliers}} from submitted Purchase Receipts."""
	if not mr_items:
		return {}
	items = tuple(mr_items)
	fields = """pri.parent, pri.qty * pri.conversion_factor as stock_qty, pri.pieces, pri.average_length,
		pr.is_return, pr.supplier, pr.posting_date"""
	# Receipt rows that name the Material Request line themselves.
	rows = frappe.db.sql(
		"""select pri.material_request_item as mr_item, {0}
		from `tabPurchase Receipt Item` pri
		join `tabPurchase Receipt` pr on pr.name = pri.parent
		where pri.material_request_item in %(items)s and pr.docstatus = 1""".format(fields),
		{"items": items},
		as_dict=True,
	)
	# Receipt rows without a Material Request line, against an order row that has one.
	rows += frappe.db.sql(
		"""select poi.material_request_item as mr_item, {0}
		from `tabPurchase Order Item` poi
		join `tabPurchase Receipt Item` pri on pri.purchase_order_item = poi.name
		join `tabPurchase Receipt` pr on pr.name = pri.parent
		where poi.material_request_item in %(items)s and pr.docstatus = 1
			and ifnull(pri.material_request_item, '') = ''""".format(fields),
		{"items": items},
		as_dict=True,
	)

	out = {}
	for r in sorted(rows, key=lambda r: (str(r.posting_date), r.parent)):
		e = out.setdefault(r.mr_item, {"qty": 0.0, "pieces": 0, "lengths": [], "receipts": [], "suppliers": []})
		sign = -1 if cint(r.is_return) else 1
		e["qty"] += sign * abs(flt(r.stock_qty))
		e["pieces"] += sign * abs(cint(r.pieces))
		if not cint(r.is_return) and flt(r.average_length) > 0:
			e["lengths"].append(flt(r.average_length, PRECISION))
		add_once(e["receipts"], r.parent)
		add_once(e["suppliers"], r.supplier)
	return out


def get_orders(mr_items):
	"""{Material Request Item: {qty, orders}} from submitted Purchase Orders."""
	if not mr_items:
		return {}
	out = {}
	for r in frappe.db.sql(
		"""select poi.material_request_item as mr_item, poi.parent, poi.stock_qty, po.supplier
		from `tabPurchase Order Item` poi
		join `tabPurchase Order` po on po.name = poi.parent
		where poi.material_request_item in %(items)s and po.docstatus = 1
		order by po.transaction_date, po.name""",
		{"items": tuple(mr_items)},
		as_dict=True,
	):
		e = out.setdefault(r.mr_item, {"qty": 0.0, "orders": [], "suppliers": []})
		e["qty"] += flt(r.stock_qty)
		add_once(e["orders"], r.parent)
		add_once(e["suppliers"], r.supplier)
	return out


def add_once(values, value):
	if value and value not in values:
		values.append(value)


def show_length(value):
	value = flt(value, PRECISION)
	return ("%.3f" % value).rstrip("0").rstrip(".") if value else ""


def show_lengths(lengths):
	"""The lengths received: each one when there are up to three, else the shortest – longest."""
	values = sorted(set(lengths))
	if len(values) <= 3:
		return ", ".join(show_length(v) for v in values)
	return "{0} – {1}".format(show_length(values[0]), show_length(values[-1]))


def line_status(requested, received, mr_status):
	if flt(received, PRECISION) >= flt(requested, PRECISION) and flt(requested, PRECISION) > 0:
		return FULFILLED
	if mr_status in ("Stopped", "Closed"):
		return mr_status
	return PARTLY if flt(received, PRECISION) > 0 else PENDING


def make_row(d, receipt, order, whole_number=False):
	receipt = receipt or {"qty": 0.0, "pieces": 0, "lengths": [], "receipts": [], "suppliers": []}
	order = order or {"qty": 0.0, "orders": [], "suppliers": []}
	requested = flt(d.stock_qty, PRECISION)
	# As ERPNext's own Received Qty: a whole-number stock UOM (Nos) rounds the total once.
	received = flt(receipt["qty"], 0 if whole_number else PRECISION)
	suppliers = list(order["suppliers"])
	for s in receipt["suppliers"]:
		add_once(suppliers, s)
	return frappe._dict(
		material_request=d.material_request,
		mr_date=d.transaction_date,
		status=line_status(requested, received, d.mr_status),
		customer=d.customer_name or d.line_customer or d.customer,
		po_no=d.line_po_no or d.so_po_no,
		sales_order=d.sales_order,
		item_code=d.item_code,
		item_name=d.item_name,
		requested_length=show_length(d.length_size),
		assorted_length=d.assorted_length,
		requested_pieces=cint(d.pieces),
		requested_qty=requested,
		uom=d.stock_uom,
		ordered_qty=flt(order["qty"], PRECISION),
		purchase_orders=", ".join(order["orders"]),
		received_qty=received,
		received_pieces=cint(receipt["pieces"]),
		received_lengths=show_lengths(receipt["lengths"]),
		purchase_receipts=", ".join(receipt["receipts"]),
		supplier=", ".join(suppliers),
		excess_qty=max(flt(received - requested, PRECISION), 0),
		pending_qty=max(flt(requested - received, PRECISION), 0),
		mr_item=d.name,
	)


def keep(row, filters):
	status = filters.get("status") or "Pending"
	if status == "Pending":
		return row.status in (PENDING, PARTLY)
	if status == "Fulfilled":
		return row.status == FULFILLED
	return True


def get_columns():
	return [
		{"label": _("Material Request"), "fieldname": "material_request", "fieldtype": "Link", "options": "Material Request", "width": 145},
		{"label": _("MR Date"), "fieldname": "mr_date", "fieldtype": "Date", "width": 95},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 110},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Data", "width": 200},
		{"label": _("Customer PO No."), "fieldname": "po_no", "fieldtype": "Data", "width": 120},
		{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 130},
		{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 100},
		{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
		{"label": _("Requested Length (m)"), "fieldname": "requested_length", "fieldtype": "Data", "width": 90},
		{"label": _("Assorted Length"), "fieldname": "assorted_length", "fieldtype": "Data", "width": 80},
		{"label": _("Requested Pieces"), "fieldname": "requested_pieces", "fieldtype": "Int", "width": 90},
		{"label": _("Requested Qty"), "fieldname": "requested_qty", "fieldtype": "Float", "precision": PRECISION, "width": 110},
		{"label": _("UOM"), "fieldname": "uom", "fieldtype": "Link", "options": "UOM", "width": 70},
		{"label": _("Ordered Qty"), "fieldname": "ordered_qty", "fieldtype": "Float", "precision": PRECISION, "width": 100},
		{"label": _("Purchase Orders"), "fieldname": "purchase_orders", "fieldtype": "Data", "width": 150},
		{"label": _("Received Qty"), "fieldname": "received_qty", "fieldtype": "Float", "precision": PRECISION, "width": 110},
		{"label": _("Received Pieces"), "fieldname": "received_pieces", "fieldtype": "Int", "width": 90},
		{"label": _("Received Length (m)"), "fieldname": "received_lengths", "fieldtype": "Data", "width": 110},
		{"label": _("Purchase Receipts"), "fieldname": "purchase_receipts", "fieldtype": "Data", "width": 160},
		{"label": _("Supplier"), "fieldname": "supplier", "fieldtype": "Data", "width": 180},
		{"label": _("Excess Qty"), "fieldname": "excess_qty", "fieldtype": "Float", "precision": PRECISION, "width": 100},
		{"label": _("Pending Qty"), "fieldname": "pending_qty", "fieldtype": "Float", "precision": PRECISION, "width": 100},
	]
