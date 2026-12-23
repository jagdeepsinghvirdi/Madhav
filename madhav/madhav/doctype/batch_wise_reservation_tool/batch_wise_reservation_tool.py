# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

import frappe
import json
import math
from frappe.model.document import Document
from frappe.utils import flt, cint, nowdate


def floor_qty(value, precision=3):
	factor = 10 ** precision
	return math.floor((flt(value) * factor) + 1e-6) / factor


# MAD-255: where For Mill (EXTRA) stock reserved for a line without QC goes.
FINISHED_GOODS_RD = "Finished Goods RD"


def finished_goods_rd_warehouse(company):
	return frappe.db.get_value(
		"Warehouse", {"warehouse_name": FINISHED_GOODS_RD, "company": company, "is_group": 0, "disabled": 0}, "name"
	)


# ---------------------------------------------------------------
# Shared calculation core (Phase 1). Every entry point - fetch,
# stage, submit - goes through get_reservation_ceiling() so the
# same numbers are used everywhere. is_tolerance is an EXPLICIT
# flag passed in, never inferred from warehouse (Phase 2).
# ---------------------------------------------------------------

def get_tolerance_warehouse(throw=True):
	warehouse = frappe.db.get_single_value("Stock Settings", "batch_reservation_tolerance_warehouse")
	if not warehouse and throw:
		frappe.throw(
			frappe._(
				"Please configure the Batch Reservation Tolerance Warehouse in Stock Settings "
				"before reserving tolerance quantity."
			)
		)
	return warehouse


def get_so_total_qty(sales_order):
	"""SO-wide qty in STOCK UOM (stock_qty already = qty * conversion_factor)."""
	return flt(
		frappe.db.sql(
			"select sum(stock_qty) from `tabSales Order Item` where parent=%s and docstatus=1",
			sales_order,
		)[0][0]
		or 0
	)


def get_tolerance_pool(sales_order):
	total_so_qty = get_so_total_qty(sales_order)
	tolerance_pct = flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance") or 0)
	return flt(total_so_qty * tolerance_pct / 100)


def _held(sales_order=None, sales_order_item=None, tolerance=None):
	"""Stock held in QC for the order / line and not reserved yet (MAD-134):
	counted wherever its reservation would be, so it can't be given twice."""
	from madhav.madhav.utils.qc_line import held_qty

	return held_qty(sales_order=sales_order, sales_order_item=sales_order_item, tolerance=tolerance)


def held_by_line(sales_order=None, sales_order_items=None):
	from madhav.madhav.utils import qc_line

	return qc_line.held_by_line(sales_order=sales_order, sales_order_items=sales_order_items)


def get_used_tolerance_qty(sales_order, exclude_sre=None):
	"""SO-wide tolerance already used, identified by custom_is_tolerance flag
	(NOT warehouse). Delivered tolerance SREs still count as used - the
	tolerance was already consumed, so we do NOT net delivered_qty here."""
	if not frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance"):
		return 0
	return flt(
		frappe.db.sql(
			"""
			select sum(reserved_qty) from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_no=%(so)s
				and docstatus=1
				and ifnull(custom_is_tolerance,0)=1
				and (%(exclude)s is null or name != %(exclude)s)
			""",
			{"so": sales_order, "exclude": exclude_sre},
		)[0][0]
		or 0
	) + _held(sales_order=sales_order, tolerance=1)


def get_active_tolerance_qty(sales_order, exclude_sre=None):
	"""SO-wide tolerance still RESERVED, net of what has been delivered.

	The counterpart to get_used_tolerance_qty(): that one answers "how much
	of the 20% pool has been spent" (gross), this one answers "how much
	tolerance stock is still committed but not yet shipped" - the figure
	that belongs next to a pending quantity.
	"""
	if not frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance"):
		return 0
	return flt(
		frappe.db.sql(
			"""
			select sum(reserved_qty - delivered_qty) from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_no=%(so)s
				and docstatus=1
				and ifnull(custom_is_tolerance,0)=1
				and (%(exclude)s is null or name != %(exclude)s)
			""",
			{"so": sales_order, "exclude": exclude_sre},
		)[0][0]
		or 0
	) + _held(sales_order=sales_order, tolerance=1)


def get_base_reserved_qty(sales_order_item, exclude_sre=None):
	"""Base (non-tolerance) qty already reserved against this SO line,
	from ANY source, netted against each SRE's own delivered_qty."""
	tolerance_filter = (
		"and ifnull(custom_is_tolerance,0)=0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)
	return flt(
		frappe.db.sql(
			f"""
			select sum(reserved_qty - delivered_qty) from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_detail_no=%(sod)s
				and docstatus=1
				{tolerance_filter}
				and (%(exclude)s is null or name != %(exclude)s)
			""",
			{"sod": sales_order_item, "exclude": exclude_sre},
		)[0][0]
		or 0
	) + _held(sales_order_item=sales_order_item, tolerance=0)


def get_so_base_reserved_qty(sales_order, exclude_sre=None):
	"""SO-wide base (non-tolerance) reserved qty, same definition as
	get_base_reserved_qty() but for every line of the Sales Order."""
	tolerance_filter = (
		"and ifnull(custom_is_tolerance,0)=0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)
	return flt(
		frappe.db.sql(
			f"""
			select sum(reserved_qty - delivered_qty) from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_no=%(so)s
				and docstatus=1
				{tolerance_filter}
				and (%(exclude)s is null or name != %(exclude)s)
			""",
			{"so": sales_order, "exclude": exclude_sre},
		)[0][0]
		or 0
	) + _held(sales_order=sales_order, tolerance=0)


def get_so_pending_stock_qty(sales_order):
	"""SO-wide undelivered qty in stock UOM."""
	return flt(
		frappe.db.sql(
			"""
			select sum(stock_qty - ifnull(delivered_qty,0) * ifnull(nullif(conversion_factor,0),1))
			from `tabSales Order Item` where parent=%s and docstatus=1
			""",
			sales_order,
		)[0][0]
		or 0
	)


def get_remaining_allowable_qty(sales_order, exclude_sre=None, already_staged_total_qty=0):
	"""The shared Sales Order level pool (CLAUDE.md section 10):

		remaining allowable = pending SO qty + tolerance pool
		                      - everything already reserved/produced

	Every active reservation counts, whatever created it (BWRT, FWO,
	Stock Transfer, Production) and whichever pool it was booked against,
	so an FWO can never silently eat the tolerance twice.
	"""
	total = get_so_pending_stock_qty(sales_order) + get_tolerance_pool(sales_order)
	# Both sides must be NET of delivered qty.  The pending figure above has
	# already had the delivered quantity taken out of it, so subtracting the
	# GROSS tolerance here charged every delivered tolerance unit twice: a
	# Sales Order with 0.059 delivered against its tolerance reported 0.360
	# remaining where the true figure is 0.419.  get_used_tolerance_qty stays
	# gross for the tolerance-pool question in get_remaining_tolerance_qty,
	# where consumed-and-delivered tolerance genuinely is spent.
	used = (
		get_so_base_reserved_qty(sales_order, exclude_sre=exclude_sre)
		+ get_active_tolerance_qty(sales_order, exclude_sre=exclude_sre)
	)
	return max(0, floor_qty(total - used - flt(already_staged_total_qty), 3))


def get_remaining_tolerance_qty(sales_order, exclude_sre=None, already_staged_tolerance_qty=0):
	"""Tolerance still unused in the shared SO-level pool.

	Tolerance is consumed either by an explicitly flagged tolerance SRE or
	by a base reservation that pushed its own SO line past the line's
	pending qty (older records, and base BWRT rows that legitimately dip
	into the shared pool).  Both are counted here so the pool cannot be
	spent twice.
	"""
	pool = get_tolerance_pool(sales_order)
	used = get_consumed_tolerance_qty(sales_order, exclude_sre=exclude_sre)
	return max(0, floor_qty(pool - used - flt(already_staged_tolerance_qty), 3))


def get_consumed_tolerance_qty(sales_order, exclude_sre=None):
	"""How much of the order's 20 % is used: tolerance reservations plus what
	base reservations put on a line beyond its ordered qty (see above)."""
	used = get_used_tolerance_qty(sales_order, exclude_sre=exclude_sre)

	# Overflow is measured GROSS against the line's ORDERED qty, never net
	# against its pending qty.  A line's pending figure drops for EVERY
	# delivery on that line - including one that shipped against a tolerance
	# reservation - which made an exactly-reserved line look over-reserved by
	# the delivered amount and wrongly burned that much tolerance a second
	# time.  Ordered qty vs gross base reservation is delivery-independent.
	#
	# Team feedback 9 (4 Dec 2026), point 6 / Q9-4: a line is also over its
	# order by what was DELIVERED above it.  QC lines are not reserved at
	# production and ship straight from accepted stock, so an over-delivery
	# there never used the 20 % (MU-SO26-00498 line 13: 18.879 delivered
	# against 18.105 ordered, no reservation; 117 lines on 37 open orders).
	# So the line's overflow is the larger of base reserved and delivered,
	# above the ordered qty.  Delivered is net of returns; what shipped
	# against a tolerance reservation is left out, because that reservation
	# is already counted above.
	lines = frappe.db.sql(
		"""
		select name, stock_qty as ordered,
			ifnull(delivered_qty, 0) * ifnull(nullif(conversion_factor, 0), 1) as delivered
		from `tabSales Order Item` where parent=%s and docstatus=1
		""",
		sales_order,
		as_dict=True,
	)
	delivered_on_tolerance = dict(
		frappe.db.sql(
			"""
			select voucher_detail_no, sum(delivered_qty)
			from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_no=%(so)s
				and docstatus=1 and ifnull(custom_is_tolerance,0)=1
			group by voucher_detail_no
			""",
			{"so": sales_order},
		)
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else []
	)
	reserved_by_line = dict(
		frappe.db.sql(
			f"""
			select voucher_detail_no, sum(reserved_qty)
			from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_no=%(so)s
				and docstatus=1
				{"and ifnull(custom_is_tolerance,0)=0" if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance") else ""}
				and (%(exclude)s is null or name != %(exclude)s)
			group by voucher_detail_no
			""",
			{"so": sales_order, "exclude": exclude_sre},
		)
		or []
	)
	# Stock held in QC for a line (MAD-134) counts as reserved on it.
	held = held_by_line(sales_order=sales_order)
	for line in lines:
		delivered = flt(line.delivered) - flt(delivered_on_tolerance.get(line.name))
		reserved = flt(reserved_by_line.get(line.name)) + flt((held.get(line.name) or {}).get("base"))
		overflow = max(reserved, delivered) - flt(line.ordered)
		if overflow > 0:
			used += overflow

	return flt(used)


def get_batch_available_qty(item_code, warehouse, batch_no, exclude_sre=None):
	"""Batch stock, filtered by warehouse on BOTH the actual-qty side and
	the reserved-qty side (Phase 1, point 4 - previously only the actual
	side was warehouse-filtered in some callers)."""
	# Per-batch qty from the matched entry: sle.actual_qty is the whole
	# bundle, so a multi-batch receipt otherwise credits every batch in it
	# with the other batches' stock.  Direction still comes from the SLE.
	actual_qty = flt(
		frappe.db.sql(
			"""
			select sum(sign(sle.actual_qty) * abs(sbe.qty))
			from `tabStock Ledger Entry` sle
			inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.item_code=%(item_code)s and sle.warehouse=%(warehouse)s
				and sle.is_cancelled=0 and sbe.batch_no=%(batch_no)s
			""",
			{"item_code": item_code, "warehouse": warehouse, "batch_no": batch_no},
		)[0][0]
		or 0
	)

	reserved_qty = flt(
		frappe.db.sql(
			"""
			select sum(sbe.qty - ifnull(sbe.delivered_qty, 0))
			from `tabStock Reservation Entry` sre
			inner join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
			where sre.docstatus=1
				and sre.status in ('Reserved','Partially Reserved','Partially Delivered')
				and sre.item_code=%(item_code)s and sre.warehouse=%(warehouse)s
				and sbe.batch_no=%(batch_no)s
				and (%(exclude)s is null or sre.name != %(exclude)s)
			""",
			{"item_code": item_code, "warehouse": warehouse, "batch_no": batch_no, "exclude": exclude_sre},
		)[0][0]
		or 0
	)
	# Held in QC for an order line, not reserved yet (MAD-134): not free.
	from madhav.madhav.utils.qc_line import held_batch_map

	reserved_qty += flt((held_batch_map(warehouse, [batch_no]).get(batch_no) or {}).get("qty"))

	return max(0, floor_qty(actual_qty - reserved_qty, 3))


def batch_piece_limit(batch_no, available_qty):
	"""Physical pieces still free on a batch, never above Batch.pieces.

	Scaling available qty against Batch.batch_qty used to round 31.7 up to
	32 and reserve one piece the batch does not have.
	"""
	if not batch_no:
		return 0
	batch = frappe.db.get_value(
		"Batch", batch_no, ["pieces", "batch_qty"], as_dict=True
	)
	if not batch:
		return 0
	physical = cint(batch.pieces)
	if physical <= 0:
		return 0
	basis = flt(batch.batch_qty)
	if basis <= 0 or flt(available_qty) <= 0:
		return physical
	scaled = int(round(physical * flt(available_qty) / basis))
	return max(0, min(scaled, physical))


def calc_proportional_pieces(reserve_qty, batch_no):
	"""Whole pieces for the quantity actually reserved.

	Uses the batch's own piece count, scaled to the reserved share, and
	never rounds that count up by one. Weight is only a fallback when the
	batch has no piece count, and that fallback rounds to the nearest
	piece instead of ceiling.
	"""
	from madhav.madhav.utils.stock_piece_utils import qty_from_pieces

	batch = frappe.db.get_value(
		"Batch", batch_no,
		["pieces", "batch_qty", "average_length", "section_weight"],
		as_dict=True,
	)
	if not batch:
		return 0

	physical = cint(batch.pieces)
	basis = flt(batch.batch_qty)
	reserve_qty = flt(reserve_qty)
	if physical > 0 and basis > 0 and reserve_qty > 0:
		if reserve_qty + 0.0001 >= basis:
			return physical
		return max(0, min(int(round(physical * reserve_qty / basis)), physical))

	length = flt(batch.average_length)
	section_weight = flt(batch.section_weight)
	if not length or not section_weight or reserve_qty <= 0:
		return physical
	raw = reserve_qty / qty_from_pieces(1, length, section_weight)
	pieces = max(0, int(round(raw)))
	if physical > 0:
		return min(pieces, physical)
	return pieces


def pieces_for_capped_qty(qty, batch_no, available_qty):
	"""Whole pieces of ``qty`` from a batch, at the weight per piece of what is
	free on it (free qty / free pieces): the nearest piece, all free pieces
	for all the free qty. The reverse of ``qty_for_pieces``. Without a free
	piece count, the batch's own count (``calc_proportional_pieces``).
	"""
	qty = flt(qty)
	available_qty = flt(available_qty)
	available_pieces = batch_piece_limit(batch_no, available_qty) if available_qty > 0 else 0
	if qty <= 0:
		return 0
	if available_pieces <= 0 or available_qty <= 0:
		return calc_proportional_pieces(qty, batch_no)
	if qty + 0.0005 >= available_qty:
		return available_pieces
	return max(0, min(int(round(available_pieces * qty / available_qty)), available_pieces))


def qty_for_pieces(pieces, available_qty, available_pieces):
	"""Tonnes for ``pieces`` of a batch, at the batch's own weight per piece.

	Team feedback 7, BWRT 3: changing the pieces must change the qty. The
	weight per piece is what the batch actually holds (free qty ÷ free
	pieces), the same basis ``calc_proportional_pieces`` uses the other way.
	All pieces give the whole free qty, so no rounding is left over.
	Rounded down to 3 decimals so two parts of one batch never add up to
	more than it has. The form does the same sum (``bwrt_qty_for_pieces``).
	"""
	pieces = cint(pieces)
	available_pieces = cint(available_pieces)
	available_qty = flt(available_qty)
	if pieces <= 0 or available_pieces <= 0 or available_qty <= 0:
		return 0
	if pieces >= available_pieces:
		return floor_qty(available_qty, 3)
	return floor_qty(available_qty * pieces / available_pieces, 3)


def pieces_out_of_step(qty, pieces, available_qty, available_pieces):
	"""The qty ``pieces`` should weigh, when ``qty`` is more than half a
	piece away from it; ``None`` when they agree.

	Half a piece is the rounding the qty -> pieces direction already
	allows, so any qty typed with its rounded pieces still passes. No
	check without pieces (the server works them out from the qty) or when
	the batch has no piece count.
	"""
	pieces = cint(pieces)
	available_pieces = cint(available_pieces)
	available_qty = flt(available_qty)
	if pieces <= 0 or available_pieces <= 0 or available_qty <= 0:
		return None
	expected = qty_for_pieces(pieces, available_qty, available_pieces)
	half_piece = available_qty / available_pieces / 2
	if abs(flt(qty) - expected) > half_piece + 0.0005:
		return expected
	return None


def throw_if_pieces_out_of_step(qty, pieces, batch_no, available_qty, available_pieces, idx=None):
	expected = pieces_out_of_step(qty, pieces, available_qty, available_pieces)
	if expected is None:
		return
	prefix = frappe._("Row #{0}: ").format(idx) if idx else ""
	frappe.throw(
		prefix
		+ frappe._(
			"{0} pieces of Batch {1} weigh about {2}, not {3} (the batch has {4} pieces, {5} free). "
			"Change the pieces or the qty so they match."
		).format(
			cint(pieces), frappe.bold(batch_no), expected, flt(qty, 3),
			cint(available_pieces), flt(available_qty, 3),
		),
		title=frappe._("Pieces and Qty do not match"),
	)


def remaining_qty_within_production_plan_bucket(
	pending_stock_qty, production_plan_qty, base_reserved_qty, already_staged_qty=0
):
	"""Base qty still reservable when Production Plans own a bucket on the SO.

	SO 140, submitted PP 60, reserved 39.120 → 20.880 left for the next BWRT
	against that plan. The unplanned 80 stays for a new Production Plan, not
	for this reservation fetch. With no submitted plan yet, the full
	pending-minus-reserved line balance is allowed (legacy / pre-PP reserve).
	"""
	reserved = flt(base_reserved_qty) + flt(already_staged_qty)
	line_left = max(0, flt(pending_stock_qty) - reserved)
	planned = flt(production_plan_qty)
	if planned <= 0:
		return line_left
	planned_left = max(0, planned - reserved)
	return min(line_left, planned_left)


def get_so_line_allowance(
	sales_order, sales_order_item, is_tolerance=0, exclude_sre=None,
	already_staged_qty=0, already_staged_tolerance_qty=0, already_staged_total_qty=0,
	so_cache=None,
):
	"""How much may still be reserved against one SO line, shared-pool aware.

	A base reservation may use what is left of its own line PLUS whatever is
	left of the SO-wide tolerance pool, and is then capped by the SO-wide
	remaining allowable qty so the pool can never be spent twice:

		remaining allowable = pending SO qty + tolerance - already reserved

	When submitted Production Plans have allocated ``production_plan_qty``,
	base reservations only fill that planned bucket (planned − reserved) so
	the unplanned balance stays free for the next Production Plan.

	This is what keeps BWRT usable after an FWO: the FWO consumes the line's
	own base qty, but the shared tolerance it did not touch stays available.
	"""
	# so_cache lets a caller that walks many lines of the same Sales Order
	# (the BWRT item fetch) resolve the SO-wide figures once instead of once
	# per line.  Only valid while nothing changes, i.e. within one read.
	cache_key = (sales_order, exclude_sre, flt(already_staged_tolerance_qty), flt(already_staged_total_qty))
	if so_cache is not None and cache_key in so_cache:
		tolerance_remaining, so_remaining = so_cache[cache_key]
	else:
		tolerance_remaining = get_remaining_tolerance_qty(
			sales_order, exclude_sre=exclude_sre,
			already_staged_tolerance_qty=already_staged_tolerance_qty,
		)
		so_remaining = get_remaining_allowable_qty(
			sales_order, exclude_sre=exclude_sre,
			already_staged_total_qty=already_staged_total_qty,
		)
		if so_cache is not None:
			so_cache[cache_key] = (tolerance_remaining, so_remaining)

	if cint(is_tolerance):
		return max(0, floor_qty(min(tolerance_remaining, so_remaining), 3))

	so_item = frappe.db.get_value(
		"Sales Order Item",
		sales_order_item,
		[
			"stock_qty",
			"qty",
			"conversion_factor",
			"delivered_qty",
			"production_plan_qty",
		],
		as_dict=True,
	) or frappe._dict()
	conversion_factor = flt(so_item.conversion_factor) or 1
	pending_stock_qty = (
		(flt(so_item.stock_qty) or flt(so_item.qty) * conversion_factor)
		- flt(so_item.delivered_qty) * conversion_factor
	)
	base_reserved = get_base_reserved_qty(sales_order_item, exclude_sre=exclude_sre)
	line_remaining = floor_qty(
		remaining_qty_within_production_plan_bucket(
			pending_stock_qty,
			# Production Plan "For Mill Stock" (team feedback 11, C4): the planner
			# covers part of what the new plan would roll, not only earlier plans.
			0 if frappe.flags.get("reserve_outside_plan_bucket") else so_item.get("production_plan_qty"),
			base_reserved,
			already_staged_qty=already_staged_qty,
		),
		3,
	)

	return max(0, floor_qty(min(line_remaining + tolerance_remaining, so_remaining), 3))


# Sales Order length window Party Transfer marks other lengths with
# (±2 on Sales Order Item.length_size).
SO_LENGTH_TOLERANCE = 2


def get_so_length_window(sales_order_item):
	"""Return (min_length, max_length, so_length) for SO-line reservation checks.

	When the Sales Order line has no length_size, returns (None, None, 0) so
	callers can skip the check rather than block reservation. Also on F/L /
	T/L lines and lines with Variation Allowed: they take any length (team
	feedback 12, MAD-181 / MAD-197).
	"""
	from madhav.madhav.utils.assorted_length import line_takes_any_length

	if not sales_order_item or not frappe.db.has_column("Sales Order Item", "length_size"):
		return None, None, 0

	so_length = flt(frappe.db.get_value("Sales Order Item", sales_order_item, "length_size") or 0)
	if so_length <= 0:
		return None, None, 0
	if line_takes_any_length(sales_order_item):
		return None, None, so_length

	return (
		so_length - SO_LENGTH_TOLERANCE,
		so_length + SO_LENGTH_TOLERANCE,
		so_length,
	)


def get_auto_reserve_length_window(sales_order_item):
	"""(min_length, max_length, so_length) for the automatic reservation of the
	order's own production (Finish Work Order / Stock Transfer).

	Team feedback 9 (4 Dec 2026), Q9-1b: the exact ordered length, like the
	Reserve button; any length on an F/L or T/L line (min/max None; team
	feedback 12, MAD-181: no range). A Finish Work Order row with Variation
	takes any length too (finish_work_order.row_takes_any_length).
	Party Transfer keeps get_so_length_window (± 2 m).
	"""
	from madhav.madhav.monkey_patch.stock_reservation_entry import EXACT_LENGTH_TOLERANCE
	from madhav.madhav.utils.assorted_length import is_assorted

	if not sales_order_item or not frappe.db.has_column("Sales Order Item", "length_size"):
		return None, None, 0
	line = frappe.db.get_value(
		"Sales Order Item", sales_order_item, ["length_size", "assorted_length"], as_dict=True
	) or frappe._dict()
	so_length = flt(line.get("length_size"))
	if so_length <= 0 or is_assorted(line.get("assorted_length")):
		return None, None, so_length
	# Round / Flat trading items sold by weight only have no length (team, 21 Dec 2026).
	from madhav.madhav.utils import weight_only

	if weight_only.line_is_weight_only(sales_order_item):
		return None, None, so_length
	return so_length - EXACT_LENGTH_TOLERANCE, so_length + EXACT_LENGTH_TOLERANCE, so_length


def resolve_reservation_length(length=None, batch_no=None):
	"""Prefer the explicit row length, else Batch.average_length."""
	resolved = flt(length)
	if resolved > 0:
		return resolved
	if batch_no:
		return flt(frappe.db.get_value("Batch", batch_no, "average_length") or 0)
	return 0


def validate_length_for_so_reservation(
	sales_order_item,
	length,
	sales_order=None,
	item_code=None,
	batch_no=None,
):
	"""Block SO reservation when the length is not the Sales Order line's
	(exact; any length on F/L / T/L lines; team feedback 9, Q9-1b). Not
	called for a Finish Work Order row with Variation (team feedback 12).

	Throws a clear ValidationError so Stock Transfer / FWO submit cannot
	silently reserve the wrong length against the Sales Order.
	"""
	min_length, max_length, so_length = get_auto_reserve_length_window(sales_order_item)
	if min_length is None:
		return

	resolved_length = resolve_reservation_length(length=length, batch_no=batch_no)
	if resolved_length <= 0:
		frappe.throw(
			frappe._(
				"Cannot reserve against Sales Order {0}: length is missing for item {1}. "
				"Sales Order length is {2}."
			).format(
				frappe.bold(sales_order or ""),
				frappe.bold(item_code or ""),
				frappe.bold(so_length),
			)
		)

	if resolved_length < min_length or resolved_length > max_length:
		frappe.throw(
			frappe._(
				"Cannot reserve against Sales Order {0}: length {1} for item {2} "
				"is not the Sales Order length {3}. If the order takes another length, "
				"tick Variation Allowed on the order line; otherwise make the row unplanned."
			).format(
				frappe.bold(sales_order or ""),
				frappe.bold(resolved_length),
				frappe.bold(item_code or ""),
				frappe.bold(so_length),
			)
		)


def get_auto_reserve_available_qty(sales_order, exclude_sre=None):
	"""Qty still available for FWO / Stock Transfer auto-reservation.

	Client-confirmed Stock Settings rule:

		Maximum Total Reserved Qty
		  = Total Sales Order Quantity
		    + Over Reservation Allowance %
		  = so_total × (1 + Stock Settings.over_reservation_allowance / 100)

	Example (allowance = 20%): SO total 100 → max reserved 120.

	Whatever value is configured under Stock Settings → Stock Reservation →
	Over Reservation Allowance is applied. Already-reserved qty against the
	Sales Order (all sources, net of delivered) is subtracted so the cap
	cannot be exceeded.
	"""
	if not sales_order:
		return 0

	over_pct = flt(
		frappe.db.get_single_value("Stock Settings", "over_reservation_allowance") or 0
	)
	so_total = get_so_total_qty(sales_order)
	# Total SO Qty + configured Over Reservation Allowance %
	max_reserved_qty = floor_qty(so_total * (1 + over_pct / 100), 3)
	already_reserved = flt(
		frappe.db.sql(
			"""
			select coalesce(sum(reserved_qty - ifnull(delivered_qty, 0)), 0)
			from `tabStock Reservation Entry`
			where voucher_type = 'Sales Order'
				and voucher_no = %s
				and docstatus = 1
				and (%s is null or name != %s)
			""",
			(sales_order, exclude_sre, exclude_sre),
		)[0][0]
	) + _held(sales_order=sales_order)
	return max(0, floor_qty(max_reserved_qty - already_reserved, 3))


def get_reservation_ceiling(
	item_code, warehouse, sales_order, sales_order_item, is_tolerance,
	batch_no=None, exclude_sre=None, already_staged_qty=0, already_staged_tolerance_qty=0,
	already_staged_total_qty=0,
):
	"""Single source of truth: min(SO-line availability, batch+warehouse
	availability, item+warehouse availability). Used by fetch, stage,
	and submit alike (Phase 1)."""
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	so_item = frappe.db.get_value(
		"Sales Order Item", sales_order_item,
		["name", "qty", "delivered_qty", "pieces", "conversion_factor", "stock_qty"],
		as_dict=True,
	)
	if not so_item:
		frappe.throw(frappe._("Sales Order Item {0} not found.").format(sales_order_item))

	conversion_factor = flt(so_item.conversion_factor) or 1
	delivered_stock_qty = flt(so_item.delivered_qty) * conversion_factor
	pending_stock_qty = flt(so_item.stock_qty) - delivered_stock_qty

	is_tolerance = cint(is_tolerance)

	so_available_qty = get_so_line_allowance(
		sales_order, sales_order_item, is_tolerance=is_tolerance, exclude_sre=exclude_sre,
		already_staged_qty=already_staged_qty,
		already_staged_tolerance_qty=already_staged_tolerance_qty,
		already_staged_total_qty=already_staged_total_qty,
	)

	batch_available_qty = None
	if batch_no:
		batch_available_qty = get_batch_available_qty(item_code, warehouse, batch_no, exclude_sre=exclude_sre)

	item_level_available_qty = floor_qty(
		get_available_qty_to_reserve(item_code, warehouse, ignore_sre=exclude_sre), 3
	)

	candidates = [so_available_qty, item_level_available_qty]
	if batch_available_qty is not None:
		candidates.append(batch_available_qty)

	allowed_qty = max(0, floor_qty(min(candidates), 3))

	return frappe._dict({
		"so_item": so_item,
		"pending_stock_qty": pending_stock_qty,
		"so_available_qty": so_available_qty,
		"batch_available_qty": batch_available_qty,
		"item_level_available_qty": item_level_available_qty,
		"allowed_qty": allowed_qty,
	})


class BatchWiseReservationTool(Document):
	def on_submit(self):
		self.create_stock_reservationentries()

	def before_cancel(self):
		# on_cancel cancels the reservations and the move to QC itself, in
		# the right order (team feedback 7, Q5); the link check must not.
		self.ignore_linked_doctypes = ["Stock Reservation Entry", "Stock Entry"]
		# Before the cancel is written: a Stock Transfer that accepted or
		# rejected this tool's stock in QC must be cancelled first.
		from madhav.madhav.utils.qc_line import throw_if_decided

		throw_if_decided(self.doctype, self.name)

	def on_cancel(self):
		from madhav.madhav.utils.qc_line import cancel_qc_moves

		self.cancel_stock_reservation_entries()
		# Not yet inspected: the stock goes back where it was reserved from.
		cancel_qc_moves(self.doctype, self.name)

	def validate(self):
		from madhav.madhav.utils.extra_production import refuse_reservation_in_tool

		refuse_reservation_in_tool(self)
		self._validate_reservation_within_batch()
		self._validate_pieces_match_qty()
		self._validate_qc_lines_not_from_qc_warehouse()

	def _validate_qc_lines_not_from_qc_warehouse(self):
		"""MAD-134: a QC line is reserved only after QC acceptance; stock
		already in Quality Inspection can't be held for it from there."""
		from madhav.madhav.utils.qc_line import refuse_qc_line_from_qc_warehouse

		for row in self.get("reservation_batches") or []:
			if row.sales_order_item:
				refuse_qc_line_from_qc_warehouse(
					row.sales_order_item, row.source_warehouse or self.warehouse, row.sales_order, idx=row.idx
				)

	def _validate_pieces_match_qty(self):
		"""BWRT 3: a staged row's pieces and qty must agree, whichever one
		was edited last (the form keeps them together; this is the guard)."""
		limits = {}
		for row in self.get("reservation_batches") or []:
			if not row.batch_no or not row.item_code or cint(row.reserved_pieces) <= 0:
				continue
			warehouse = row.source_warehouse or self.warehouse
			key = (row.item_code, warehouse, row.batch_no)
			if key not in limits:
				available_qty = get_batch_available_qty(row.item_code, warehouse, row.batch_no)
				limits[key] = (available_qty, batch_piece_limit(row.batch_no, available_qty))
			available_qty, available_pieces = limits[key]
			throw_if_pieces_out_of_step(
				row.reserved_qty, row.reserved_pieces, row.batch_no, available_qty, available_pieces,
				idx=row.idx,
			)

	def _validate_reservation_within_batch(self):
		"""Staged qty and pieces cannot exceed what the batch still holds."""
		totals = {}
		for row in self.get("reservation_batches") or []:
			if not row.batch_no or not row.item_code:
				continue
			warehouse = row.source_warehouse or self.warehouse
			key = (row.item_code, warehouse, row.batch_no)
			bucket = totals.setdefault(key, {"qty": 0, "pieces": 0, "idx": row.idx})
			bucket["qty"] += flt(row.reserved_qty)
			bucket["pieces"] += cint(row.reserved_pieces)

		for (item_code, warehouse, batch_no), bucket in totals.items():
			available_qty = get_batch_available_qty(item_code, warehouse, batch_no)
			if bucket["qty"] > flt(available_qty) + 0.0001:
				frappe.throw(
					frappe._(
						"Row #{0}: Reserved Qty {1} is more than Batch {2} has available ({3})."
					).format(bucket["idx"], bucket["qty"], frappe.bold(batch_no), available_qty)
				)
			piece_cap = batch_piece_limit(batch_no, available_qty)
			if piece_cap and bucket["pieces"] > piece_cap:
				frappe.throw(
					frappe._(
						"Row #{0}: Reserved Pieces {1} are more than Batch {2} has ({3})."
					).format(bucket["idx"], bucket["pieces"], frappe.bold(batch_no), piece_cap)
				)

	def create_stock_reservationentries(self):
		if not self.reservation_batches:
			frappe.throw(frappe._("No reservation batches found. Please add batch reservations before submitting."))

		self._reservation_warnings = []
		self._tolerance_pool_used = get_used_tolerance_qty(self.sales_order) if self.get("sales_order") else 0

		from madhav.madhav.utils.qc_line import needs_qc_route

		self._qc_moves = []
		self._for_mill_transfer = None
		for_mill, finished_goods = self.for_mill_route()
		to_finished_goods = []
		started = frappe.utils.now_datetime()  # before any reservation below (see the move)
		for row in self.reservation_batches:
			warehouse, qty, pieces = row.source_warehouse, round(row.reserved_qty, 3), row.reserved_pieces
			if row.sales_order and needs_qc_route(row.sales_order_item, warehouse, row.sales_order):
				# Team feedback 7, Q5 / BWRT 2: on a QC line the stock goes to
				# Quality Inspection first. MAD-134 (feedback 11, 1.5): it is
				# held there for the line and reserved only when a Stock
				# Transfer accepts it.
				self.move_row_to_qc(row)
				continue
			sre = self.create_fg_stock_reservation(
				item_code=row.item_code,
				warehouse=warehouse,
				qty=qty,
				so_qty=row.sales_order_item_qty,
				stock_uom=frappe.db.get_value("Item", row.item_code, "stock_uom"),
				sales_order=row.sales_order,
				sales_order_item=row.sales_order_item,
				batch_no=row.batch_no,
				is_tolerance=cint(row.get("is_tolerance")),
				pieces=pieces,
				from_voucher_type=self.doctype,
				from_voucher_no=self.name,
				from_voucher_detail_no=row.name,
			)
			if sre and for_mill and warehouse == for_mill:
				to_finished_goods.append(sre)

		if to_finished_goods:
			# MAD-255: stock reserved out of For Mill (EXTRA) for a line without
			# QC goes to Finished Goods RD, its reservation with it. Each row is
			# first reserved in For Mill as before, so every limit (line, 20 %,
			# batch, pieces) applies exactly as for any other row.
			self._for_mill_transfer = self.move_reservations_to_finished_goods(
				to_finished_goods, for_mill, finished_goods, posted_at=started
			)

		if self.flags.from_reserve_button:
			return  # the Sales Order's Reserve says what happened (qc_line.send_reserve_to_qc)

		if self._for_mill_transfer:
			frappe.msgprint(
				frappe._(
					"Stock reserved from {0} for order lines without QC was moved to {1} by {2} "
					"and is reserved there for the order lines."
				).format(
					for_mill, finished_goods, frappe.utils.get_link_to_form("Stock Entry", self._for_mill_transfer)
				),
				title=frappe._("Moved to Finished Goods"),
				indicator="blue",
			)

		if self._qc_moves:
			frappe.msgprint(
				frappe._(
					"Stock for order lines with QC was moved to Quality Inspection: {0}. "
					"It is Under Inspection there and is reserved for the order line only when a Stock Transfer "
					"accepts it to Finished Goods."
				).format(", ".join(frappe.utils.get_link_to_form("Stock Entry", n) for n in self._qc_moves)),
				title=frappe._("Sent to Quality Inspection"),
				indicator="blue",
			)

		if self._reservation_warnings:
			lines = "<br>".join(self._reservation_warnings)
			frappe.msgprint(
				frappe._(
					"Some rows could not be fully reserved due to limited "
					"available stock:<br><br>{0}"
				).format(lines),
				title=frappe._("Partial / Skipped Reservations"),
				indicator="orange",
			)

	def move_row_to_qc(self, row):
		"""Move what this row may reserve to the QC warehouse, where it is
		held for the line until a Stock Transfer accepts it (MAD-134).

		Returns (QC warehouse, qty, pieces) moved, or None when nothing can
		be reserved (a warning is shown, as for any row)."""
		from madhav.madhav.utils.qc_line import move_to_qc, qc_warehouse_for_line

		if not hasattr(self, "_reservation_warnings"):
			self._reservation_warnings = []
		requested = floor_qty(flt(row.reserved_qty), 3)
		limits = get_reservation_ceiling(
			item_code=row.item_code, warehouse=row.source_warehouse, sales_order=row.sales_order,
			sales_order_item=row.sales_order_item, is_tolerance=cint(row.get("is_tolerance")),
			batch_no=row.batch_no,
		)
		qty = floor_qty(min(requested, flt(limits.allowed_qty)), 3)
		if qty <= 0:
			self._reservation_warnings.append(
				frappe._(
					"Row skipped - Item {0} from Batch {1} against Sales Order {2}: "
					"requested {3}, but nothing is currently available to reserve."
				).format(frappe.bold(row.item_code), frappe.bold(row.batch_no or "-"), frappe.bold(row.sales_order), requested)
			)
			return None
		pieces = cint(row.reserved_pieces)
		if qty < requested or pieces <= 0:
			pieces = calc_proportional_pieces(qty, row.batch_no) if row.batch_no else 0
		if qty < requested:
			self._reservation_warnings.append(
				frappe._(
					"Row capped - Item {0} from Batch {1} against Sales Order {2}: "
					"requested {3}, only {4} was available and has been sent to QC instead."
				).format(frappe.bold(row.item_code), frappe.bold(row.batch_no or "-"), frappe.bold(row.sales_order), requested, qty)
			)
		qc_warehouse = qc_warehouse_for_line(self.company, row.sales_order_item)
		batch = frappe.db.get_value(
			"Batch", row.batch_no, ["average_length", "section_weight"], as_dict=True
		) if row.batch_no else None
		se = move_to_qc(
			self.company,
			[{
				"item_code": row.item_code, "batch_no": row.batch_no, "qty": qty, "pieces": pieces,
				"length": (batch or {}).get("average_length"), "section_weight": (batch or {}).get("section_weight"),
				"s_warehouse": row.source_warehouse, "t_warehouse": qc_warehouse,
			}],
			self.doctype, self.name, row.name,
		)
		self._qc_moves.append(se)
		return qc_warehouse, qty, pieces

	def for_mill_route(self):
		"""(For Mill (EXTRA), Finished Goods RD) of the company, or (None, None)
		when this tool keeps For Mill stock where it is.

		MAD-255 (team, 21 Dec 2026): For Mill stock reserved for a line without
		QC is moved to Finished Goods RD on Submit and reserved there. Not for
		the Production Plan's "For Mill Stock" (for_mill_plan): it reserves bars
		longer than the order's length, to be cut down later, and keeps them in
		For Mill as before."""
		if self.flags.keep_in_for_mill:
			return None, None
		from madhav.madhav.utils.close_sales_order import for_mill_warehouse

		for_mill = for_mill_warehouse(self.company)
		finished_goods = finished_goods_rd_warehouse(self.company)
		if not for_mill or not finished_goods:
			return None, None
		return for_mill, finished_goods

	def move_reservations_to_finished_goods(self, sre_names, source, target, posted_at=None):
		"""One Material Transfer of these reservations' batches from ``source``
		to ``target``; each reservation moves with its stock (same document,
		new warehouse, as a Material Transfer between own godowns moves it:
		own_transfer). Returns the Stock Entry. Cancelling the tool cancels the
		reservations first, then this transfer (``cancel_qc_moves``).

		``posted_at``: when the tool's Submit began, before these reservations
		were made. The transfer is posted then. ERPNext checks every row coming
		into ``target`` against the reservations there made up to the posting
		time; with the reservations already in ``target`` and posted after
		them, the first of two rows of one item would be refused because the
		second row's stock is not in yet."""
		from madhav.madhav.utils.own_transfer import _comment, _refresh_bin, _set_reservation_warehouse
		from madhav.madhav.utils.qc_line import make_transfer

		rows, moved = [], []
		for name in sre_names:
			sre = frappe.get_doc("Stock Reservation Entry", name)
			if sre.warehouse != source:
				continue
			entries = sre.get("sb_entries") or []
			if not entries:
				continue  # a reservation by qty only: nothing to name in a transfer
			for e in entries:
				batch = frappe.db.get_value(
					"Batch", e.batch_no, ["average_length", "section_weight"], as_dict=True
				) if e.batch_no else None
				rows.append({
					"item_code": sre.item_code, "batch_no": e.batch_no, "qty": flt(e.qty, 3),
					"pieces": cint(e.get("pieces")),
					"length": flt(e.get("length")) or flt((batch or {}).get("average_length")),
					"section_weight": flt(e.get("section_weight")) or flt((batch or {}).get("section_weight")),
					"s_warehouse": source, "t_warehouse": target,
				})
			moved.append(sre)
		if not rows:
			return None
		# The reservations leave For Mill before its stock does, or ERPNext's
		# reserved-stock check refuses the transfer.
		for sre in moved:
			_set_reservation_warehouse(sre.name, target)
		se = make_transfer(
			self.company, rows, self.doctype, self.name,
			remarks=frappe._("From {0} to {1}, reserved for the order lines of {2} {3}").format(
				source, target, frappe._(self.doctype), self.name
			),
			posting_date=posted_at.date() if posted_at else None,
			posting_time=posted_at.strftime("%H:%M:%S.%f") if posted_at else None,
		)
		for item_code in {sre.item_code for sre in moved}:
			_refresh_bin(item_code, source)
			_refresh_bin(item_code, target)
		for sre in moved:
			_comment(sre.name, frappe._("Moved with its stock from {0} to {1} by Stock Entry {2}.").format(source, target, se))
		return se

	def cancel_stock_reservation_entries(self):
		sre_names = frappe.get_all(
			"Stock Reservation Entry",
			filters={"from_voucher_type": self.doctype, "from_voucher_no": self.name, "docstatus": 1},
			pluck="name",
		)
		for sre_name in sre_names:
			frappe.get_doc("Stock Reservation Entry", sre_name).cancel()

	def create_fg_stock_reservation(
		self, item_code, warehouse, qty, so_qty, stock_uom,
		sales_order=None, sales_order_item=None, batch_no=None, is_tolerance=0,
		from_voucher_type=None, from_voucher_no=None, from_voucher_detail_no=None,
		pieces=0,
	):
		if not sales_order:
			return

		qty = floor_qty(qty, 3)
		if qty <= 0:
			frappe.throw(frappe._("Reservation quantity must be greater than zero."))

		if batch_no and not frappe.get_cached_value("Item", item_code, "has_batch_no"):
			frappe.throw(
				frappe._(
					"Batch {0} was selected for Item {1}, but this Item does not have "
					"'Has Batch No' enabled."
				).format(frappe.bold(batch_no), frappe.bold(item_code))
			)

		is_tolerance = cint(is_tolerance)

		limits = get_reservation_ceiling(
			item_code=item_code, warehouse=warehouse, sales_order=sales_order,
			sales_order_item=sales_order_item, is_tolerance=is_tolerance, batch_no=batch_no,
		)
		so_detail = limits.so_item.name

		# Diagnostics go to the log file, not the Error Log (one Error Log row per
		# reservation hid real errors: 669 for one full Stock Upload).
		frappe.logger("madhav.reservation").debug(frappe.as_json({
				"sales_order": sales_order, "sales_order_item": so_detail, "item_code": item_code,
				"warehouse": warehouse, "batch_no": batch_no, "is_tolerance": is_tolerance,
				"requested_qty": qty, "so_available_qty": limits.so_available_qty,
				"batch_available_qty": limits.batch_available_qty,
				"item_level_available_qty": limits.item_level_available_qty,
				"allowed_qty": limits.allowed_qty,
			}))

		if not hasattr(self, "_reservation_warnings"):
			self._reservation_warnings = []

		allowed_qty = limits.allowed_qty
		if from_voucher_type == "Stock Upload":
			# Team answer Q1 (3 Dec 2026): an upload row may go past its line and
			# the order's 20 %, up to what the upload planned; stock still limits it.
			from madhav.madhav.doctype.stock_upload.stock_upload import planned_row_reserve_qty

			planned = planned_row_reserve_qty(from_voucher_type, from_voucher_no, from_voucher_detail_no, so_detail)
			if planned > limits.so_available_qty:
				stock_limits = [limits.item_level_available_qty]
				if limits.batch_available_qty is not None:
					stock_limits.append(limits.batch_available_qty)
				allowed_qty = max(0, floor_qty(min([planned] + stock_limits), 3))

		usable_qty_to_reserve = min(qty, allowed_qty)

		if usable_qty_to_reserve <= 0:
			self._reservation_warnings.append(
				frappe._(
					"Row skipped - Item {0} from Batch {1} against Sales Order {2}: "
					"requested {3} {4}, but nothing is currently available to reserve."
				).format(frappe.bold(item_code), frappe.bold(batch_no or "-"), frappe.bold(sales_order), qty, stock_uom)
			)
			return

		reserve_qty = usable_qty_to_reserve
		if reserve_qty < qty:
			self._reservation_warnings.append(
				frappe._(
					"Row capped - Item {0} from Batch {1} against Sales Order {2}: "
					"requested {3} {4}, only {5} {4} was available and has been reserved instead."
				).format(frappe.bold(item_code), frappe.bold(batch_no or "-"), frappe.bold(sales_order), qty, stock_uom, reserve_qty)
			)

		final_pieces = cint(pieces) if cint(pieces) > 0 else (
			calc_proportional_pieces(reserve_qty, batch_no) if batch_no else 0
		)
		if batch_no and cint(pieces) > 0 and reserve_qty < qty:
			# The qty was capped (stock or the line changed between Save and
			# Submit): the staged pieces were for the larger qty. Pieces for the
			# capped qty at the batch's own weight per piece (team feedback 7,
			# BWRT 3 rule).
			final_pieces = pieces_for_capped_qty(reserve_qty, batch_no, limits.batch_available_qty)
		if batch_no:
			piece_cap = batch_piece_limit(batch_no, limits.batch_available_qty)
			if piece_cap and final_pieces > piece_cap:
				final_pieces = piece_cap

		sre = frappe.new_doc("Stock Reservation Entry")
		sre.item_code = item_code
		sre.warehouse = warehouse
		sre.company = self.company
		sre.stock_uom = stock_uom
		sre.voucher_type = "Sales Order"
		sre.voucher_no = sales_order
		sre.voucher_detail_no = so_detail
		sre.from_voucher_type = from_voucher_type
		sre.from_voucher_no = from_voucher_no
		sre.from_voucher_detail_no = from_voucher_detail_no
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance"):
			sre.custom_is_tolerance = is_tolerance
		sre.reserved_qty = flt(reserve_qty, 3)
		sre.voucher_qty = flt(so_qty, 3)
		sre.available_qty = flt(allowed_qty, 3)
		sre.available_qty_to_reserve = flt(reserve_qty, 3)

		has_batch_no = frappe.get_cached_value("Item", item_code, "has_batch_no")
		if batch_no and has_batch_no and reserve_qty > 0:
			sre.has_batch_no = 1
			sre.has_serial_no = 0
			sre.reservation_based_on = "Serial and Batch"
			sre.use_serial_batch_fields = 1
			sre.append("sb_entries", {
				"batch_no": batch_no,
				"qty": reserve_qty,
				"warehouse": warehouse,
				"pieces": final_pieces,
				"length": frappe.db.get_value("Batch", batch_no, "average_length") or 0,
				"section_weight": frappe.db.get_value("Batch", batch_no, "section_weight") or 0,
			})
			sre.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
		else:
			sre.reservation_based_on = "Qty"

		sre.flags.ignore_permissions = True
		sre.insert()
		sre.submit()

		if is_tolerance:
			self._tolerance_pool_used = flt(getattr(self, "_tolerance_pool_used", 0)) + flt(reserve_qty)

		# Every reservation is already a Stock Reservation Entry; log file only.
		frappe.logger("madhav.reservation").info(
			f"Reserved {reserve_qty} of {item_code} in {warehouse} for SO {sales_order} "
			f"(Batch: {batch_no}, tolerance: {is_tolerance})"
		)
		return sre.name


# Orders a Delivery Note can no longer be made from (ERPNext refuses a note
# against a Closed or On Hold order), so extra stock reserved on them could
# not be delivered. A fully delivered order (To Bill) or a fully delivered and
# billed one (Completed) can still take its 20 % (team feedback 7, BWRT 4).
ORDER_STATUSES_CLOSED_FOR_EXTRA = ("Closed", "On Hold", "Cancelled")


def line_open_for_reservation(pending_stock_qty, so_status, so_per_delivered, allowance):
	"""Does the reservation tool list this Sales Order line?

	A line with qty still to deliver: always, as before. A fully delivered
	line (team answer 4.2, 1 Dec 2026: delivery may exceed the order by up to
	20 % of the whole order, not per line): only while the order is not
	Closed / On Hold and its shared 20 % is not used up (allowance > 0). That
	holds for a fully delivered order too (team feedback 7, BWRT 4), so
	``so_per_delivered`` no longer matters.
	"""
	if flt(pending_stock_qty) > 0:
		return True
	if so_status in ORDER_STATUSES_CLOSED_FOR_EXTRA:
		return False
	return flt(allowance) > 0


@frappe.whitelist()
def get_order_allowance_summary(sales_orders):
	"""The order's 20 % in figures, for the tool's header (team feedback 7,
	BWRT 1: the Reserve Qty differed by line with no explanation).

	Per order: ordered qty, the 20 % pool, how much of it is used (reserved
	beyond a line's qty), what is left of it, and the most the order can still
	take in all (pending + 20 % left − reserved, the cap on every line). Per
	line: pending, the 20 % left (the same on every line, as it is shared) and
	the most that line can take. All rounded to 3 decimals.
	"""
	if isinstance(sales_orders, str):
		sales_orders = json.loads(sales_orders) if sales_orders.startswith("[") else [sales_orders]
	out = []
	pct = flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance") or 0)
	for so in dict.fromkeys(sales_orders or []):
		if not so or not frappe.has_permission("Sales Order", "read", so):
			continue
		pool = get_tolerance_pool(so)
		left = get_remaining_tolerance_qty(so)
		lines = frappe.get_all(
			"Sales Order Item",
			filters={"parent": so, "docstatus": 1},
			fields=["name", "idx", "item_code", "stock_qty", "delivered_qty", "conversion_factor", "stock_uom"],
			order_by="idx asc",
		)
		cache = {}
		out.append({
			"sales_order": so,
			"status": frappe.db.get_value("Sales Order", so, "status"),
			"uom": lines[0].stock_uom if lines else "",
			"pct": pct,
			"order_qty": flt(get_so_total_qty(so), 3),
			"pool": flt(pool, 3),
			"used": flt(get_consumed_tolerance_qty(so), 3),
			"left": flt(left, 3),
			"order_remaining": flt(get_remaining_allowable_qty(so), 3),
			"lines": [
				{
					"sales_order_item": line.name,
					"idx": line.idx,
					"item_code": line.item_code,
					"pending_qty": flt(max(0, flt(line.stock_qty)
						- flt(line.delivered_qty) * (flt(line.conversion_factor) or 1)), 3),
					"tolerance_left": flt(left, 3),
					"max_reservable": flt(get_so_line_allowance(so, line.name, so_cache=cache), 3),
				}
				for line in lines
			],
		})
	return out


def get_reserved_pieces_map(so_details):
	if not so_details:
		return {}

	rows = frappe.db.sql(
		"""
		SELECT sre.voucher_detail_no AS sales_order_item,
		       SUM(CASE WHEN IFNULL(sbe.qty, 0) > 0
		                THEN IFNULL(sbe.pieces, 0) * GREATEST(sbe.qty - IFNULL(sbe.delivered_qty, 0), 0) / sbe.qty
		                ELSE 0 END) AS pieces
		FROM `tabStock Reservation Entry` sre
		INNER JOIN `tabSerial and Batch Entry` sbe
			ON sbe.parent = sre.name
			AND sbe.parenttype = 'Stock Reservation Entry'
		WHERE sre.docstatus = 1
		  AND sre.voucher_type = 'Sales Order'
		  AND IFNULL(sre.status, '') NOT IN ('Delivered', 'Cancelled')
		  AND sre.voucher_detail_no IN %(so_details)s
		GROUP BY sre.voucher_detail_no
		""",
		{"so_details": tuple(so_details)},
		as_dict=True,
	)
	# Bars still reserved and not yet delivered, as whole bars (team feedback 4:
	# a partly delivered reservation showed its delivered bars as reserved).
	# Bars held in QC for the line (MAD-134) are given to it too.
	pieces = {d.sales_order_item: flt(d.pieces) for d in rows}
	for line, held in held_by_line(sales_order_items=so_details).items():
		pieces[line] = pieces.get(line, 0) + flt(held.pieces)
	return {line: cint(math.floor(flt(p) + 0.5)) for line, p in pieces.items()}


@frappe.whitelist()
def fetch_sales_order_items(filters):
	if isinstance(filters, str):
		filters = json.loads(filters)
	filters = filters or {}

	so_filters = [["docstatus", "=", 1]]
	if filters.get("customer"):
		so_filters.append(["customer", "=", filters.get("customer")])
	if filters.get("sales_order"):
		so_filters.append(["name", "=", filters.get("sales_order")])
	if filters.get("customer_po_no"):
		so_filters.append(["po_no", "like", f"%{filters.get('customer_po_no')}%"])
	if filters.get("sales_order_date"):
		so_filters.append(["transaction_date", "=", filters.get("sales_order_date")])

	sales_orders = frappe.get_all(
		"Sales Order", filters=so_filters,
		fields=["name", "customer", "transaction_date", "po_no", "company", "status", "per_delivered"],
		order_by="transaction_date desc",
	)
	if not sales_orders:
		return []

	so_names = [d.name for d in sales_orders]
	so_map = {d.name: d for d in sales_orders}

	item_filters = {"parent": ["in", so_names]}
	if filters.get("item_name"):
		item_filters["item_name"] = ["like", f"%{filters.get('item_name')}%"]

	items = frappe.get_all(
		"Sales Order Item", filters=item_filters,
		fields=[
			"name", "parent", "item_code", "item_name", "qty", "delivered_qty", "pieces",
			"length_size", "description", "assorted_length", "warehouse", "uom", "stock_uom",
			"rate", "amount", "conversion_factor", "stock_qty",
		],
		order_by="parent asc, idx asc",
	)
	if not items:
		return []

	item_codes = list({d.item_code for d in items if d.item_code})
	item_details = frappe.get_all(
		"Item", filters={"name": ["in", item_codes]}, fields=["name", "weight_per_meter"],
	)
	weight_map = {d.name: flt(d.weight_per_meter) for d in item_details}

	rows = []
	so_allowance_cache = {}
	reserved_pieces = get_reserved_pieces_map([d.name for d in items])
	for row in items:
		conversion_factor = flt(row.conversion_factor) or 1
		delivered_stock_qty = flt(row.delivered_qty) * conversion_factor
		pending_stock_qty = flt(row.stock_qty) - delivered_stock_qty

		# Uses the SAME shared SO-level allowance as staging/submit, so the
		# suggested reserve_qty here won't disagree with what BWRT will
		# actually allow later (Phase 1).  After an FWO the line's own base
		# qty is gone but the shared tolerance may still be reservable; on a
		# fully delivered line only that shared tolerance is left.
		remaining = get_so_line_allowance(row.parent, row.name, so_cache=so_allowance_cache)

		so = so_map.get(row.parent) or frappe._dict()
		if not line_open_for_reservation(pending_stock_qty, so.status, so.per_delivered, remaining):
			continue

		rows.append({
			"sales_order": row.parent,
			"sales_order_item": row.name,
			"item_code": row.item_code,
			"item_name": row.item_name,
			"qty": flt(row.qty),
			"conversion_factor": conversion_factor,
			# A fully (or over-) delivered line shows 0 pending, not a negative;
			# 3 decimals (it showed 1.1980000000000004, BWRT 1).
			"pending_qty": flt(max(0, pending_stock_qty), 3),
			"reserve_qty": remaining,
			# Pieces as entered on the Sales Order; what is already reserved is
			# shown separately in "Reserved Pcs". Display only - reservation
			# pieces always come from the batch.
			"pieces": cint(row.pieces),
			"ordered_pieces": cint(row.pieces),
			"reserved_pieces": reserved_pieces.get(row.name, 0),
			"length": row.length_size,
			"section_weight": weight_map.get(row.item_code, 0),
		})

	return rows


@frappe.whitelist()
def add_to_reservation_batches(
	docname, sales_order, sales_order_item, item_code, item_name,
	batch_no, reserved_qty, is_tolerance=0,
	sales_order_item_qty=0, length=0, pieces=0, section_weight=0,
	warehouse=None, posting_date=None,
):
	if (
		not docname
		or str(docname).startswith("new-")
		or not frappe.db.exists("Batch Wise Reservation Tool", docname)
	):
		frappe.throw(
			frappe._(
				"Please Save the Batch Wise Reservation Tool first, then click Reserve."
			),
			title=frappe._("Document Not Saved"),
		)

	doc = frappe.get_doc("Batch Wise Reservation Tool", docname)
	if doc.docstatus != 0:
		frappe.throw(frappe._("Cannot modify a submitted or cancelled document."))

	for row in doc.get("reservation_batches"):
		if row.batch_no == batch_no and row.sales_order_item == sales_order_item:
			frappe.throw(
				frappe._("Batch {0} is already reserved for Sales Order Item {1}.").format(batch_no, sales_order_item)
			)

	is_tolerance = cint(is_tolerance)
	target_warehouse = warehouse or doc.warehouse

	already_staged_qty = flt(sum(
		flt(r.reserved_qty) for r in doc.get("reservation_batches")
		if r.sales_order_item == sales_order_item and not cint(r.get("is_tolerance"))
	))
	already_staged_tolerance_qty = flt(sum(
		flt(r.reserved_qty) for r in doc.get("reservation_batches")
		if r.sales_order == sales_order and cint(r.get("is_tolerance"))
	))
	# Everything already staged against THIS Sales Order, whichever pool it
	# was staged against - the shared SO-level allowance covers both.
	already_staged_total_qty = flt(sum(
		flt(r.reserved_qty) for r in doc.get("reservation_batches")
		if r.sales_order == sales_order
	))

	limits = get_reservation_ceiling(
		item_code=item_code, warehouse=target_warehouse, sales_order=sales_order,
		sales_order_item=sales_order_item, is_tolerance=is_tolerance, batch_no=batch_no,
		already_staged_qty=already_staged_qty, already_staged_tolerance_qty=already_staged_tolerance_qty,
		already_staged_total_qty=already_staged_total_qty,
	)

	reserved_qty = flt(reserved_qty, 3)
	available_pieces = batch_piece_limit(batch_no, limits.batch_available_qty)
	requested_pieces = cint(pieces)

	if reserved_qty > limits.allowed_qty:
		frappe.throw(
			frappe._(
				"Cannot reserve {0} from Batch {1} for Sales Order Item {2}: only {3} qty is "
				"currently available ({4})."
			).format(
				reserved_qty, batch_no, sales_order_item, limits.allowed_qty,
				frappe._("tolerance pool") if is_tolerance else frappe._("SO line / batch / warehouse"),
			)
		)

	if available_pieces and requested_pieces > available_pieces:
		frappe.throw(
			frappe._(
				"Cannot reserve {0} pieces from Batch {1}. The batch has {2} pieces available."
			).format(requested_pieces, batch_no, available_pieces)
		)

	if reserved_qty <= 0:
		frappe.throw(
			frappe._("Enter the qty or the pieces to reserve from Batch {0}.").format(batch_no)
		)

	# BWRT 3: pieces and qty must describe the same stock (2 of 3 pieces
	# used to reserve the whole batch).
	if batch_no:
		throw_if_pieces_out_of_step(
			reserved_qty, requested_pieces, batch_no, limits.batch_available_qty, available_pieces
		)

	if requested_pieces > 0:
		final_pieces = requested_pieces
	else:
		final_pieces = calc_proportional_pieces(reserved_qty, batch_no) if batch_no else 0
	if available_pieces and final_pieces > available_pieces:
		final_pieces = available_pieces

	# Assorted Length straight from the batch (server-side, display only).
	# "-" when the batch has none, same as Available Stock Batches: Frappe
	# hides empty read-only fields. The DN reads the Batch itself, not this.
	assorted_length = "-"
	if batch_no and frappe.db.has_column("Batch", "assorted_length"):
		assorted_length = frappe.db.get_value("Batch", batch_no, "assorted_length") or "-"

	doc.append("reservation_batches", {
		"assorted_length": assorted_length,
		"sales_order": sales_order,
		"sales_order_item": sales_order_item,
		"sales_order_item_qty": sales_order_item_qty,
		"posting_date": posting_date or doc.posting_date,
		"item_code": item_code,
		"item_name": item_name,
		"batch_no": batch_no,
		"source_warehouse": target_warehouse,
		"reserved_qty": flt(reserved_qty, 3),
		"reserved_pieces": final_pieces,
		"length": flt(length),
		"section_weight": flt(section_weight),
		"is_tolerance": is_tolerance,
	})

	doc.save(ignore_permissions=True)
	new_row = doc.reservation_batches[-1]
	return {
		"sales_order": new_row.sales_order,
		"sales_order_item": new_row.sales_order_item,
		"sales_order_item_qty": new_row.sales_order_item_qty,
		"posting_date": str(new_row.posting_date) if new_row.posting_date else "",
		"item_code": new_row.item_code,
		"item_name": new_row.item_name,
		"batch_no": new_row.batch_no,
		"source_warehouse": new_row.source_warehouse,
		"reserved_qty": flt(new_row.reserved_qty),
		"reserved_pieces": flt(new_row.reserved_pieces),
		"length": flt(new_row.length),
		"assorted_length": new_row.get("assorted_length") or "",
		"section_weight": flt(new_row.section_weight),
		"is_tolerance": cint(new_row.is_tolerance),
	}


@frappe.whitelist()
def fetch_available_batches(item_code, warehouse, pending_qty=0, reserve_qty=0):
	batch_stock = frappe.db.sql(
		"""
		SELECT sbe.batch_no AS batch, sle.item_code,
			SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)) AS actual_qty
		FROM `tabStock Ledger Entry` sle
		INNER JOIN `tabSerial and Batch Entry` sbe ON sbe.parent = sle.serial_and_batch_bundle
		WHERE sle.item_code=%(item_code)s AND sle.warehouse=%(warehouse)s
			AND sle.is_cancelled=0 AND sbe.batch_no IS NOT NULL
		GROUP BY sbe.batch_no, sle.item_code
		HAVING SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)) > 0
		""",
		{"item_code": item_code, "warehouse": warehouse}, as_dict=True,
	)
	if not batch_stock:
		return []

	batch_names = [d.batch for d in batch_stock]

	batch_fields = ["name", "pieces", "average_length", "section_weight", "batch_qty"]
	# Batch.assorted_length (T/L, F/L, R/L) is a site-level column, not defined
	# in this app - only read it where it exists so the fetch never breaks.
	has_assorted = frappe.db.has_column("Batch", "assorted_length")
	if has_assorted:
		batch_fields.append("assorted_length")

	batch_details = frappe.db.get_all(
		"Batch", filters={"name": ["in", batch_names], "disabled": 0},
		fields=batch_fields,
	)
	batch_map = {d.name: d for d in batch_details}

	# FIX (Phase 1, point 4): this query previously had no warehouse
	# filter, so a reservation against a DIFFERENT warehouse could wrongly
	# reduce a batch's apparent availability in THIS warehouse.
	reserved_qty_map = frappe.db.sql(
		"""
		SELECT sbe.batch_no, SUM(sbe.qty - IFNULL(sbe.delivered_qty, 0)) AS reserved_qty
		FROM `tabStock Reservation Entry` sre
		INNER JOIN `tabSerial and Batch Entry` sbe ON sbe.parent = sre.name
		WHERE sre.docstatus=1
			AND sre.status IN ('Reserved','Partially Reserved','Partially Delivered')
			AND sre.warehouse=%(warehouse)s
			AND sbe.batch_no IN %(batch_names)s
		GROUP BY sbe.batch_no
		""",
		{"warehouse": warehouse, "batch_names": tuple(batch_names)}, as_dict=True,
	)
	reserved_map = {d.batch_no: flt(d.reserved_qty) for d in reserved_qty_map}
	# Held in QC for an order line, not reserved yet (MAD-134): not free.
	from madhav.madhav.utils.qc_line import held_batch_map

	for batch_no, held in held_batch_map(warehouse, batch_names).items():
		reserved_map[batch_no] = reserved_map.get(batch_no, 0) + flt(held["qty"])

	result = []
	for row in batch_stock:
		actual_qty = flt(row.actual_qty)
		reserved_qty = flt(reserved_map.get(row.batch, 0))
		available_qty = actual_qty - reserved_qty
		if available_qty <= 0:
			continue

		batch = batch_map.get(row.batch)
		available_pieces = batch_piece_limit(row.batch, available_qty)

		result.append({
			"batch": row.batch,
			"item_code": row.item_code,
			"item_name": frappe.db.get_value("Item", row.item_code, "item_name"),
			"pieces": available_pieces,
			"length": batch.average_length if batch else 0,
			"section_weight": batch.section_weight if batch else 0,
			"assorted_length": (batch.get("assorted_length") or "") if (batch and has_assorted) else "",
			"actual_qty": actual_qty,
			"reserved_qty": reserved_qty,
			"available_qty": available_qty,
		})

	result.sort(key=lambda d: d["available_qty"], reverse=True)
	return result


@frappe.whitelist()
def get_reserved_batches(docname):
	# Never SELECT custom_is_tolerance via get_all — the Custom Field can exist
	# in meta while the DB column is still missing on some sites, which makes
	# has_column/meta disagree and crash this API. Load core fields only, then
	# optionally read the flag with a guarded SQL.
	stock_reservation_entries = frappe.get_all(
		"Stock Reservation Entry",
		filters={
			"from_voucher_type": "Batch Wise Reservation Tool",
			"from_voucher_no": docname,
			"docstatus": 1,
		},
		fields=[
			"name", "item_code", "warehouse", "voucher_type", "voucher_no",
			"voucher_detail_no", "reserved_qty", "status",
		],
		order_by="creation asc",
	)

	tolerance_by_name = {}
	if stock_reservation_entries and frappe.db.has_column(
		"Stock Reservation Entry", "custom_is_tolerance"
	):
		names = [sre.name for sre in stock_reservation_entries]
		tolerance_by_name = dict(
			frappe.db.sql(
				"""
				select name, ifnull(custom_is_tolerance, 0)
				from `tabStock Reservation Entry`
				where name in ({})
				""".format(", ".join(["%s"] * len(names))),
				names,
			)
		)

	reserved_batches = []
	for sre in stock_reservation_entries:
		sb_entries = frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": sre.name, "parenttype": "Stock Reservation Entry"},
			fields=["batch_no", "qty", "warehouse"],
			order_by="idx asc",
		)
		for sb in sb_entries:
			reserved_batches.append({
				"sales_order": sre.voucher_no,
				"item_code": sre.item_code,
				"batch_no": sb.batch_no,
				"reserved_qty": sb.qty,
				"warehouse": sb.warehouse or sre.warehouse,
				"status": sre.status,
				"is_tolerance": cint(tolerance_by_name.get(sre.name, 0)),
			})

	# MAD-134: stock held in QC for a QC line is not reserved yet.
	from madhav.madhav.utils.qc_line import pending_holds, qc_moves_of

	moves = qc_moves_of("Batch Wise Reservation Tool", docname)
	for h in pending_holds(stock_entries=moves) if moves else []:
		reserved_batches.append({
			"sales_order": h.sales_order,
			"item_code": h.item_code,
			"batch_no": h.batch_no,
			"reserved_qty": h.open_qty,
			"warehouse": frappe._("{0} (Under Inspection: reserved after QC acceptance)").format(h.warehouse),
			"status": "Under Inspection",
			"is_tolerance": cint(h.is_tolerance),
		})

	return reserved_batches


@frappe.whitelist()
def get_batch_reservation_limits(item_code, warehouse, batch_no):
	"""Qty and pieces still free on one batch. The form uses this as a hard cap."""
	available_qty = get_batch_available_qty(item_code, warehouse, batch_no) if batch_no else 0
	return {
		"qty": flt(available_qty),
		"pieces": batch_piece_limit(batch_no, available_qty),
	}


@frappe.whitelist()
def get_tolerance_warehouse_api():
	"""For JS to know which warehouse is the tolerance warehouse, purely
	as a UI default - the backend never trusts warehouse to decide
	is_tolerance anymore."""
	return get_tolerance_warehouse(throw=False)
