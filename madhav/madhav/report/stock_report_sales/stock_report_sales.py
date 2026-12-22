# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Stock Report-Sales: stock by customer, order, item, length and warehouse (team, 30 Nov 2026).

Each batch's stock in a warehouse is split into what is reserved for an order
line (customer and order columns filled) and what is free (those columns
blank). Stock comes from the stock ledger, pieces from the piece ledger, and
reservations from submitted Stock Reservation Entries not yet delivered.

Free stock whose batch was made for an order (the batch's Manufacture entry
belongs to a Work Order, or a Finish Work Order line, of that order) shows
that order and its customer, with Reserved unticked (team feedback 7, Q7,
3 Dec 2026): an extra bar the mill made for an order stays visible against
it until it is reserved again. Closed and cancelled orders are not shown.

Free stock in For Mill (EXTRA) is never shown against an order (MAD-253, team,
21 Dec 2026): "any material located in the For Mill (EXTRA) - MUPL warehouse
represents unreserved, free stock and must not be mapped or displayed against
any Sales Order or Party". A bar the mill made under an order's Work Order and
sent to For Mill shows with the customer, PO and order blank. Stock still
reserved in For Mill shows them blank too, with Reserved ticked (team feedback
22, 22 Dec: "FOR mill warehouse customer name and order reference is still
exists").
"""

from collections import OrderedDict

import frappe
from frappe.utils import cint, flt, getdate

from madhav.madhav.utils.close_sales_order import is_for_mill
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


def made_for_orders(batches, include_closed=False):
	"""{batch_no: (sales_order, order line or None)} for batches made for an order.

	Batch -> its Manufacture Stock Entry -> Work Order -> Sales Order (and
	line); a Finish Work Order line that names the same Stock Entry fills in
	when the entry has no Work Order. Closed and cancelled orders are left out,
	unless include_closed (closed ones kept; QC Pending Clearance, MAD-026).

	A line made unplanned (variation) keeps its order in Old Sales Order; the
	PO Sheet counts it for that order, so this does too (team feedback 9,
	4 Dec 2026, point 2: MUBT-14717 of MU-SO26-00498 showed as free stock).
	"""
	if not batches:
		return {}
	rows = frappe.db.sql(
		"""
		select b.name as batch_no,
			coalesce(nullif(wo.sales_order, ''), nullif(pwo.sales_order, ''),
				nullif(pwo.old_sales_order, '')) as sales_order,
			case when nullif(wo.sales_order, '') is not null then wo.sales_order_item end as so_detail
		from `tabBatch` b
		join `tabStock Entry` se on se.name = b.reference_name and b.reference_doctype = 'Stock Entry'
		left join `tabWork Order` wo on wo.name = se.work_order
		left join `tabPending Work Orders` pwo
			on pwo.stock_entry_reference = se.name and pwo.parenttype = 'Finish Work Order'
			and (ifnull(pwo.sales_order, '') != '' or ifnull(pwo.old_sales_order, '') != '')
		where b.name in %(batches)s
		""",
		{"batches": tuple(batches)},
		as_dict=True,
	)
	orders = {r.sales_order for r in rows if r.sales_order}
	order_filters = {"name": ["in", list(orders)], "docstatus": 1}
	if not include_closed:
		order_filters["status"] = ["!=", "Closed"]
	open_orders = set(frappe.get_all("Sales Order", filters=order_filters, pluck="name")) if orders else set()
	out = {}
	for r in rows:
		if r.sales_order in open_orders and r.batch_no not in out:
			out[r.batch_no] = (r.sales_order, r.so_detail)
	return out


def made_for_details(made_for):
	"""{sales_order: order header} and {line: order line} for made_for_orders()."""
	orders = {so for so, _ in made_for.values()}
	if not orders:
		return {}, {}
	heads = {
		o.name: o for o in frappe.get_all(
			"Sales Order", filters={"name": ["in", list(orders)]},
			fields=["name", "customer", "customer_name", "po_no", "delivery_date"],
		)
	}
	line_names = [l for _, l in made_for.values() if l]
	lines = {
		l.name: l for l in frappe.get_all(
			"Sales Order Item", filters={"name": ["in", line_names]}, fields=["name", "delivery_date"],
		)
	} if line_names else {}
	return heads, lines


def split_batch(stock_qty, stock_pieces, reservations):
	"""Split one batch's stock in one warehouse into reserved slices and the free rest.

	Reservations never take more than is there (oldest data can hold more than
	the batch); what is left is free stock.

	Pieces are the batch's own (piece ledger), as on the batch and the PO
	Sheet: a reservation that holds the rest of the batch's weight holds the
	rest of its bars. Its own count can be a bar off, worked out from weight
	when it was made (team feedback 11, 1.6, MU-SO26-00011: MUBT-12665 has
	100 bars, its reservation says 99, the report showed 99).
	"""
	slices, qty_left, pcs_left = [], flt(stock_qty), cint(stock_pieces)
	for r in reservations:
		qty = min(flt(r.left_qty), qty_left)
		if qty <= EPS:
			continue
		if qty_left - qty <= EPS:
			pcs = max(pcs_left, 0)
		else:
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
	# MAD-253: For Mill stock is free stock, not made for any order.
	made_for = made_for_orders(sorted({b for _, b, wh in stock if not is_for_mill(wh)}))
	made_for_heads, made_for_lines = made_for_details(made_for)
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
			if is_for_mill(wh) and (customers or order_filtered):
				continue  # shown without a customer or order, so not found by one
			if customers and line.customer not in customers:
				continue
			if order_filtered and not line_matches(r.sales_order, line, order_filter):
				continue
			row = dict(base, customer=line.customer, customer_name=line.customer_name, po_no=line.po_no,
				sales_order=r.sales_order, length=flt(line.length_size), assorted_length=line.assorted_length,
				delivery_date=line.delivery_date, reserved=1)
			if is_for_mill(wh):
				# Team feedback 22 (MAD-253): no customer or order on any For Mill row, also when the
				# stock is still reserved there (reserved before MAD-255 moved it to Finished Goods RD).
				# Reserved stays ticked, so nobody takes it for free stock.
				row.update(customer=None, customer_name=None, po_no=None, sales_order=None, delivery_date=None,
					length=flt(info.average_length, 2), assorted_length=None)
			add(tuple(row.get(k) for k in ("customer", "sales_order", "item_code", "length", "assorted_length",
				"warehouse", "batch_no", "delivery_date", "reserved")), row, s_qty, s_pcs)
		if free_qty <= EPS:
			continue
		so, so_detail = (None, None) if is_for_mill(wh) else (made_for.get(batch_no) or (None, None))
		head = made_for_heads.get(so) if so else None
		if head:
			# Made for an order and not reserved: shown against that order.
			made_line = made_for_lines.get(so_detail) or frappe._dict()
			line = frappe._dict(customer=head.customer, po_no=head.po_no,
				delivery_date=made_line.delivery_date or head.delivery_date)
			if customers and line.customer not in customers:
				continue
			if order_filtered and not line_matches(so, line, order_filter):
				continue
			row = dict(base, customer=head.customer, customer_name=head.customer_name, po_no=head.po_no,
				sales_order=so, length=flt(info.average_length, 2), delivery_date=line.delivery_date, reserved=0)
			add((head.customer, so, item_code, row["length"], "", wh, row["batch_no"], line.delivery_date, 0),
				row, free_qty, free_pcs)
		elif not customers and not order_filtered:
			row = dict(base, length=flt(info.average_length, 2), reserved=0)
			add(("", "", item_code, row["length"], "", wh, row["batch_no"], None, 0), row, free_qty, free_pcs)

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
		{"label": "Reserved", "fieldname": "reserved", "fieldtype": "Check", "width": 80},
	]
	if cint(filters.get("show_batch_no")):
		columns.insert(7, {"label": "Batch", "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 110})
	return columns
