"""MAD-234: a Repack reserves its new batch for a Sales Order line.

Team, 17 Dec 2026 (rejected PG steel moved to its Tested item code by a
Repack): "in repack we need the option to reserve the stock against the party
order in the repack voucher."

A finished (target) row of a Repack can name the order and the order line its
new batch is for ("Reserve for Order"). On Submit, once the batch is in the
target warehouse, it is reserved for that line by a Batch Wise Reservation
Tool made from the Repack: the same reservation the tool or the order's
Reserve button makes, so the PO Sheet shows it as Reserved, Delivery Notes
take it, and planning counts it as free stock given to the line. A line with
Quality Required goes to Quality Inspection first and is held there for the
line, as the tool does (MAD-134).

Refused with a plain message on Save and Submit: a source row, an order that
is not open, a line of another item or of another order, more than the line
may still take (its open qty plus what is left of the order's 20 %, the
tool's rule), a QC line from a Quality Inspection warehouse. A length that is
not the line's is only noted (the tool doesn't stop it either).

Cancelling the Repack cancels those tools first (their reservations and moves
to QC go too); refused while a Delivery Note has delivered from them.
"""

import json
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

ORDER_FIELD = "custom_reserve_sales_order"
LINE_FIELD = "custom_reserve_so_detail"
LINE_LABEL_FIELD = "custom_reserve_line"
TOOL_FIELD = "custom_reservation_tool"
LOG_PREFIX = "MADHAV_REPACK_RESERVED::"
QTY_EPSILON = 0.0005
LENGTH_TOLERANCE = 0.005
# As the reservation tool: no reservation on these (team feedback 7, BWRT 4).
CLOSED_ORDER = ("Closed", "On Hold", "Cancelled")


def _is_repack(doc):
	return doc.get("purpose") == "Repack" or doc.get("stock_entry_type") == "Repack"


def _stock_qty(row):
	return flt(row.get("transfer_qty")) or flt(row.get("qty")) * (flt(row.get("conversion_factor")) or 1)


def _rows_to_reserve(doc):
	return [r for r in doc.get("items") or [] if r.get(ORDER_FIELD)]


# ----------------------------------------------------------------------
# Order lines a finished row can be reserved for
# ----------------------------------------------------------------------


def _line_figures(lines, so_status):
	"""Open lines with what each may still take, ordered by idx."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_base_reserved_qty,
		get_reserved_pieces_map,
		get_so_line_allowance,
		line_open_for_reservation,
	)

	if not lines:
		return []
	pieces_map = get_reserved_pieces_map([l.name for l in lines])
	cache = {}
	out = []
	for l in lines:
		status, per_delivered = so_status.get(l.parent, (None, 0))
		pending = flt(l.stock_qty) - flt(l.delivered_qty) * (flt(l.conversion_factor) or 1)
		allowance = get_so_line_allowance(l.parent, l.name, so_cache=cache)
		if not line_open_for_reservation(pending, status, per_delivered, allowance):
			continue
		l.pending_qty = flt(max(0, pending), 3)
		l.to_reserve = flt(max(0, pending - get_base_reserved_qty(l.name)), 3)
		l.can_reserve = flt(allowance, 3)
		l.reserved_pieces = cint(pieces_map.get(l.name))
		l.label = line_label(l)
		out.append(l)
	return out


def line_label(l):
	parts = ["#{0}".format(l.idx)]
	if flt(l.get("length_size")):
		parts.append(_("{0} m").format(flt(l.length_size, 3)))
	if l.get("assorted_length"):
		parts.append(l.assorted_length)
	parts.append(_("ordered {0} pcs / {1} t").format(cint(l.pieces), flt(l.stock_qty, 3)))
	if cint(l.get("reserved_pieces")):
		parts.append(_("reserved {0} pcs").format(cint(l.reserved_pieces)))
	parts.append(_("still to reserve {0} t").format(flt(l.get("to_reserve"), 3)))
	if cint(l.get("quality_required")):
		parts.append(_("QC"))
	return " · ".join(parts)


def _line_fields():
	fields = ["name", "parent", "idx", "item_code", "stock_qty", "qty", "delivered_qty", "conversion_factor",
		"pieces", "length_size"]
	meta = frappe.get_meta("Sales Order Item")
	for f in ("assorted_length", "quality_required"):
		if meta.has_field(f):
			fields.append(f)
	return fields


def open_lines(item_code, sales_order=None):
	"""Open lines of submitted, open orders for this item."""
	so_filters = {"docstatus": 1, "status": ["not in", CLOSED_ORDER]}
	if sales_order:
		so_filters["name"] = sales_order
	orders = frappe.get_all(
		"Sales Order", filters=so_filters, fields=["name", "status", "per_delivered", "customer", "customer_name"],
	)
	if not orders:
		return []
	so_status = {o.name: (o.status, o.per_delivered) for o in orders}
	lines = frappe.get_all(
		"Sales Order Item",
		filters={"parent": ["in", list(so_status)], "item_code": item_code, "docstatus": 1},
		fields=_line_fields(),
		order_by="parent desc, idx asc",
	)
	return _line_figures(lines, so_status)


@frappe.whitelist()
def get_repack_order_lines(sales_order, item_code):
	"""Lines of one order the finished row can be reserved for."""
	if not sales_order or not item_code:
		return []
	return [
		{
			"sales_order_item": l.name, "idx": l.idx, "length": flt(l.length_size), "label": l.label,
			"can_reserve": l.can_reserve, "pending_qty": l.pending_qty, "to_reserve": l.to_reserve,
		}
		for l in open_lines(item_code, sales_order)
	]


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def repack_order_query(doctype, txt, searchfield, start, page_len, filters):
	"""Orders with an open line of the row's item, newest first."""
	filters = frappe._dict(filters or {})
	if not filters.item_code:
		return []
	lines = open_lines(filters.item_code)
	by_order = defaultdict(list)
	for l in lines:
		by_order[l.parent].append(l)
	names = list(by_order)
	customers = dict(
		frappe.get_all("Sales Order", filters={"name": ["in", names or [""]]}, fields=["name", "customer_name"], as_list=1)
	)
	txt = (txt or "").lower()
	out = []
	for so in names:
		who = customers.get(so) or ""
		if txt and txt not in so.lower() and txt not in who.lower():
			continue
		out.append((so, " | ".join([who] + [l.label for l in by_order[so][:3]])))
	start, page_len = cint(start), cint(page_len) or 20
	return out[start : start + page_len]


# ----------------------------------------------------------------------
# Save / Submit: check the rows
# ----------------------------------------------------------------------


def _so_line(name):
	return frappe.db.get_value("Sales Order Item", name, _line_fields(), as_dict=True) if name else None


def _pick_line(row, sales_order):
	"""The order's line for this row when none is chosen: the only open line
	of the item, else the only one of the row's length."""
	lines = open_lines(row.item_code, sales_order)
	if len(lines) == 1:
		return lines[0].name
	length = flt(row.get("average_length"))
	same = [l for l in lines if length and abs(flt(l.length_size) - length) <= LENGTH_TOLERANCE]
	if len(same) == 1:
		return same[0].name
	if not lines:
		frappe.throw(
			_("Row #{0}: order {1} has no open line of {2} to reserve for.").format(
				row.idx, frappe.bold(sales_order), frappe.bold(row.item_code)
			),
			title=_("Reserve for Order"),
		)
	frappe.throw(
		_("Row #{0}: order {1} has {2} open lines of {3}. Choose the line in Reserve for Order.").format(
			row.idx, frappe.bold(sales_order), len(lines), frappe.bold(row.item_code)
		),
		title=_("Reserve for Order"),
	)


def _staged_overflow(sales_order, staged_line, base_cache):
	"""The order's 20 % this Repack's earlier rows use by taking a line past
	its ordered qty (as get_consumed_tolerance_qty counts it once reserved)."""
	total = 0.0
	for line, staged in staged_line.items():
		if line not in base_cache:
			d = frappe.db.get_value(
				"Sales Order Item", line, ["parent", "stock_qty", "delivered_qty", "conversion_factor"], as_dict=True
			)
			reserved = flt(frappe.db.sql(
				"""select sum(reserved_qty) from `tabStock Reservation Entry`
				where voucher_type='Sales Order' and voucher_detail_no=%s and docstatus=1
					and ifnull(custom_is_tolerance, 0)=0""",
				line,
			)[0][0])
			delivered = flt(d.delivered_qty) * (flt(d.conversion_factor) or 1)
			base_cache[line] = (d.parent, flt(d.stock_qty), reserved, delivered)
		parent, ordered, reserved, delivered = base_cache[line]
		if parent != sales_order:
			continue
		before = max(reserved, delivered) - ordered
		after = max(reserved + staged, delivered) - ordered
		total += max(0, after) - max(0, before)
	return total


def validate_repack_reservations(doc, method=None):
	"""validate: check each row's order line; fill the line when obvious."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_base_reserved_qty,
		get_so_line_allowance,
	)
	from madhav.madhav.utils.assorted_length import line_takes_any_length
	from madhav.madhav.utils.qc_line import refuse_qc_line_from_qc_warehouse

	if doc.docstatus == 2:
		return
	rows = [r for r in doc.get("items") or [] if r.get(ORDER_FIELD) or r.get(LINE_FIELD)]
	if not rows:
		return
	if not _is_repack(doc):
		for r in rows:
			r.set(ORDER_FIELD, None)
			r.set(LINE_FIELD, None)
			r.set(LINE_LABEL_FIELD, None)
		return

	staged_line, staged_order, base_cache = defaultdict(float), defaultdict(float), {}
	length_notes, over_notes = [], []
	for row in sorted(rows, key=lambda r: cint(r.idx)):
		so = row.get(ORDER_FIELD)
		if not so:
			# A line left without its order (the order was cleared).
			row.set(LINE_FIELD, None)
			row.set(LINE_LABEL_FIELD, None)
			continue
		if not row.get("t_warehouse") or row.get("s_warehouse"):
			frappe.throw(
				_("Row #{0}: only a finished row (with a Target Warehouse) can be reserved for an order.").format(row.idx),
				title=_("Reserve for Order"),
			)
		if not frappe.get_cached_value("Item", row.item_code, "has_batch_no"):
			frappe.throw(
				_("Row #{0}: {1} has no batches. Reserve it from the Sales Order.").format(row.idx, frappe.bold(row.item_code)),
				title=_("Reserve for Order"),
			)
		order = frappe.db.get_value("Sales Order", so, ["docstatus", "status"], as_dict=True)
		if not order or order.docstatus != 1 or order.status in CLOSED_ORDER:
			frappe.throw(
				_("Row #{0}: order {1} is {2}; stock can't be reserved for it.").format(
					row.idx, frappe.bold(so), _("not submitted") if not order or order.docstatus != 1 else _(order.status)
				),
				title=_("Reserve for Order"),
			)
		if not row.get(LINE_FIELD):
			row.set(LINE_FIELD, _pick_line(row, so))
		line = _so_line(row.get(LINE_FIELD))
		if not line or line.parent != so:
			frappe.throw(
				_("Row #{0}: the order line chosen is not a line of {1}. Choose the order again.").format(row.idx, frappe.bold(so)),
				title=_("Reserve for Order"),
			)
		if line.item_code != row.item_code:
			frappe.throw(
				_("Row #{0}: line #{1} of {2} is for {3}, not {4}.").format(
					row.idx, line.idx, frappe.bold(so), frappe.bold(line.item_code), frappe.bold(row.item_code)
				),
				title=_("Reserve for Order"),
			)
		refuse_qc_line_from_qc_warehouse(line.name, row.t_warehouse, so, idx=row.idx)

		qty = flt(_stock_qty(row), 3)
		allowance = flt(get_so_line_allowance(
			so, line.name,
			already_staged_qty=staged_line[line.name],
			already_staged_tolerance_qty=_staged_overflow(so, {k: v for k, v in staged_line.items()}, base_cache),
			already_staged_total_qty=staged_order[so],
		), 3)
		if qty > allowance + QTY_EPSILON:
			frappe.throw(
				_(
					"Row #{0}: {1} t is more than line #{2} of {3} can still take: {4} t "
					"(what it still needs, plus what is left of the order's {5} %)."
				).format(
					row.idx, qty, line.idx, frappe.bold(so), allowance,
					flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance")),
				),
				title=_("Reserve for Order"),
			)
		line.pending_qty = flt(line.stock_qty) - flt(line.delivered_qty) * (flt(line.conversion_factor) or 1)
		line.to_reserve = flt(max(0, line.pending_qty - get_base_reserved_qty(line.name) - staged_line[line.name]), 3)
		if qty > line.to_reserve + QTY_EPSILON:
			over_notes.append(
				_("Row #{0}: {1} t, line #{2} of {3} still needs {4} t; the rest comes from the order's {5} %.").format(
					row.idx, qty, line.idx, so, line.to_reserve,
					flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance")),
				)
			)
		staged_line[line.name] += qty
		staged_order[so] += qty

		length = flt(row.get("average_length"))
		if (
			flt(line.length_size) and length
			and abs(length - flt(line.length_size)) > LENGTH_TOLERANCE
			and not line_takes_any_length(line.name)
		):
			length_notes.append(
				_("Row #{0}: {1} m, line #{2} of {3} is for {4} m.").format(
					row.idx, flt(length, 3), line.idx, so, flt(line.length_size, 3)
				)
			)
		row.set(LINE_LABEL_FIELD, line_label(line))

	notes = length_notes + over_notes
	if notes and doc.docstatus == 0:
		frappe.msgprint("<br>".join(notes), title=_("Reserve for Order"), indicator="orange")


# ----------------------------------------------------------------------
# Submit: reserve; Cancel: release
# ----------------------------------------------------------------------


def _row_batch(row):
	from madhav.madhav.doctype.stock_upload.stock_upload import _row_batch as upload_row_batch

	return upload_row_batch(row)


def reserve_repack_rows(doc, method=None):
	"""on_submit: the new batches are in the target warehouses; reserve them."""
	if not _is_repack(doc):
		return
	rows = _rows_to_reserve(doc)
	if not rows:
		return
	by_order = defaultdict(list)
	for row in rows:
		by_order[row.get(ORDER_FIELD)].append(row)

	log, moved, done = [], [], []
	for so_name, so_rows in by_order.items():
		so = frappe.get_doc("Sales Order", so_name)
		tool = frappe.new_doc("Batch Wise Reservation Tool")
		tool.company = doc.company
		tool.posting_date = frappe.utils.today()
		tool.sales_order = so.name
		tool.customer = so.get("customer")
		tool.customer_po_no = so.get("po_no")
		tool.sales_order_date = so.get("transaction_date")
		tool.warehouse = so_rows[0].t_warehouse
		for row in so_rows:
			batch_no = _row_batch(row)
			if not batch_no:
				frappe.throw(_("Row #{0}: the new batch was not found; nothing was reserved.").format(row.idx))
			line = _so_line(row.get(LINE_FIELD))
			batch = frappe.db.get_value("Batch", batch_no, ["average_length", "section_weight"], as_dict=True) or {}
			tool.append(
				"reservation_batches",
				{
					"sales_order": so.name,
					"sales_order_item": line.name,
					"sales_order_item_qty": flt(line.qty),
					"item_code": row.item_code,
					"item_name": row.get("item_name"),
					"batch_no": batch_no,
					"source_warehouse": row.t_warehouse,
					"reserved_qty": flt(_stock_qty(row), 3),
					"reserved_pieces": cint(row.get("pieces")),
					"length": flt(batch.get("average_length")) or flt(row.get("average_length")),
					"section_weight": flt(batch.get("section_weight")) or flt(row.get("section_weight")),
					"assorted_length": line.get("assorted_length"),
					"posting_date": tool.posting_date,
				},
			)
		tool.flags.ignore_permissions = True
		tool.flags.from_reserve_button = True  # this module says what happened
		tool.insert()
		tool.submit()
		warnings = list(getattr(tool, "_reservation_warnings", None) or [])
		if warnings:
			# The rows were checked on Save; stock or the order changed since.
			frappe.throw(
				_("Order {0} could not take all of this Repack's stock, so nothing was submitted:<br>{1}").format(
					frappe.bold(so.name), "<br>".join(warnings)
				),
				title=_("Reserve for Order"),
			)
		moved += list(getattr(tool, "_qc_moves", None) or [])
		log.append({"tool": tool.name, "sales_order": so.name, "rows": [r.name for r in so_rows]})
		for row in so_rows:
			row.set(TOOL_FIELD, tool.name)
			if frappe.db.has_column("Stock Entry Detail", TOOL_FIELD):
				frappe.db.set_value("Stock Entry Detail", row.name, TOOL_FIELD, tool.name, update_modified=False)
			done.append(
				_("Row #{0}: {1} t for {2} line {3}").format(
					row.idx, flt(_stock_qty(row), 3), so.name, row.get(LINE_LABEL_FIELD) or ""
				)
			)

	_write_log(doc, log)
	message = _("Reserved by {0}:").format(
		", ".join(frappe.utils.get_link_to_form("Batch Wise Reservation Tool", r["tool"]) for r in log)
	) + "<ul>" + "".join("<li>{0}</li>".format(d) for d in done) + "</ul>"
	if moved:
		message += _(
			"Lines with QC: the stock was moved to Quality Inspection by {0}. It is reserved for the line "
			"when a Stock Transfer accepts it."
		).format(", ".join(frappe.utils.get_link_to_form("Stock Entry", m) for m in moved))
	frappe.msgprint(message, title=_("Reserved for Order"), indicator="green")


def _write_log(doc, log):
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": doc.doctype,
			"reference_name": doc.name,
			"content": LOG_PREFIX + json.dumps(log),
		}
	).insert(ignore_permissions=True)


def read_log(doc):
	content = frappe.db.get_value(
		"Comment",
		{"reference_doctype": doc.doctype, "reference_name": doc.name, "content": ["like", LOG_PREFIX + "%"]},
		"content",
	)
	if not content:
		return []
	try:
		return json.loads(content[len(LOG_PREFIX):])
	except Exception:
		return []


def _delivered_from(tool):
	"""Reservations of the tool something has delivered from: [(sre, qty)]."""
	return frappe.db.sql(
		"""select name, delivered_qty from `tabStock Reservation Entry`
		where from_voucher_type = 'Batch Wise Reservation Tool' and from_voucher_no = %s
			and docstatus = 1 and delivered_qty > 0""",
		tool,
	)


def _delivery_notes(sre_name):
	"""Submitted Delivery Notes of the reservation's line that took its batches."""
	sre = frappe.db.get_value("Stock Reservation Entry", sre_name, ["voucher_detail_no"], as_dict=True)
	batches = frappe.get_all(
		"Serial and Batch Entry", filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"}, pluck="batch_no"
	)
	if not sre or not batches:
		return []
	return frappe.db.sql_list(
		"""select distinct dni.parent from `tabDelivery Note Item` dni
		inner join `tabDelivery Note` dn on dn.name = dni.parent
		left join `tabSerial and Batch Entry` sbe on sbe.parent = dni.serial_and_batch_bundle
		where dn.docstatus = 1 and ifnull(dn.is_return, 0) = 0 and dni.so_detail = %(line)s
			and (dni.batch_no in %(batches)s or sbe.batch_no in %(batches)s)""",
		{"line": sre.voucher_detail_no, "batches": tuple(batches)},
	)


def release_repack_reservations(doc, method=None):
	"""before_cancel: cancel the tools this Repack made, before its stock goes."""
	if not _is_repack(doc):
		return
	log = read_log(doc)
	tools = [r for r in log if cint(frappe.db.get_value("Batch Wise Reservation Tool", r["tool"], "docstatus")) == 1]
	for r in tools:
		delivered = _delivered_from(r["tool"])
		if delivered:
			notes = _delivery_notes(delivered[0][0])
			frappe.throw(
				_(
					"{0} has already delivered {1} t of the stock this Repack reserved for it (reservation {2}). "
					"Cancel {3} first (its return too, if it has one)."
				).format(
					frappe.bold(r["sales_order"]), flt(delivered[0][1], 3), delivered[0][0],
					", ".join(frappe.bold(n) for n in notes) if notes else _("that Delivery Note"),
				),
				title=_("Already delivered"),
			)
	for r in tools:
		tool = frappe.get_doc("Batch Wise Reservation Tool", r["tool"])
		tool.flags.ignore_permissions = True
		tool.cancel()
	if tools:
		frappe.msgprint(
			_("Reservations made by this Repack were cancelled: {0}.").format(", ".join(r["tool"] for r in tools)),
			indicator="orange",
		)
