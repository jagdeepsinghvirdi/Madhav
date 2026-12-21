# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""For Mill stock in the Production Plan (team feedback 11, C4; MAD-177).

Team (8 Dec 2026): "This option should be provided, but in the initial phase,
selecting lengths and reserving them against orders should be at the sole
discretion of the person creating the Production Plan."

On a draft plan, after Get Items, the "For Mill Stock" button lists for each
plan row the free batches of its item in For Mill (EXTRA) that are the
order's length or longer (a longer bar is cut down later). The planner ticks
batches and pieces; nothing is reserved without a tick, and there is no
automatic rule (no +1 m / +2 m by age).

What is ticked is reserved for the row's order line through the Batch Wise
Reservation Tool (one tool per Sales Order, submitted at once), so its own
checks apply: free stock, pieces in step with the weight, and on a line with
QC the bars go to Quality Inspection first and are held there. The plan rows
are then worked out again with Get Items' own rule, so the plan rolls only
what is still uncovered.

Limits, on top of the tool's own:
* pieces: no more than the line has left to plan (each longer bar gives one
  piece of the ordered length once cut);
* weight: no more than the plan rolls for the line plus what is left of the
  order's over-reservation allowance (Stock Settings, 20 %), the same shared
  pool the tool uses. Longer bars weigh more than the pieces they give.

The reservations belong to the order, not to the plan: cancelling or
deleting the plan leaves them; cancel the tool to undo them.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, get_link_to_form, getdate, nowdate

QTY_EPSILON = 0.0005
EXACT_LENGTH_TOLERANCE = 0.005
COMMENT_PREFIX = "For Mill stock reserved from Production Plan "


def for_mill_warehouse(company):
	from madhav.madhav.utils.close_sales_order import for_mill_warehouse as _for_mill

	return _for_mill(company)


@contextmanager
def outside_plan_bucket():
	"""Let the tool reserve against the line's whole pending.

	The tool normally fills only what earlier plans planned (the rest is left
	for the next plan). Here the planner covers part of what this new plan
	would roll, so that rule must not stop it."""
	previous = frappe.flags.get("reserve_outside_plan_bucket")
	frappe.flags.reserve_outside_plan_bucket = True
	try:
		yield
	finally:
		frappe.flags.reserve_outside_plan_bucket = previous


def length_rule(sales_order_item):
	"""(min_length, so_length): bars of the order's length (within 5 mm) or
	longer. min_length None: any length (F/L, T/L, or a line without a length),
	as the reservation length checks elsewhere."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_auto_reserve_length_window,
	)

	min_length, _max_length, so_length = get_auto_reserve_length_window(sales_order_item)
	return min_length, flt(so_length)


def fits(length, min_length):
	if min_length is None:
		return True
	return flt(length) > 0 and flt(length) >= flt(min_length)


def assorted_bounds(sales_order_item):
	"""(low, high) of an F/L / T/L line once the assorted-length ranges are
	in the app (team feedback 11, 1.3, built separately); None before that,
	when those lines take any length as everywhere else."""
	try:
		from madhav.madhav.utils.assorted_length import line_assorted, assorted_range
	except ImportError:
		return None
	kind = line_assorted(sales_order_item)
	return assorted_range(kind) if kind else None


def line_left(sales_order_item):
	"""What a new plan would still roll for the line: (qty, pieces, has_pieces)."""
	from madhav.madhav.override.production_plan import (
		get_remaining_pieces_for_new_production_plan,
		get_remaining_unreserved_stock_qty,
	)

	so_item = frappe.db.get_value(
		"Sales Order Item", sales_order_item, ["pieces", "production_plan_pieces"], as_dict=True
	) or frappe._dict()
	has_pieces = flt(so_item.pieces) > 0
	pieces = (
		get_remaining_pieces_for_new_production_plan(
			sales_order_item, flt(so_item.pieces), flt(so_item.production_plan_pieces)
		)
		if has_pieces
		else 0
	)
	return flt(get_remaining_unreserved_stock_qty(sales_order_item), 3), cint(pieces), has_pieces


def batches_for_line(item_code, warehouse, sales_order_item):
	"""Free For Mill batches of the item that fit the line, oldest first.

	Free stock and pieces as the Batch Wise Reservation Tool counts them."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		fetch_available_batches,
	)

	min_length, so_length = length_rule(sales_order_item)
	bounds = assorted_bounds(sales_order_item) if min_length is None else None
	rows = [
		r for r in fetch_available_batches(item_code, warehouse)
		if cint(r.get("pieces")) > 0
		and flt(r.get("available_qty")) > QTY_EPSILON
		and fits(r.get("length"), min_length)
		and (not bounds or flt(bounds[0]) <= flt(r.get("length")) <= flt(bounds[1]))
	]
	if not rows:
		return []
	dates = {
		b.name: b
		for b in frappe.get_all(
			"Batch",
			filters={"name": ["in", [r["batch"] for r in rows]]},
			fields=["name", "manufacturing_date", "creation"],
		)
	}
	today = getdate(nowdate())
	out = []
	for r in rows:
		b = dates.get(r["batch"]) or frappe._dict()
		made = b.manufacturing_date or b.creation
		made = getdate(made) if made else None
		length = flt(r.get("length"))
		out.append(frappe._dict(
			batch_no=r["batch"],
			length=length,
			longer=cint(min_length is not None and length > so_length + EXACT_LENGTH_TOLERANCE),
			pieces=cint(r["pieces"]),
			qty=flt(r["available_qty"], 3),
			section_weight=flt(r.get("section_weight")),
			age_days=date_diff(today, made) if made else None,
			made=str(made) if made else None,
		))
	# Oldest first, as everywhere else (FIFO).
	out.sort(key=lambda r: (r.made or "9999-12-31", r.batch_no))
	return out


def _plan(production_plan):
	doc = frappe.get_doc("Production Plan", production_plan)
	doc.check_permission("write")
	if doc.docstatus != 0:
		frappe.throw(_("For Mill stock can be reserved only on a draft Production Plan."))
	return doc


def _warehouse(doc):
	warehouse = for_mill_warehouse(doc.company)
	if not warehouse:
		frappe.throw(_("There is no For Mill (EXTRA) warehouse for {0}.").format(doc.company))
	return warehouse


@frappe.whitelist()
def get_for_mill_stock(production_plan):
	"""Plan rows with the For Mill batches that fit each of them."""
	doc = _plan(production_plan)
	warehouse = _warehouse(doc)
	out = []
	for row in doc.get("po_items") or []:
		if not row.sales_order_item:
			continue
		so_item = frappe.db.get_value(
			"Sales Order Item", row.sales_order_item, ["length_size", "assorted_length"], as_dict=True
		) or frappe._dict()
		out.append(frappe._dict(
			row=row.name,
			idx=row.idx,
			sales_order=row.sales_order,
			sales_order_item=row.sales_order_item,
			item_code=row.item_code,
			customer_name=row.get("customer_name"),
			length_size=flt(so_item.length_size),
			assorted_length=(so_item.assorted_length or "").strip() or None,
			planned_qty=flt(row.planned_qty, 3),
			pieces=cint(row.get("pieces")),
			batches=batches_for_line(row.item_code, warehouse, row.sales_order_item),
		))
	return frappe._dict(warehouse=warehouse, rows=out)


def check_selections(doc, warehouse, selections):
	"""Ticked batches by plan row, checked. Returns {row name: [(batch, pieces, qty)]}."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_remaining_tolerance_qty,
		qty_for_pieces,
	)

	rows = {r.name: r for r in doc.get("po_items") or [] if r.sales_order_item}
	offered = {}
	picked = {}
	batch_pieces = {}
	for s in selections or []:
		s = frappe._dict(s)
		pieces = cint(s.pieces)
		if pieces <= 0:
			continue
		row = rows.get(s.row)
		if not row:
			frappe.throw(_("A ticked row is no longer on this plan. Reload the plan and try again."))
		if row.name not in offered:
			offered[row.name] = {b.batch_no: b for b in batches_for_line(row.item_code, warehouse, row.sales_order_item)}
		b = offered[row.name].get(s.batch_no)
		if not b:
			frappe.throw(
				_("Row {0}: Batch {1} is not free For Mill stock of {2} at the order's length or longer.").format(
					row.idx, frappe.bold(s.batch_no), frappe.bold(row.item_code)
				)
			)
		batch_pieces[b.batch_no] = batch_pieces.get(b.batch_no, 0) + pieces
		if batch_pieces[b.batch_no] > b.pieces:
			frappe.throw(
				_("Batch {0} has {1} pieces free; {2} are ticked.").format(
					frappe.bold(b.batch_no), b.pieces, batch_pieces[b.batch_no]
				)
			)
		if any(p[0].batch_no == b.batch_no for p in picked.get(row.name, [])):
			frappe.throw(_("Row {0}: Batch {1} is ticked twice.").format(row.idx, frappe.bold(b.batch_no)))
		picked.setdefault(row.name, []).append((b, pieces, qty_for_pieces(pieces, b.qty, b.pieces)))

	if not picked:
		frappe.throw(_("Tick a batch and enter the pieces to reserve."))

	pool_used = {}
	for row_name, items in picked.items():
		row = rows[row_name]
		qty_left, pieces_left, has_pieces = line_left(row.sales_order_item)
		pieces = sum(p[1] for p in items)
		qty = flt(sum(p[2] for p in items), 3)
		if has_pieces and pieces > pieces_left:
			frappe.throw(
				_("Row {0} ({1}): {2} pieces are ticked, but the order line has {3} pieces left to plan. Untick some.").format(
					row.idx, row.item_code, pieces, pieces_left
				),
				title=_("Too Many Pieces"),
			)
		pool = get_remaining_tolerance_qty(row.sales_order) - pool_used.get(row.sales_order, 0)
		if qty > qty_left + max(0, pool) + QTY_EPSILON:
			frappe.throw(
				_(
					"Row {0} ({1}): the ticked bars weigh {2} t. The plan rolls {3} t for this order line, and "
					"the order's over-reservation allowance has {4} t left. Untick some."
				).format(row.idx, row.item_code, qty, qty_left, flt(max(0, pool), 3)),
				title=_("Too Much Weight"),
			)
		pool_used[row.sales_order] = pool_used.get(row.sales_order, 0) + max(0, qty - qty_left)
	return rows, picked


@frappe.whitelist()
def reserve_for_mill_stock(production_plan, selections):
	"""Reserve the ticked For Mill batches for their plan rows' order lines,
	then work the plan rows out again. Returns what changed."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		add_to_reservation_batches,
	)

	selections = frappe.parse_json(selections) if isinstance(selections, str) else selections
	doc = _plan(production_plan)
	warehouse = _warehouse(doc)
	rows, picked = check_selections(doc, warehouse, selections)

	by_order = {}
	for row_name, items in picked.items():
		by_order.setdefault(rows[row_name].sales_order, []).append((rows[row_name], items))

	tools = []
	with outside_plan_bucket():
		for sales_order, row_items in by_order.items():
			tool = frappe.new_doc("Batch Wise Reservation Tool")
			tool.company = doc.company
			tool.posting_date = nowdate()
			tool.sales_order = sales_order
			tool.warehouse = warehouse
			tool.insert()
			for row, items in row_items:
				line = frappe.db.get_value(
					"Sales Order Item", row.sales_order_item, ["item_name", "qty"], as_dict=True
				)
				for b, pieces, qty in items:
					add_to_reservation_batches(
						tool.name, sales_order, row.sales_order_item, row.item_code, line.item_name,
						b.batch_no, qty, sales_order_item_qty=line.qty, length=b.length, pieces=pieces,
						section_weight=b.section_weight, warehouse=warehouse,
					)
			tool.reload()
			# Longer bars to be cut down later: they stay in For Mill (the
			# tool's move to Finished Goods RD, MAD-255, is not for them).
			tool.flags.keep_in_for_mill = True
			tool.submit()
			tool.add_comment("Comment", COMMENT_PREFIX + doc.name)
			tools.append(tool.name)

	changes = refresh_rows(
		doc,
		{rows[n].sales_order_item for n in picked},
		{rows[n].sales_order_item for n, items in picked.items() if any(b.longer for b, _p, _q in items)},
	)
	doc.add_comment(
		"Comment",
		_("For Mill stock reserved: {0}").format(", ".join(get_link_to_form("Batch Wise Reservation Tool", t) for t in tools)),
	)
	return frappe._dict(tools=tools, changes=changes)


def refresh_rows(doc, lines, longer_lines=None):
	"""Plan rows of these order lines get Get Items' figures again; rows with
	nothing left are taken off. The plan is saved."""
	doc.reload()
	changes, keep = [], []
	for row in doc.po_items:
		if row.sales_order_item not in lines:
			keep.append(row)
			continue
		qty, pieces, has_pieces = line_left(row.sales_order_item)
		change = frappe._dict(
			idx=row.idx, item_code=row.item_code, sales_order=row.sales_order,
			qty_before=flt(row.planned_qty, 3), pieces_before=cint(row.get("pieces")),
			qty_after=qty, pieces_after=pieces if has_pieces else cint(row.get("pieces")),
		)
		row.planned_qty = qty
		if has_pieces:
			row.pieces = pieces
		change.longer = cint(row.sales_order_item in (longer_lines or ()))
		change.removed = cint(qty <= QTY_EPSILON and (not has_pieces or pieces <= 0))
		if not change.removed:
			keep.append(row)
		changes.append(change)
	doc.set("po_items", keep)
	for i, row in enumerate(doc.po_items, 1):
		row.idx = i
	doc.save()
	return changes


def tools_made_from(production_plan):
	"""Submitted tools that reserved For Mill stock from this plan."""
	names = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Batch Wise Reservation Tool",
			"comment_type": "Comment",
			"content": COMMENT_PREFIX + production_plan,
		},
		pluck="reference_name",
	)
	if not names:
		return []
	return frappe.get_all(
		"Batch Wise Reservation Tool", filters={"name": ["in", names], "docstatus": 1}, pluck="name"
	)


def note_reservations_stay(doc, method=None):
	"""Production Plan cancel: the For Mill stock stays reserved for its orders."""
	tools = tools_made_from(doc.name)
	if tools:
		frappe.msgprint(
			_(
				"The For Mill stock reserved from this plan stays reserved for its orders: {0}. "
				"Cancel the tool if it is no longer wanted."
			).format(", ".join(get_link_to_form("Batch Wise Reservation Tool", t) for t in tools)),
			title=_("For Mill Stock Still Reserved"),
			indicator="orange",
		)
