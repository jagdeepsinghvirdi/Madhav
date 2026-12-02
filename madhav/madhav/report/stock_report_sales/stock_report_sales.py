# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Stock Report-Sales: stock by customer, order, item, length and warehouse (team, 30 Nov 2026).

Each batch's stock in a warehouse is split into what is reserved for an order
line (customer and order columns filled) and what is free (those columns
blank). Stock comes from the stock ledger, pieces from the piece ledger, and
reservations from submitted Stock Reservation Entries not yet delivered.
"""

from collections import OrderedDict

import frappe
from frappe.utils import cint, flt, getdate

from madhav.madhav.utils.stock_piece_utils import resolve_entry_pieces

EPS = 0.0005


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(filters), get_data(filters)


def _as_list(value):
	if not value:
		return []
	if isinstance(value, str):
		value = frappe.parse_json(value) if value.startswith("[") else [value]
	return [v for v in value if v]


def batch_stock(warehouses=None, items=None):
	"""{(item_code, batch_no, warehouse): qty} from the stock ledger, positive balances only."""
	cond, args = "", {}
	if warehouses:
		cond += " and sle.warehouse in %(warehouses)s"
		args["warehouses"] = tuple(warehouses)
	if items:
		cond += " and sle.item_code in %(items)s"
		args["items"] = tuple(items)
	rows = frappe.db.sql(
		f"""
		select item_code, batch_no, warehouse, sum(qty) as qty from (
			select sle.item_code, sbe.batch_no, sle.warehouse, sbe.qty
			from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.is_cancelled = 0 and ifnull(sle.serial_and_batch_bundle, '') != '' {cond}
			union all
			select sle.item_code, sle.batch_no, sle.warehouse, sle.actual_qty
			from `tabStock Ledger Entry` sle
			where sle.is_cancelled = 0 and ifnull(sle.serial_and_batch_bundle, '') = ''
				and ifnull(sle.batch_no, '') != '' {cond}
		) x
		group by item_code, batch_no, warehouse
		having sum(qty) > {EPS}
		""",
		args,
		as_dict=True,
	)
	return {(r.item_code, r.batch_no, r.warehouse): flt(r.qty, 3) for r in rows}


def batch_pieces(batches):
	"""{(batch_no, warehouse): pieces} from the piece ledger (rows that carry the batch)."""
	if not batches:
		return {}
	rows = frappe.db.sql(
		"""
		select batch_no, warehouse, sum(actual_qty) as pieces
		from `tabPiece Stock Ledger Entry`
		where is_cancelled = 0 and batch_no in %(batches)s
		group by batch_no, warehouse
		""",
		{"batches": tuple(batches)},
		as_dict=True,
	)
	return {(r.batch_no, r.warehouse): cint(r.pieces) for r in rows}


def open_reservations(batches):
	"""Undelivered reserved qty and pieces per (batch, warehouse), per order line."""
	if not batches:
		return []
	rows = frappe.db.sql(
		"""
		select sre.voucher_no as sales_order, sre.voucher_detail_no as so_detail, sre.warehouse,
			sre.item_code, sbe.batch_no, sbe.qty, sbe.delivered_qty, sbe.pieces
		from `tabStock Reservation Entry` sre
		join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name and sbe.parenttype = 'Stock Reservation Entry'
		where sre.docstatus = 1 and sre.voucher_type = 'Sales Order'
			and sre.status not in ('Delivered', 'Cancelled')
			and sbe.batch_no in %(batches)s
		""",
		{"batches": tuple(batches)},
		as_dict=True,
	)
	out = []
	for r in rows:
		left = flt(r.qty) - flt(r.delivered_qty)
		if left <= EPS:
			continue
		r.left_qty = left
		r.left_pieces = resolve_entry_pieces(r, left, 0, 0)
		out.append(r)
	return out


def split_batch(stock_qty, stock_pieces, reservations):
	"""Split one batch's stock in one warehouse into reserved slices and the free rest.

	Reservations never take more than is there (oldest data can hold more than
	the batch); what is left is free stock.
	"""
	slices, qty_left, pcs_left = [], flt(stock_qty), cint(stock_pieces)
	for r in reservations:
		qty = min(flt(r.left_qty), qty_left)
		if qty <= EPS:
			continue
		pcs = min(cint(r.left_pieces), max(pcs_left, 0))
		slices.append((r, qty, pcs))
		qty_left -= qty
		pcs_left -= pcs
	free = (max(qty_left, 0), max(pcs_left, 0)) if qty_left > EPS else (0, 0)
	return slices, free


def get_data(filters):
	warehouses = _as_list(filters.get("warehouse"))
	items = _as_list(filters.get("item_code"))
	customers = set(_as_list(filters.get("customer")))
	show_batch = cint(filters.get("show_batch_no"))
	# Order filters (team feedback 6, 2 Dec 2026: the same standard filters on
	# every report). With any of them, as with a customer, free stock is left out.
	order_filter = frappe._dict(
		sales_order=filters.get("sales_order"), po_no=(filters.get("po_no") or "").strip().lower(),
		from_date=getdate(filters.get("from_date")) if filters.get("from_date") else None,
		to_date=getdate(filters.get("to_date")) if filters.get("to_date") else None,
	)
	order_filtered = any(order_filter.values())

	stock = batch_stock(warehouses, items)
	batches = sorted({b for _, b, _ in stock})
	pieces = batch_pieces(batches)
	by_batch_wh = {}
	for r in open_reservations(batches):
		by_batch_wh.setdefault((r.batch_no, r.warehouse), []).append(r)

	batch_info = {
		b.name: b for b in frappe.get_all(
			"Batch", filters={"name": ["in", batches]}, fields=["name", "average_length", "pieces", "batch_qty"]
		)
	} if batches else {}
	lines = {}
	so_details = {r.so_detail for rs in by_batch_wh.values() for r in rs}
	if so_details:
		for l in frappe.db.sql(
			"""
			select soi.name, soi.length_size, soi.assorted_length, soi.delivery_date,
				so.customer, so.customer_name, so.po_no
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where soi.name in %(lines)s
			""",
			{"lines": tuple(so_details)},
			as_dict=True,
		):
			lines[l.name] = l
	item_names = dict(frappe.get_all("Item", filters={"name": ["in", list({i for i, _, _ in stock})]},
		fields=["name", "item_name"], as_list=True)) if stock else {}

	grouped = OrderedDict()

	def add(key, row, qty, pcs):
		g = grouped.get(key)
		if g is None:
			g = grouped[key] = frappe._dict(row, pcs=0, qty=0)
		g.pcs += pcs
		g.qty += qty

	for (item_code, batch_no, wh), qty in stock.items():
		info = batch_info.get(batch_no) or frappe._dict()
		pcs = pieces.get((batch_no, wh))
		if pcs is None:
			# No piece ledger rows for this batch: share the batch's pieces by weight.
			total = flt(info.batch_qty)
			pcs = int(round(cint(info.pieces) * qty / total)) if total > 0 else 0
		slices, (free_qty, free_pcs) = split_batch(qty, pcs, by_batch_wh.get((batch_no, wh), []))
		base = dict(item_code=item_code, item_name=item_names.get(item_code), warehouse=wh,
			batch_no=batch_no if show_batch else None)
		for r, s_qty, s_pcs in slices:
			line = lines.get(r.so_detail) or frappe._dict()
			if customers and line.customer not in customers:
				continue
			if order_filtered and not line_matches(r.sales_order, line, order_filter):
				continue
			row = dict(base, customer=line.customer, customer_name=line.customer_name, po_no=line.po_no,
				sales_order=r.sales_order, length=flt(line.length_size), assorted_length=line.assorted_length,
				delivery_date=line.delivery_date)
			add(tuple(row.get(k) for k in ("customer", "sales_order", "item_code", "length", "assorted_length",
				"warehouse", "batch_no", "delivery_date")), row, s_qty, s_pcs)
		if free_qty > EPS and not customers and not order_filtered:
			row = dict(base, length=flt(info.average_length, 2))
			add(("", "", item_code, row["length"], "", wh, row["batch_no"], None), row, free_qty, free_pcs)

	data = list(grouped.values())
	for d in data:
		d.qty = flt(d.qty, 3)
	data.sort(key=lambda d: (d.item_name or "", d.customer_name is None, d.customer_name or "",
		d.sales_order or "", flt(d.length), d.warehouse or ""))
	return data


def line_matches(sales_order, line, f):
	"""Order line passes the Sales Order / PO No / delivery date filters."""
	if f.sales_order and sales_order != f.sales_order:
		return False
	if f.po_no and f.po_no not in (line.po_no or "").lower():
		return False
	delivery = getdate(line.delivery_date) if line.get("delivery_date") else None
	if f.from_date and (not delivery or delivery < f.from_date):
		return False
	if f.to_date and (not delivery or delivery > f.to_date):
		return False
	return True


def get_columns(filters):
	columns = [
		{"label": "Customer ID", "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 100},
		{"label": "Customer Name", "fieldname": "customer_name", "fieldtype": "Data", "width": 220},
		{"label": "Customer PO Number", "fieldname": "po_no", "fieldtype": "Data", "width": 130},
		{"label": "Sales Order", "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 130},
		{"label": "Item Code", "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 100},
		{"label": "Item Name", "fieldname": "item_name", "fieldtype": "Data", "width": 200},
		{"label": "Length", "fieldname": "length", "fieldtype": "Float", "precision": 2, "width": 80},
		{"label": "Assorted Length", "fieldname": "assorted_length", "fieldtype": "Data", "width": 90},
		{"label": "Pcs", "fieldname": "pcs", "fieldtype": "Int", "width": 70},
		{"label": "Quantity (MT)", "fieldname": "qty", "fieldtype": "Float", "precision": 3, "width": 110},
		{"label": "Warehouse", "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 190},
		{"label": "Delivery Date", "fieldname": "delivery_date", "fieldtype": "Date", "width": 100},
	]
	if cint(filters.get("show_batch_no")):
		columns.insert(7, {"label": "Batch", "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 110})
	return columns
