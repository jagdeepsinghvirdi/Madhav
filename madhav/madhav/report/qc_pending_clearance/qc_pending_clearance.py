# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""QC Pending Clearance (team feedback 11, B1, 8 Dec 2026; MAD-026).

The team: QC is done by a third party and can take up to 15 days, so they
need the batches still waiting for clearance, with their ageing.

One row per batch in a Quality Inspection warehouse (the company's QI
warehouse for made items and its trading QI warehouse) with stock above 0.

* Came into QI: the latest inward stock ledger entry of the batch into that
  warehouse. Days in QC count from that date to today.
* Sales Order and customer, from the first of these that has one:
  1. an open reservation of the batch in the QI warehouse;
  2. the QC route fields (qc_for_*) of the Material Transfers that brought the
     batch in, latest first, as far as they cover the stock now there. They
     name the Batch Wise Reservation Tool row, Party Transfer or Stock Upload
     that sent the stock (MAD-147), or the order line itself;
  3. the order the batch was made for (its Manufacture entry's Work Order or
     Finish Work Order line, as in Stock Report-Sales), or the order on the
     Purchase Receipt line that brought it in. A Closed order counts here too
     (team feedback 12, PDF 3: MUBT-14461 of MU-SO26-00427, closed after its
     steel went to QC, showed no order or customer); Order Status says so.
  Blank when none of them names an order.
"""

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate, nowdate

from madhav.madhav.report.stock_report_sales.stock_report_sales import (
	batch_pieces,
	batch_stock,
	made_for_orders,
	open_reservations,
)

EPS = 0.0005

AGE_0_7 = "0-7 days"
AGE_8_15 = "8-15 days"
AGE_OVER_15 = "Over 15 days"

FROM_RESERVATION = "Reservation"
FROM_QC_MOVE = "QC move"
FROM_BATCH = "Batch made for order"


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def ageing_bucket(days):
	if days is None:
		return ""
	if days <= 7:
		return _(AGE_0_7)
	if days <= 15:
		return _(AGE_8_15)
	return _(AGE_OVER_15)


def days_in_qc(entry_date, today=None):
	if not entry_date:
		return None
	return max(date_diff(getdate(today or nowdate()), getdate(entry_date)), 0)


def get_qc_warehouses():
	from madhav.madhav.utils.qc_line import qc_warehouses

	return sorted(qc_warehouses())


def inward_entries(warehouses, batches):
	"""{(batch_no, warehouse): [inward entries, latest first]} into the QI
	warehouses, each with its voucher, qty and the Stock Entry's qc_for_*."""
	if not warehouses or not batches:
		return {}
	has_qc_for = frappe.get_meta("Stock Entry").has_field("qc_for_doctype")
	qc_cols = (
		"se.qc_for_doctype, se.qc_for_name, se.qc_for_detail" if has_qc_for
		else "null as qc_for_doctype, null as qc_for_name, null as qc_for_detail"
	)
	args = {"warehouses": tuple(warehouses), "batches": tuple(batches)}
	rows = frappe.db.sql(
		f"""
		select x.*, {qc_cols}
		from (
			select sbe.batch_no, sle.warehouse, sle.posting_date, sle.posting_time, sle.creation,
				sle.voucher_type, sle.voucher_no, abs(sbe.qty) as qty
			from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.is_cancelled = 0 and sle.actual_qty > 0 and ifnull(sle.serial_and_batch_bundle, '') != ''
				and sle.warehouse in %(warehouses)s and sbe.batch_no in %(batches)s
			union all
			select sle.batch_no, sle.warehouse, sle.posting_date, sle.posting_time, sle.creation,
				sle.voucher_type, sle.voucher_no, sle.actual_qty as qty
			from `tabStock Ledger Entry` sle
			where sle.is_cancelled = 0 and sle.actual_qty > 0 and ifnull(sle.serial_and_batch_bundle, '') = ''
				and sle.warehouse in %(warehouses)s and sle.batch_no in %(batches)s
		) x
		left join `tabStock Entry` se on x.voucher_type = 'Stock Entry' and se.name = x.voucher_no
		order by x.posting_date desc, x.posting_time desc, x.creation desc
		""",
		args,
		as_dict=True,
	)
	out = {}
	for r in rows:
		out.setdefault((r.batch_no, r.warehouse), []).append(r)
	return out


def order_of_qc_move(qc_for_doctype, qc_for_name, qc_for_detail=None, batch_no=None):
	"""(sales_order, order line or None) a QC move was made for, or None.

	MAD-147 moves name the document that sent the stock: a Batch Wise
	Reservation Tool row, a Party Transfer, a Stock Upload. A move may also
	name the order (or its line) directly."""
	if not qc_for_doctype or not qc_for_name:
		return None
	if qc_for_doctype == "Sales Order":
		return (qc_for_name, qc_for_detail or None)
	if qc_for_doctype == "Sales Order Item":
		so = frappe.db.get_value("Sales Order Item", qc_for_name, "parent")
		return (so, qc_for_name) if so else None
	if qc_for_doctype == "Batch Wise Reservation Tool":
		row = None
		if qc_for_detail:
			row = frappe.db.get_value(
				"Staged Batch Reservations Verification", {"name": qc_for_detail, "parent": qc_for_name},
				["sales_order", "sales_order_item"], as_dict=True)
		if not row and batch_no:
			row = frappe.db.get_value(
				"Staged Batch Reservations Verification", {"parent": qc_for_name, "batch_no": batch_no},
				["sales_order", "sales_order_item"], as_dict=True, order_by="idx asc")
		if not row:
			so = frappe.db.get_value(qc_for_doctype, qc_for_name, "sales_order")
			return (so, None) if so else None
		return (row.sales_order, row.sales_order_item or None) if row.sales_order else None
	if qc_for_doctype == "Party Transfer":
		pt = frappe.db.get_value(qc_for_doctype, qc_for_name, ["to_sales_order", "to_sales_order_item"], as_dict=True)
		return (pt.to_sales_order, pt.to_sales_order_item or None) if pt and pt.to_sales_order else None
	if qc_for_doctype == "Stock Upload":
		filters = {"parent": qc_for_name, "sales_order": ["is", "set"]}
		if qc_for_detail:
			filters["name"] = qc_for_detail
		elif batch_no:
			filters["batch_no"] = batch_no
		row = frappe.db.get_value("Stock Upload Item", filters, ["sales_order", "sales_order_item"],
			as_dict=True, order_by="idx asc")
		return (row.sales_order, row.sales_order_item or None) if row else None
	# Any other document that carries the order.
	meta = frappe.get_meta(qc_for_doctype)
	for field, line_field in (("sales_order", "sales_order_item"), ("to_sales_order", "to_sales_order_item")):
		if meta.has_field(field):
			fields = [field] + ([line_field] if meta.has_field(line_field) else [])
			doc = frappe.db.get_value(qc_for_doctype, qc_for_name, fields, as_dict=True)
			if doc and doc.get(field):
				return (doc.get(field), doc.get(line_field) or None)
	return None


def orders_from_qc_moves(entries, stock_qty, batch_no):
	"""[(sales_order, line, qty)] from the QC moves among a batch's inward
	entries (latest first), taken until they cover the stock now in QI: an
	older move whose stock has already left does not count."""
	out, left = [], flt(stock_qty)
	for e in entries:
		if left <= EPS:
			break
		qty = min(flt(e.qty), left)
		if not e.get("qc_for_doctype"):
			left -= qty
			continue
		order = order_of_qc_move(e.qc_for_doctype, e.qc_for_name, e.get("qc_for_detail"), batch_no)
		left -= qty
		if order and order[0]:
			out.append((order[0], order[1], qty))
	return out


def purchase_receipt_orders(batches):
	"""{batch_no: (sales_order, line)} for batches whose Purchase Receipt line names an order."""
	if not batches or not frappe.db.has_column("Purchase Receipt Item", "sales_order"):
		return {}
	rows = frappe.db.sql(
		"""
		select b.name as batch_no, pri.sales_order, pri.sales_order_item
		from `tabBatch` b
		join `tabPurchase Receipt Item` pri on pri.name = b.reference_detail_no
		where b.reference_doctype = 'Purchase Receipt' and b.name in %(batches)s
			and ifnull(pri.sales_order, '') != ''
		""",
		{"batches": tuple(batches)},
		as_dict=True,
	)
	return {r.batch_no: (r.sales_order, r.sales_order_item or None) for r in rows}


def resolve_order(stock_qty, reservations, qc_move_orders, made_for):
	"""Pick the order for one batch in one QI warehouse.

	reservations: open reservations of the batch in this warehouse;
	qc_move_orders: [(so, line, qty)] from orders_from_qc_moves();
	made_for: (so, line) the batch was made / bought for, or None.
	Returns (sales_order, line, source, other orders) or (None, None, None, [])."""
	candidates, source = [], None
	if reservations:
		for r in reservations:
			candidates.append((r.sales_order, r.so_detail, min(flt(r.left_qty), flt(stock_qty))))
		source = FROM_RESERVATION
	elif qc_move_orders:
		candidates, source = list(qc_move_orders), FROM_QC_MOVE
	elif made_for and made_for[0]:
		candidates, source = [(made_for[0], made_for[1], flt(stock_qty))], FROM_BATCH
	if not candidates:
		return None, None, None, []
	# Same order from two entries counts once; the order with most stock leads.
	by_order = {}
	for so, line, qty in candidates:
		key = (so, line)
		by_order[key] = by_order.get(key, 0) + flt(qty)
	ranked = sorted(by_order.items(), key=lambda kv: -kv[1])
	(so, line), _qty = ranked[0]
	others = sorted({o for (o, _l), _q in ranked[1:] if o and o != so})
	return so, line, source, others


def order_details(orders, lines, item_by_order):
	"""Headers of the orders and their lines. A missing line is the order's only
	line for the item, when there is one."""
	heads = {
		o.name: o for o in frappe.get_all(
			"Sales Order", filters={"name": ["in", list(orders)]},
			fields=["name", "customer", "customer_name", "po_no", "status"],
		)
	} if orders else {}
	line_rows = {
		l.name: l for l in frappe.get_all(
			"Sales Order Item", filters={"name": ["in", list(lines)]},
			fields=["name", "parent", "idx", "item_code", "length_size"],
		)
	} if lines else {}
	guessed = {}
	pairs = {(so, item) for so, item in item_by_order if so}
	if pairs:
		for l in frappe.get_all(
			"Sales Order Item", filters={"parent": ["in", list({so for so, _ in pairs})]},
			fields=["name", "parent", "idx", "item_code", "length_size"],
		):
			guessed.setdefault((l.parent, l.item_code), []).append(l)
	return heads, line_rows, {k: v[0] for k, v in guessed.items() if len(v) == 1}


def get_data(filters, today=None):
	warehouses = get_qc_warehouses()
	if not warehouses:
		return []
	stock = batch_stock(warehouses, [filters.item_code] if filters.get("item_code") else None)
	if not stock:
		return []
	batches = sorted({b for _, b, _ in stock})
	pieces = batch_pieces(batches)
	entries = inward_entries(warehouses, batches)
	reservations = {}
	for r in open_reservations(batches):
		if r.warehouse in warehouses:
			reservations.setdefault((r.batch_no, r.warehouse), []).append(r)
	made_for = made_for_orders(batches, include_closed=True)
	bought_for = purchase_receipt_orders(batches)
	batch_info = {
		b.name: b for b in frappe.get_all(
			"Batch", filters={"name": ["in", batches]}, fields=["name", "average_length", "pieces", "batch_qty"])
	}
	item_names = dict(frappe.get_all(
		"Item", filters={"name": ["in", list({i for i, _, _ in stock})]}, fields=["name", "item_name"], as_list=True))

	rows = []
	for (item_code, batch_no, wh), qty in stock.items():
		batch_entries = entries.get((batch_no, wh)) or []
		so, line, source, others = resolve_order(
			qty,
			reservations.get((batch_no, wh)),
			orders_from_qc_moves(batch_entries, qty, batch_no),
			made_for.get(batch_no) or bought_for.get(batch_no),
		)
		info = batch_info.get(batch_no) or frappe._dict()
		pcs = pieces.get((batch_no, wh))
		if pcs is None:
			total = flt(info.batch_qty)
			pcs = int(round(cint(info.pieces) * qty / total)) if total > 0 else 0
		last_in = batch_entries[0] if batch_entries else frappe._dict()
		days = days_in_qc(last_in.get("posting_date"), today)
		rows.append(frappe._dict(
			batch_no=batch_no, item_code=item_code, item_name=item_names.get(item_code),
			length=flt(info.average_length, 2), pcs=cint(pcs), qty=flt(qty, 3), warehouse=wh,
			sales_order=so, so_detail=line, order_source=_(source) if source else None, other_orders=", ".join(others),
			entry_date=last_in.get("posting_date"), entry_voucher_type=last_in.get("voucher_type"),
			entry_voucher_no=last_in.get("voucher_no"), days_in_qc=days, ageing=ageing_bucket(days),
		))

	heads, line_rows, guessed = order_details(
		{r.sales_order for r in rows if r.sales_order},
		{r.so_detail for r in rows if r.so_detail},
		{(r.sales_order, r.item_code) for r in rows if r.sales_order and not r.so_detail},
	)
	out = []
	min_days = cint(filters.get("min_days"))
	for r in rows:
		head = heads.get(r.sales_order) or frappe._dict()
		line = line_rows.get(r.so_detail) or guessed.get((r.sales_order, r.item_code)) or frappe._dict()
		r.update(customer=head.customer, customer_name=head.customer_name, po_no=head.po_no,
			order_status=head.status, line=cint(line.idx) or None)
		if filters.get("customer") and r.customer != filters.customer:
			continue
		if filters.get("sales_order") and filters.sales_order not in [r.sales_order] + (
				r.other_orders.split(", ") if r.other_orders else []):
			continue
		if min_days and (r.days_in_qc is None or r.days_in_qc < min_days):
			continue
		out.append(r)
	out.sort(key=lambda r: (str(r.entry_date or "9999-12-31"), r.batch_no))
	return out


def get_columns():
	return [
		{"label": _("Batch"), "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 115},
		{"label": _("Item"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 95},
		{"label": _("Size / Grade"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
		{"label": _("Length"), "fieldname": "length", "fieldtype": "Float", "precision": 2, "width": 70,
			"disable_total": 1},
		{"label": _("Pcs"), "fieldname": "pcs", "fieldtype": "Int", "width": 65},
		{"label": _("Qty (MT)"), "fieldname": "qty", "fieldtype": "Float", "precision": 3, "width": 95},
		{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order",
			"width": 130},
		{"label": _("Order Status"), "fieldname": "order_status", "fieldtype": "Data", "width": 95},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 100},
		{"label": _("Customer Name"), "fieldname": "customer_name", "fieldtype": "Data", "width": 200},
		{"label": _("Line"), "fieldname": "line", "fieldtype": "Int", "width": 55, "disable_total": 1},
		{"label": _("Customer PO No"), "fieldname": "po_no", "fieldtype": "Data", "width": 130},
		{"label": _("Came into QC"), "fieldname": "entry_date", "fieldtype": "Date", "width": 105},
		{"label": _("Days in QC"), "fieldname": "days_in_qc", "fieldtype": "Int", "width": 85, "disable_total": 1},
		{"label": _("Ageing"), "fieldname": "ageing", "fieldtype": "Data", "width": 100},
		{"label": _("QC Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse",
			"width": 180},
		{"label": _("Came in by"), "fieldname": "entry_voucher_type", "fieldtype": "Data", "width": 120},
		{"label": _("Voucher"), "fieldname": "entry_voucher_no", "fieldtype": "Dynamic Link",
			"options": "entry_voucher_type", "width": 130},
		{"label": _("Order From"), "fieldname": "order_source", "fieldtype": "Data", "width": 140},
		{"label": _("Also For"), "fieldname": "other_orders", "fieldtype": "Data", "width": 140},
	]
