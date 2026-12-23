"""Purchase Receipt straight from a trading Material Request (MAD-256, team, 21 Dec 2026).

The team's flow: "The Sales Department will raise a Material Request to the Trading Division. The
Trading Division will generate the Purchase Receipt (PR) directly from the Material Request,
bypassing the Purchase Order (PO) stage."

* Purchase Receipt > Get Items From > Material Request opens a dialog of the Material Request rows
  made for a Sales Order line (``Sales Order > Material Request``, the rows carry the order and the
  line) that still have something to receive. It shows Customer Name, Customer Order No, Sales
  Order, Item Name, Length, Pcs and Weight. Rows ticked stay ticked when the filters change, so
  several sizes / items of several requests go into one receipt in one go (``pending_rows``,
  ``make_purchase_receipt``).
* A receipt row keeps its Material Request row and its Sales Order line. ERPNext counts it on the
  request (Received Qty, % Received, status) and lets it go over the request: the request is not
  checked for over-receipt ("received quantities often exceed the requested quantity").
* Where a row goes (``route_rows``, on every save of a receipt that has such a row):
  - a line with QC (``Sales Order Item.quality_required``) to Quality Inspection for trading
    material, "Quality Inspection - MUPL" (``Company.quality_warehouse``); it is reserved when a
    Stock Transfer accepts it from there (as before for a receipt row of an order line). The RD
    warehouses are for items Madhav makes (FG codes) only (team feedback 23, 24 Dec 2026: until
    then these rows went to Quality Inspection RD);
  - a line without QC to the line's own warehouse (Finished Goods), and on Submit the received batch is reserved
    for the line, the whole received qty and pieces, also past the request and the line
    (``reserve_received_rows``; the reservation check lets it, ``received_row_reserve_qty``);
  - a row not linked to an order line (extra material added by hand) to For Mill (EXTRA), not
    reserved; it can be reserved later with the Batch Wise Reservation Tool.
* Cancelling the receipt cancels the reservations it made first (``cancel_receipt_reservations``).
* PO Sheet: the receipt rows are the line's Ready (trading lines), the QC columns follow the
  batch out of Quality Inspection, and reservations from a receipt are not counted again as
  Reserved (only the tools' are), as for receipts from a Purchase Order.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime

QTY_EPSILON = 0.0005
MAX_ROWS = 3000


# ----------------------------------------------------------------------
# Which rows, which warehouse
# ----------------------------------------------------------------------

def is_order_row(row):
	"""A receipt row from a Material Request row made for a Sales Order line."""
	return bool(row.get("material_request_item") and row.get("sales_order") and row.get("sales_order_item"))


def is_mr_receipt(doc):
	return not cint(doc.get("is_return")) and any(is_order_row(d) for d in doc.get("items") or [])


def receipt_qc_warehouse(company, sales_order_item):
	"""Quality Inspection for a trading line, Quality Inspection RD for an item Madhav makes: the
	same choice as for reserved stock on a QC line."""
	from madhav.madhav.utils.qc_line import qc_warehouse_for_line

	return qc_warehouse_for_line(company, sales_order_item, throw=False)


def line_warehouse(sales_order_item):
	return frappe.db.get_value("Sales Order Item", sales_order_item, "warehouse")


def row_route(company, row):
	"""(warehouse, quality_required) for a receipt row of a Material Request receipt; (None, None)
	to leave the row as it is (a Purchase Order row)."""
	from madhav.madhav.utils.close_sales_order import for_mill_warehouse
	from madhav.madhav.utils.qc_line import line_quality_required

	if is_order_row(row):
		qc = line_quality_required(row.sales_order_item, row.sales_order)
		warehouse = receipt_qc_warehouse(company, row.sales_order_item) if qc else line_warehouse(row.sales_order_item)
		return warehouse or row.get("warehouse"), qc
	if row.get("purchase_order_item") or row.get("material_request_item") or row.get("sales_order_item"):
		return None, None
	# extra material added by hand, not for an order line
	return for_mill_warehouse(company) or row.get("warehouse"), None


def route_rows(doc, method=None):
	"""Purchase Receipt validate: each row to its warehouse (see the module notes)."""
	if doc.docstatus == 2 or not is_mr_receipt(doc):
		return
	for row in doc.get("items") or []:
		warehouse, qc = row_route(doc.company, row)
		if warehouse and row.warehouse != warehouse:
			row.warehouse = warehouse
		if qc is not None and row.meta.has_field("quality_required"):
			row.quality_required = cint(qc)


# ----------------------------------------------------------------------
# The dialog: Material Request rows still to receive
# ----------------------------------------------------------------------

def on_draft_receipts(mr_items, exclude=None):
	"""{Material Request Item: (stock qty, pieces)} on draft Purchase Receipts other than ``exclude``."""
	if not mr_items:
		return {}
	rows = frappe.db.sql(
		"""select pri.material_request_item, sum(pri.stock_qty) as qty, sum(ifnull(pri.pieces, 0)) as pieces
		from `tabPurchase Receipt Item` pri
		join `tabPurchase Receipt` pr on pr.name = pri.parent
		where pri.material_request_item in %(items)s and pr.docstatus = 0 and pr.name != %(exclude)s
		group by pri.material_request_item""",
		{"items": tuple(mr_items), "exclude": exclude or ""},
		as_dict=True,
	)
	return {r.material_request_item: (flt(r.qty), cint(r.pieces)) for r in rows}


def received_pieces(mr_items):
	"""{Material Request Item: pieces on submitted Purchase Receipts}."""
	if not mr_items:
		return {}
	rows = frappe.db.sql(
		"""select pri.material_request_item, sum(ifnull(pri.pieces, 0)) as pieces
		from `tabPurchase Receipt Item` pri
		join `tabPurchase Receipt` pr on pr.name = pri.parent
		where pri.material_request_item in %(items)s and pr.docstatus = 1 and pr.is_return = 0
		group by pri.material_request_item""",
		{"items": tuple(mr_items)},
		as_dict=True,
	)
	return {r.material_request_item: cint(r.pieces) for r in rows}


def _request_rows(filters, names=None):
	conditions = [
		"mr.docstatus = 1",
		"mr.material_request_type = 'Purchase'",
		"mr.status not in ('Stopped', 'Cancelled')",
		"ifnull(mri.sales_order, '') != ''",
		"ifnull(mri.sales_order_item, '') != ''",
		"so.status != 'Closed'",
	]
	values = {}
	if names is not None:
		conditions.append("mri.name in %(names)s")
		values["names"] = tuple(names) or ("",)
	else:
		conditions.append("mri.received_qty < mri.stock_qty - 0.0005")
	for key, column in (
		("company", "mr.company"),
		("material_request", "mr.name"),
		("sales_order", "mri.sales_order"),
		("item_code", "mri.item_code"),
		("customer", "so.customer"),
	):
		if filters.get(key):
			conditions.append(f"{column} = %({key})s")
			values[key] = filters.get(key)
	return frappe.db.sql(
		f"""select mri.name, mri.parent as material_request, mr.transaction_date, mri.item_code,
			mri.item_name, mri.qty, mri.stock_qty, mri.received_qty, mri.uom, mri.stock_uom,
			mri.conversion_factor, mri.pieces, mri.length_size, mri.sales_order, mri.sales_order_item,
			ifnull(nullif(mri.po_no, ''), so.po_no) as po_no, so.customer, so.customer_name,
			soi.quality_required as line_qc, mr.company
		from `tabMaterial Request Item` mri
		join `tabMaterial Request` mr on mr.name = mri.parent
		join `tabSales Order` so on so.name = mri.sales_order
		left join `tabSales Order Item` soi on soi.name = mri.sales_order_item
		where {" and ".join(conditions)}
		order by mr.transaction_date, mri.parent, mri.idx
		limit {MAX_ROWS}""",
		values,
		as_dict=True,
	)


def _pending(rows, exclude_receipt=None):
	"""Each row's qty and pieces still to receive (less submitted and other draft receipts)."""
	names = [r.name for r in rows]
	drafts = on_draft_receipts(names, exclude_receipt)
	got_pieces = received_pieces(names)
	out = []
	for r in rows:
		draft_qty, draft_pieces = drafts.get(r.name, (0.0, 0))
		r.pending_qty = flt(flt(r.stock_qty) - flt(r.received_qty) - draft_qty, 3)
		r.pending_pieces = max(cint(r.pieces) - got_pieces.get(r.name, 0) - draft_pieces, 0)
		r.on_draft_qty = draft_qty
		if r.pending_qty > QTY_EPSILON:
			out.append(r)
	return out


@frappe.whitelist()
def pending_rows(filters=None, exclude_receipt=None, exclude_rows=None):
	"""Material Request rows for a Sales Order line with qty left to receive (the dialog)."""
	frappe.has_permission("Material Request", "read", throw=True)
	filters = frappe._dict(frappe.parse_json(filters) or {})
	exclude_rows = set(frappe.parse_json(exclude_rows) or [])
	rows = [r for r in _request_rows(filters) if r.name not in exclude_rows]
	return _pending(rows, exclude_receipt)


# ----------------------------------------------------------------------
# Rows into the receipt
# ----------------------------------------------------------------------

def _target(target_doc):
	if isinstance(target_doc, str):
		target_doc = json.loads(target_doc)
	if isinstance(target_doc, dict):
		target_doc = frappe.get_doc(target_doc)
	return target_doc or frappe.new_doc("Purchase Receipt")


@frappe.whitelist()
def make_purchase_receipt(mr_items, target_doc=None):
	"""Purchase Receipt > Get Items From > Material Request: the ticked rows, each with what is left
	to receive (the user changes it to what actually came)."""
	frappe.has_permission("Material Request", "read", throw=True)
	names = [n for n in (frappe.parse_json(mr_items) or []) if n]
	doc = _target(target_doc)
	if not names:
		return doc
	# A new receipt opens with one blank row: drop blank rows so the request rows are not left after it.
	doc.set("items", [d for d in doc.get("items") or [] if d.get("item_code")])
	for i, d in enumerate(doc.items, 1):
		d.idx = i
	in_doc = {d.material_request_item for d in doc.get("items") or [] if d.get("material_request_item")}
	exclude = doc.name if doc.name and not doc.is_new() else None
	rows = {r.name: r for r in _pending(_request_rows({}, names), exclude)}
	company = doc.company or next((r.company for r in rows.values()), None)
	if not doc.company:
		doc.company = company

	skipped = []
	for name in names:
		r = rows.get(name)
		if name in in_doc:
			continue
		if not r:
			skipped.append(name)
			continue
		if company and r.company != company:
			frappe.throw(
				_("Material Request {0} is for {1}, not {2}.").format(
					frappe.bold(r.material_request), r.company, company
				)
			)
		cf = flt(r.conversion_factor) or 1
		row = doc.append(
			"items",
			{
				"item_code": r.item_code,
				"item_name": r.item_name,
				"uom": r.uom,
				"stock_uom": r.stock_uom,
				"conversion_factor": cf,
				"qty": flt(r.pending_qty / cf, 3),
				"received_qty": flt(r.pending_qty / cf, 3),
				"stock_qty": r.pending_qty,
				"material_request": r.material_request,
				"material_request_item": r.name,
				"sales_order": r.sales_order,
				"sales_order_item": r.sales_order_item,
				"pieces": r.pending_pieces,
				"average_length": flt(r.length_size),
				"quality_required": cint(r.line_qc),
			},
		)
		# the receipt's branch and cost centre, as its other rows (accounting dimensions)
		for field in ("branch", "cost_center"):
			if doc.get(field) and row.meta.has_field(field):
				row.set(field, doc.get(field))
		warehouse, _qc = row_route(company, row)
		row.warehouse = warehouse
		in_doc.add(name)

	if skipped:
		frappe.msgprint(
			_("Nothing is left to receive on these Material Request rows, or their order is closed: {0}").format(
				", ".join(skipped)
			),
			indicator="orange",
		)
	doc.run_method("set_missing_values")
	# the item's own Section Weight, shown before Save too (team feedback 23)
	from madhav.doc_events.purchase_receipt import set_section_weight

	set_section_weight(doc)
	doc.run_method("calculate_taxes_and_totals")
	return doc


# ----------------------------------------------------------------------
# Submit: reserve; Cancel: unreserve
# ----------------------------------------------------------------------

def row_batches(row):
	"""[(batch_no, qty)] the receipt row brought in (its bundle, else its batch)."""
	if row.get("serial_and_batch_bundle"):
		entries = frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": row.serial_and_batch_bundle},
			fields=["batch_no", "qty"],
			order_by="idx",
		)
		out = [(e.batch_no, abs(flt(e.qty))) for e in entries if e.batch_no]
		if out:
			return out
	if row.get("batch_no"):
		return [(row.batch_no, flt(row.stock_qty))]
	return [(None, flt(row.stock_qty))]


def to_reserve(doc):
	"""Rows of a submitted receipt that are reserved on Submit: order rows without QC received
	into the line's warehouse."""
	out = []
	for row in doc.get("items") or []:
		if not is_order_row(row) or flt(row.stock_qty) <= 0:
			continue
		if row.warehouse != line_warehouse(row.sales_order_item):
			continue  # QC line in Quality Inspection: the Stock Transfer that accepts it reserves it
		out.append(row)
	return out


def reserve_received_rows(doc):
	"""Purchase Receipt Submit: reserve each received batch of an order row without QC for its
	line, the whole received qty and pieces. Returns the reservations made."""
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	from madhav.madhav.utils.close_sales_order import skip_reservation_for_closed_order

	rows = to_reserve(doc)
	if not rows:
		return []
	if not frappe.db.get_single_value("Stock Settings", "enable_stock_reservation"):
		frappe.msgprint(_("Stock not reserved: Stock Reservation is off in Stock Settings."), indicator="orange")
		return []
	if get_datetime(f"{doc.posting_date} {doc.posting_time}") > get_datetime():
		frappe.msgprint(_("Cannot create Stock Reservation Entries for future dated Purchase Receipts."))
		return []

	made, lines = [], []
	for row in rows:
		if skip_reservation_for_closed_order(row.sales_order, row.item_code):
			continue
		batches = row_batches(row)
		total = sum(q for _b, q in batches) or 1
		pieces_left = cint(row.pieces)
		for i, (batch_no, qty) in enumerate(batches):
			qty = flt(qty, 3)
			if qty <= 0:
				continue
			pieces = pieces_left if i == len(batches) - 1 else round(cint(row.pieces) * qty / total)
			pieces_left -= pieces
			made.append(
				_reserve(doc, row, batch_no, qty, pieces, get_available_qty_to_reserve(row.item_code, row.warehouse))
			)
			lines.append(
				_("{0}: {1} {2} ({3} pcs) of batch {4} reserved for {5}").format(
					frappe.bold(row.item_code), qty, row.stock_uom, pieces, batch_no or "-", row.sales_order
				)
			)
	if lines:
		frappe.msgprint("<br>".join(lines), title=_("Reserved for the Sales Order"), indicator="green")
	return made


def _reserve(doc, row, batch_no, qty, pieces, available_qty):
	so_qty = frappe.db.get_value("Sales Order Item", row.sales_order_item, "stock_qty")
	sre = frappe.new_doc("Stock Reservation Entry")
	sre.item_code = row.item_code
	sre.warehouse = row.warehouse
	sre.company = doc.company
	sre.stock_uom = row.stock_uom
	sre.voucher_type = "Sales Order"
	sre.voucher_no = row.sales_order
	sre.voucher_detail_no = row.sales_order_item
	sre.from_voucher_type = doc.doctype
	sre.from_voucher_no = doc.name
	sre.from_voucher_detail_no = row.name
	sre.reserved_qty = qty
	sre.voucher_qty = flt(so_qty, 3)
	sre.available_qty = flt(available_qty, 3)
	if batch_no and frappe.get_cached_value("Item", row.item_code, "has_batch_no"):
		batch = frappe.db.get_value("Batch", batch_no, ["average_length", "section_weight"], as_dict=True) or {}
		sre.has_batch_no = 1
		sre.has_serial_no = 0
		sre.reservation_based_on = "Serial and Batch"
		sre.use_serial_batch_fields = 1
		sre.append(
			"sb_entries",
			{
				"batch_no": batch_no,
				"qty": qty,
				"warehouse": row.warehouse,
				"pieces": cint(pieces),
				"length": flt(row.get("average_length")) or flt(batch.get("average_length")),
				"section_weight": flt(row.get("section_weight")) or flt(batch.get("section_weight")),
			},
		)
		# the received batch, not one ERPNext would pick
		sre.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	else:
		sre.reservation_based_on = "Qty"
	sre.flags.ignore_permissions = True
	sre.insert()
	sre.submit()
	return sre.name


def received_row_reserve_qty(from_voucher_type, from_voucher_no, from_voucher_detail_no, sales_order_item):
	"""Stock qty a submitted Purchase Receipt row of this order line received; 0 for any other
	reservation. The reservation check lets such a reservation take all of it (MAD-256: "the full
	received quantity is reserved against the linked Sales Order"); only stock limits it."""
	if from_voucher_type != "Purchase Receipt" or not from_voucher_detail_no:
		return 0
	row = frappe.db.get_value(
		"Purchase Receipt Item", from_voucher_detail_no,
		["parent", "sales_order_item", "material_request_item", "stock_qty", "docstatus"], as_dict=True,
	)
	if (
		not row or row.docstatus != 1 or row.parent != from_voucher_no
		or row.sales_order_item != sales_order_item or not row.material_request_item
	):
		return 0
	return flt(row.stock_qty)


def cancel_receipt_reservations(doc, method=None):
	"""Purchase Receipt before_cancel: its reservations go first (the stock leaves with the cancel)."""
	for name in frappe.get_all(
		"Stock Reservation Entry",
		filters={"from_voucher_type": doc.doctype, "from_voucher_no": doc.name, "docstatus": 1},
		pluck="name",
	):
		sre = frappe.get_doc("Stock Reservation Entry", name)
		sre.flags.ignore_permissions = True
		sre.cancel()
