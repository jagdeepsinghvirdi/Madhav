# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""What part of a Sales Order line's planned production is still alive.

``Sales Order Item.production_plan_qty`` (and Madhav's
``production_plan_pieces``) only ever grow when a Production Plan is
submitted. Two things make part of that planned quantity disappear
without touching the plan itself:

* **Released by a Work Order.**
  - Closed Work Order: the part it never produced (qty - produced).
  - Cancelled Work Order: its quantity, capped by what its plan row has not
    ordered again. A plan row that released quantity this way cannot make a
    new Work Order for it (see override/work_order.py), so the quantity can
    only be planned again on a new Production Plan.
* **Given away by a Party Transfer** of production stock (Finish Work Order /
  Stock Transfer reservations) to another order - but only the part that
  takes the line's production below its plan. Over-production that was
  reserved beyond the plan and then given away was never planned, so it
  does not open anything.

Effective planned = planned - released - given away. The Production Plan
remaining-quantity rule uses the effective figure. Production sent to a
rejected warehouse (``get_rejected_production``) is added back to what is
still to plan on top of it (team feedback 11, 2.3), and so is what the
customer returned (``get_returned_to_plan``, team feedback 12, MAD-119).
Nothing is stored: every figure is read from Work Orders, plan rows,
reservations, transfers and returns, so cancelling a transfer or a return
corrects it automatically.

Performance: inside Production Plan Get Sales Orders / Get Items the caller
sets ``frappe.flags.pp_reduced_lines`` (lines that have any release or
transfer) and ``frappe.flags.pp_demand_cache``; lines outside the set skip
every extra query.
"""

import frappe
from frappe.utils import cint, flt

# Reservations that come from stock not produced for that order line.
# The Production Plan rule subtracts them on top of the planned quantity.
# Stock Upload: team feedback 23 (24 Dec 2026): uploaded stock reserved for a line must not be planned
# again, "like batch-wise reservation and Party Transfer".
FREE_STOCK_SOURCES = ("Batch Wise Reservation Tool", "Party Transfer", "Stock Upload")

# Reservations that are the output of the line's own Work Orders.
PRODUCTION_SOURCES = ("Finish Work Order", "Stock Transfer")

QTY_EPSILON = 0.0005


def free_stock_sources_sql():
	"""SQL tuple literal for FREE_STOCK_SOURCES."""
	return "(" + ", ".join(frappe.db.escape(s) for s in FREE_STOCK_SOURCES) + ")"


def is_free_stock_source(from_voucher_type):
	return (from_voucher_type or "") in FREE_STOCK_SOURCES


def source_type_for(from_voucher_type):
	"""Production (made for that line), Spare (free stock) or Other (manual etc.)."""
	if (from_voucher_type or "") in PRODUCTION_SOURCES:
		return "Production"
	if is_free_stock_source(from_voucher_type):
		return "Spare"
	return "Other"


def _combined_plans():
	"""Production Plans that combine items across Sales Orders (not used by Madhav).

	Their Work Orders serve several lines, so a release cannot be pinned to
	one line; they are left out of the release figures.
	"""
	return set(
		frappe.db.sql_list(
			"select distinct parent from `tabProduction Plan Item Reference`"
		)
	)


def get_work_order_release(sales_order_item):
	"""Quantity and pieces of planned production that Work Orders gave back."""
	out = frappe._dict(qty=0.0, pieces=0.0, closed_qty=0.0, cancelled_qty=0.0,
		closed_pieces=0.0, cancelled_pieces=0.0)
	if not sales_order_item:
		return out
	combined = _combined_plans()

	# Closed: only what was never produced comes back.
	closed = frappe.db.sql(
		"""
		select wo.production_plan, wo.qty, wo.produced_qty, ifnull(wo.pieces, 0) as pieces,
			ifnull(wo.completed_pcs, 0) as completed_pcs
		from `tabWork Order` wo
		where wo.sales_order_item = %s
			and wo.docstatus = 1
			and wo.status = 'Closed'
			and ifnull(wo.production_plan, '') != ''
			and ifnull(wo.production_plan_sub_assembly_item, '') = ''
		""",
		sales_order_item,
		as_dict=True,
	)
	for wo in closed:
		if wo.production_plan in combined:
			continue
		out.closed_qty += max(0.0, flt(wo.qty) - flt(wo.produced_qty))
		if flt(wo.pieces) > 0:
			out.closed_pieces += max(0.0, flt(wo.pieces) - flt(wo.completed_pcs))

	# Cancelled: per plan row, capped by what that row has not re-ordered.
	cancelled = frappe.db.sql(
		"""
		select wo.production_plan as pp, wo.production_plan_item as ppi,
			sum(wo.qty) as qty, sum(ifnull(wo.pieces, 0)) as pieces
		from `tabWork Order` wo
		inner join `tabProduction Plan` pp on pp.name = wo.production_plan
		where wo.sales_order_item = %s
			and wo.docstatus = 2
			and pp.docstatus = 1
			and ifnull(wo.production_plan_item, '') != ''
			and ifnull(wo.production_plan_sub_assembly_item, '') = ''
		group by wo.production_plan, wo.production_plan_item
		""",
		sales_order_item,
		as_dict=True,
	)
	for row in cancelled:
		if row.pp in combined:
			continue
		rel = get_plan_row_cancel_release(row.ppi, cancelled_qty=row.qty, cancelled_pieces=row.pieces)
		out.cancelled_qty += rel.qty
		out.cancelled_pieces += rel.pieces

	out.qty = out.closed_qty + out.cancelled_qty
	out.pieces = out.closed_pieces + out.cancelled_pieces
	return out


def get_plan_row_cancel_release(production_plan_item, cancelled_qty=None, cancelled_pieces=None, exclude_work_order=None):
	"""What a plan row gave back through cancelled Work Orders.

	min(cancelled, planned - still ordered). ``exclude_work_order`` leaves a
	Work Order being validated out of "still ordered".
	"""
	out = frappe._dict(qty=0.0, pieces=0.0)
	ppi = frappe.db.get_value(
		"Production Plan Item", production_plan_item, ["planned_qty", "pieces"], as_dict=True
	)
	if not ppi:
		return out
	if cancelled_qty is None:
		cancelled_qty, cancelled_pieces = frappe.db.sql(
			"""
			select ifnull(sum(qty), 0), ifnull(sum(ifnull(pieces, 0)), 0) from `tabWork Order`
			where production_plan_item = %s and docstatus = 2
			""",
			production_plan_item,
		)[0]
	ordered_qty, ordered_pieces = frappe.db.sql(
		"""
		select ifnull(sum(qty), 0), ifnull(sum(ifnull(pieces, 0)), 0) from `tabWork Order`
		where production_plan_item = %s and docstatus = 1 and name != %s
		""",
		(production_plan_item, exclude_work_order or ""),
	)[0]
	out.qty = min(flt(cancelled_qty), max(0.0, flt(ppi.planned_qty) - flt(ordered_qty)))
	if flt(ppi.pieces) > 0 and flt(cancelled_pieces) > 0:
		out.pieces = min(flt(cancelled_pieces), max(0.0, flt(ppi.pieces) - flt(ordered_pieces)))
	return out


def get_given_away(sales_order_item):
	"""Production stock of this line moved to other parties (submitted transfers)."""
	out = frappe._dict(qty=0.0, pieces=0.0)
	if not sales_order_item or not frappe.db.table_exists("Party Transfer Item"):
		return out
	row = frappe.db.sql(
		"""
		select sum(pti.transfer_qty), sum(pti.transfer_pieces)
		from `tabParty Transfer Item` pti
		inner join `tabParty Transfer` pt on pt.name = pti.parent
		where pti.from_sales_order_item = %s
			and pt.docstatus = 1
			and pti.source_type = 'Production'
		""",
		sales_order_item,
	)
	if row:
		out.qty = flt(row[0][0])
		out.pieces = flt(row[0][1])
	return out


def get_production_coverage(sales_order_item):
	"""Production reservations still held by the line, plus what they delivered."""
	row = frappe.db.sql(
		f"""
		select ifnull(sum(reserved_qty - delivered_qty), 0), ifnull(sum(delivered_qty), 0)
		from `tabStock Reservation Entry`
		where voucher_type = 'Sales Order' and voucher_detail_no = %s and docstatus = 1
			and from_voucher_type in ({", ".join(frappe.db.escape(s) for s in PRODUCTION_SOURCES)})
		""",
		sales_order_item,
	)[0]
	return flt(row[0]), flt(row[1])


def effective_given(given, planned_after_release, production_open, production_delivered):
	"""Part of the given-away production that takes the line below its plan.

	Production held or delivered + given away = what was produced for the line
	and reserved. Anything above the (released-adjusted) plan was surplus:
	giving surplus away opens nothing.

	>>> effective_given(5, 100, 100, 0)        # 105 made, 5 surplus given
	0
	>>> effective_given(20, 100, 80, 0)        # 100 made, 20 given
	20
	"""
	given = flt(given)
	if given <= 0:
		return 0.0
	surplus = max(0.0, flt(production_open) + flt(production_delivered) + given - flt(planned_after_release))
	return max(0.0, given - surplus)


def get_effective_planned(sales_order_item, production_plan_qty=None, production_plan_pieces=None):
	"""Planned quantity and pieces still standing behind this line."""
	cache = frappe.flags.get("pp_demand_cache")
	if cache is not None and sales_order_item in cache:
		return cache[sales_order_item]

	if production_plan_qty is None or production_plan_pieces is None:
		vals = frappe.db.get_value(
			"Sales Order Item", sales_order_item, ["production_plan_qty", "production_plan_pieces"], as_dict=True
		) or frappe._dict()
		if production_plan_qty is None:
			production_plan_qty = vals.get("production_plan_qty")
		if production_plan_pieces is None:
			production_plan_pieces = vals.get("production_plan_pieces")
	planned_qty, planned_pieces = flt(production_plan_qty), flt(production_plan_pieces)

	reduced = frappe.flags.get("pp_reduced_lines")
	if reduced is not None and sales_order_item not in reduced:
		out = frappe._dict(qty=planned_qty, pieces=planned_pieces, released=frappe._dict(qty=0.0, pieces=0.0),
			given=frappe._dict(qty=0.0, pieces=0.0))
	else:
		released = get_work_order_release(sales_order_item)
		given_raw = get_given_away(sales_order_item)
		given = frappe._dict(qty=0.0, pieces=0.0)
		if given_raw.qty > QTY_EPSILON:
			prod_open, prod_delivered = get_production_coverage(sales_order_item)
			given.qty = effective_given(given_raw.qty, planned_qty - released.qty, prod_open, prod_delivered)
			if given_raw.pieces:
				given.pieces = given_raw.pieces * (given.qty / given_raw.qty)
		out = frappe._dict(
			qty=max(0.0, flt(planned_qty - released.qty - given.qty, 6)),
			pieces=max(0.0, flt(planned_pieces - released.pieces - given.pieces, 6)),
			released=released,
			given=given,
		)
	if cache is not None:
		cache[sales_order_item] = out
	return out


# Rejected production (team answer PS1, 30 Nov 2026, MAD-045; team feedback
# 11, 2.3, MAD-200): the line's own production sent to a rejected warehouse
# goes back to the line's pending, in qty and pieces, so a new Production Plan
# can plan it again. Two ways in:
# * a Stock Transfer of the line's manufacture entry to a rejected warehouse
#   (from Quality Inspection, or later from Finished Goods once unreserved);
# * the Finish Work Order made it straight into a rejected warehouse.
# Read live from submitted documents: cancelling the Stock Transfer undoes it.
_REJECTED_BY_TRANSFER_SQL = """
	select wo.sales_order_item as line, ifnull(sti.batch, '') as batch, sum(sti.qty) as qty,
		sum(cast(ifnull(nullif(sti.pieces, ''), '0') as decimal(18, 6))) as pieces,
		sum(case when ifnull(sti.batch, '') != '' and exists (
			{returned_before}
		) then sti.qty else 0 end) as qty_after_return,
		max(ifnull(({returned_qty_before}), 0)) as returned_before
	from `tabStock Transfer Item` sti
	inner join `tabStock Transfer` st on st.name = sti.parent and st.docstatus = 1
	inner join `tabStock Entry` se on se.name = sti.source_document_name
		and se.docstatus = 1 and se.purpose = 'Manufacture'
	inner join `tabWork Order` wo on wo.name = se.work_order
		and ifnull(wo.production_plan_sub_assembly_item, '') = ''
	inner join `tabWarehouse` w
		on w.name = ifnull(nullif(sti.target_warehouse, ''), st.target_warehouse)
		and w.is_rejected_warehouse = 1
	{join_open}
	where sti.source_document_type = 'Stock Entry'
		and sti.item_code = wo.production_item
		and ifnull(wo.sales_order_item, '') != ''
		{cond}
	group by wo.sales_order_item, ifnull(sti.batch, '')
"""

# A customer return of the batch booked before the transfer (MAD-119): that
# steel already went back to the plan as a return, so moving it on to a
# rejected warehouse later must not add it a second time.
_RETURN_OF_BATCH_BEFORE = """
	from `tabSerial and Batch Entry` rsbe
	inner join `tabSerial and Batch Bundle` rsbb on rsbb.name = rsbe.parent
	where rsbe.batch_no = sti.batch
		and rsbb.docstatus = 1 and rsbb.is_cancelled = 0
		and rsbb.type_of_transaction = 'Inward'
		and rsbb.voucher_type in ('Delivery Note', 'Sales Invoice')
		and rsbb.creation < st.modified
"""

_REJECTED_AT_MILL_SQL = """
	select wo.sales_order_item as line, sum(sed.transfer_qty) as qty, sum(ifnull(sed.pieces, 0)) as pieces
	from `tabStock Entry Detail` sed
	inner join `tabStock Entry` se on se.name = sed.parent
		and se.docstatus = 1 and se.purpose = 'Manufacture'
	inner join `tabWork Order` wo on wo.name = se.work_order
		and ifnull(wo.production_plan_sub_assembly_item, '') = ''
	inner join `tabWarehouse` w on w.name = sed.t_warehouse and w.is_rejected_warehouse = 1
	{join_open}
	where sed.is_finished_item = 1
		and sed.item_code = wo.production_item
		and ifnull(wo.sales_order_item, '') != ''
		{cond}
	group by wo.sales_order_item
"""

_OPEN_ORDER_JOIN = """inner join `tabSales Order` so on so.name = wo.sales_order
	and so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'Cancelled')"""


def _rejected_rows(sales_order_items=None, open_orders_only=False):
	"""{line: _dict(qty, pieces)} of rejected production, by line."""
	params = {}
	cond = ""
	if sales_order_items is not None:
		if not sales_order_items:
			return {}
		params["lines"] = tuple(sales_order_items)
		cond = "and wo.sales_order_item in %(lines)s"
	join_open = _OPEN_ORDER_JOIN if open_orders_only else ""
	out = {}
	by_transfer = _REJECTED_BY_TRANSFER_SQL.format(
		join_open=join_open,
		cond=cond,
		returned_before="select 1" + _RETURN_OF_BATCH_BEFORE,
		returned_qty_before="select sum(abs(rsbe.qty))" + _RETURN_OF_BATCH_BEFORE,
	)
	for query in (by_transfer, _REJECTED_AT_MILL_SQL.format(join_open=join_open, cond=cond)):
		for r in frappe.db.sql(query, params, as_dict=True):
			qty, pieces = flt(r.qty), flt(r.pieces)
			# A returned batch moved on to Rejected is counted as the return
			# (get_returned_to_plan), up to what came back (MAD-119).
			again = min(flt(r.get("qty_after_return")), flt(r.get("returned_before")))
			if again > 0 and qty > 0:
				pieces -= pieces * min(1, again / qty)
				qty -= again
			cur = out.setdefault(r.line, frappe._dict(qty=0.0, pieces=0.0))
			cur.qty += max(0.0, qty)
			cur.pieces += max(0.0, pieces)
	return out


def get_rejected_production(sales_order_item):
	"""Qty and pieces of the line's own production sent to a rejected warehouse.

	Only production of Work Orders made for this line (same item) counts:
	stock reserved from elsewhere and rejected in QC gives its reservation
	back instead, which already reopens the line.
	"""
	empty = frappe._dict(qty=0.0, pieces=0.0)
	if not sales_order_item:
		return empty
	reduced = frappe.flags.get("pp_reduced_lines")
	if reduced is not None and sales_order_item not in reduced:
		return empty
	cache = frappe.flags.get("pp_demand_cache")
	key = ("rejected", sales_order_item)
	if cache is not None and key in cache:
		return cache[key]
	out = _rejected_rows([sales_order_item]).get(sales_order_item) or empty
	out = frappe._dict(qty=flt(out.qty, 6), pieces=flt(out.pieces, 6))
	if cache is not None:
		cache[key] = out
	return out


def lines_with_planned_reductions(sales_order_items=None, open_orders_only=False):
	"""SO line names that have a Work Order release, a production transfer-out,
	rejected production or a customer return.

	Used to widen the Production Plan's SQL pre-filters, which only look at
	``qty > production_plan_qty`` / ``qty > work_order_qty``.
	"""
	params = {}
	cond_wo = cond_pt = ""
	if sales_order_items is not None:
		if not sales_order_items:
			return set()
		params["lines"] = tuple(sales_order_items)
		cond_wo = "and wo.sales_order_item in %(lines)s"
		cond_pt = "and pti.from_sales_order_item in %(lines)s"
	join_open_wo = join_open_pt = ""
	if open_orders_only:
		join_open_wo = """inner join `tabSales Order` so on so.name = wo.sales_order
			and so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'Cancelled')"""
		join_open_pt = """inner join `tabSales Order` so on so.name = pti.from_sales_order
			and so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'Cancelled')"""

	names = set(
		frappe.db.sql_list(
			f"""
			select distinct wo.sales_order_item from `tabWork Order` wo
			{join_open_wo}
			where ifnull(wo.sales_order_item, '') != ''
				and ifnull(wo.production_plan, '') != ''
				and ((wo.docstatus = 1 and wo.status = 'Closed') or wo.docstatus = 2)
				{cond_wo}
			""",
			params,
		)
	)
	if frappe.db.table_exists("Party Transfer Item"):
		names.update(
			frappe.db.sql_list(
				f"""
				select distinct pti.from_sales_order_item
				from `tabParty Transfer Item` pti
				inner join `tabParty Transfer` pt on pt.name = pti.parent
				{join_open_pt}
				where pt.docstatus = 1 and pti.source_type = 'Production'
					{cond_pt}
				""",
				params,
			)
		)
	names.update(
		line for line, r in _rejected_rows(sales_order_items, open_orders_only).items()
		if r.qty > QTY_EPSILON or r.pieces > 0
	)
	names.update(
		line for line, r in _returned_rows(sales_order_items, open_orders_only).items()
		if r.qty > QTY_EPSILON or r.pieces > 0
	)
	return names


# Customer returns (team feedback 12, MAD-119, 10 Dec 2026). The team: "it will
# be better if sale return qty fetched in the production plan and if we don't
# want to dispatch that then we will close the same in the sale order closure
# option." ERPNext lowers the line's Delivered Qty on a return, but a line its
# plan already covered stayed covered, so nothing came back to plan. What the
# customer returned is now added back, as rejected production is; Sales Order
# Close ends it (closed orders are never planned). Delivery Note returns and
# credit notes that move stock (not those made from a Delivery Note) count.
_RETURNED_BY_NOTE_SQL = """
	select dni.so_detail as line, sum(abs(dni.stock_qty)) as qty, sum(abs(ifnull(dni.pieces, 0))) as pieces
	from `tabDelivery Note Item` dni
	inner join `tabDelivery Note` dn on dn.name = dni.parent and dn.docstatus = 1 and dn.is_return = 1
	{join_open}
	where ifnull(dni.so_detail, '') != '' {cond}
	group by dni.so_detail
"""

_RETURNED_BY_INVOICE_SQL = """
	select dni.so_detail as line, sum(abs(dni.stock_qty)) as qty, sum(abs(ifnull(dni.pieces, 0))) as pieces
	from `tabSales Invoice Item` dni
	inner join `tabSales Invoice` dn on dn.name = dni.parent and dn.docstatus = 1 and dn.is_return = 1
		and dn.update_stock = 1
	{join_open}
	where ifnull(dni.so_detail, '') != '' and ifnull(dni.delivery_note, '') = '' {cond}
	group by dni.so_detail
"""

_RETURN_OPEN_ORDER_JOIN = """inner join `tabSales Order Item` rsoi on rsoi.name = dni.so_detail
	inner join `tabSales Order` so on so.name = rsoi.parent
		and so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'Cancelled')"""


def _returned_rows(sales_order_items=None, open_orders_only=False):
	"""{line: _dict(qty, pieces)} of what customers returned, by line."""
	params = {}
	cond = ""
	if sales_order_items is not None:
		if not sales_order_items:
			return {}
		params["lines"] = tuple(sales_order_items)
		cond = "and dni.so_detail in %(lines)s"
	join_open = _RETURN_OPEN_ORDER_JOIN if open_orders_only else ""
	queries = [_RETURNED_BY_NOTE_SQL]
	if frappe.db.has_column("Sales Invoice Item", "pieces"):
		queries.append(_RETURNED_BY_INVOICE_SQL)
	out = {}
	for query in queries:
		for r in frappe.db.sql(query.format(join_open=join_open, cond=cond), params, as_dict=True):
			cur = out.setdefault(r.line, frappe._dict(qty=0.0, pieces=0.0))
			cur.qty += flt(r.qty)
			cur.pieces += flt(r.pieces)
	return out


def get_returned_to_plan(sales_order_item):
	"""Qty (stock UOM) and pieces customers returned on the line (MAD-119).

	Added back to what the line still has to plan, never beyond what is left
	to deliver (production_plan.uncovered_for_production_plan). Cancelling the
	return takes it out again: only submitted returns are read.
	"""
	empty = frappe._dict(qty=0.0, pieces=0.0)
	if not sales_order_item:
		return empty
	reduced = frappe.flags.get("pp_reduced_lines")
	if reduced is not None and sales_order_item not in reduced:
		return empty
	cache = frappe.flags.get("pp_demand_cache")
	key = ("returned", sales_order_item)
	if cache is not None and key in cache:
		return cache[key]
	out = _returned_rows([sales_order_item]).get(sales_order_item) or empty
	out = frappe._dict(qty=flt(out.qty, 6), pieces=flt(out.pieces, 6))
	if cache is not None:
		cache[key] = out
	return out
