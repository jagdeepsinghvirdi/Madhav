from contextlib import contextmanager
import math

import frappe
from frappe import _
from erpnext.manufacturing.doctype.production_plan.production_plan import ProductionPlan as ERPNextProductionPlan
from pypika.terms import ExistsCriterion
from frappe.utils import (
	add_days,
	ceil,
	cint,
	comma_and,
	flt,
	get_link_to_form,
	getdate,
	now_datetime,
	nowdate,
)


from madhav.madhav.utils.production_demand import (
	free_stock_sources_sql,
	get_effective_planned,
	get_production_coverage,
	get_rejected_production,
	get_returned_to_plan,
	lines_with_planned_reductions,
)


INCHES_PER_METER = 39.37
# Orders Get Sales Orders, the order picker and Get Items leave out.
ORDER_STATUSES_NOT_TO_PLAN = ("Stopped", "Closed", "Completed")


@contextmanager
def demand_cache():
	"""Per-call cache for effective-planned figures (Get Items / Get Sales Orders).

	Lines without a Work Order release or transfer skip the extra queries
	(frappe.flags.pp_reduced_lines is set by the caller inside).
	"""
	frappe.flags.pp_demand_cache = {}
	try:
		yield
	finally:
		frappe.flags.pp_demand_cache = None
		frappe.flags.pp_reduced_lines = None

def meters_to_inches(value):
	try:
		return float(value) * INCHES_PER_METER if value not in (None, "") else 0.0
	except Exception:
		return 0.0


def get_already_reserved_qty(sales_order_item):
	"""Undelivered base qty reserved from free stock via Batch Wise Reservation Tool.

	Finish Work Order and Stock Transfer reservations are the output of a Work
	Order that ``production_plan_qty`` already accounts for, so counting them
	here would subtract the same tonnage twice.
	"""
	tolerance_filter = (
		"and ifnull(custom_is_tolerance, 0) = 0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)
	return flt(
		frappe.db.sql(
			f"""
			select sum(reserved_qty - delivered_qty)
			from `tabStock Reservation Entry`
			where voucher_type = 'Sales Order'
				and voucher_detail_no = %s
				and docstatus = 1
				and from_voucher_type in {free_stock_sources_sql()}
				{tolerance_filter}
			""",
			sales_order_item,
		)[0][0]
		or 0
	) + _held_for_line(sales_order_item).base


def _held_for_line(sales_order_item):
	"""Free stock held in QC for the line by the tool or a Party Transfer and
	not reserved until QC accepts it (MAD-134): it covers the line as its
	reservation would."""
	from madhav.madhav.utils.qc_line import held_by_line

	empty = frappe._dict(base=0.0, base_pieces=0)
	if not sales_order_item:
		return empty
	return held_by_line(sales_order_items=[sales_order_item]).get(sales_order_item) or empty


def get_already_reserved_pieces(sales_order_item):
	# Tolerance flags may be missing until migrate/sync; don't break Get Items.
	sbr_tolerance_filter = (
		"and ifnull(sbr.is_tolerance, 0) = 0"
		if frappe.db.has_column("Staged Batch Reservations Verification", "is_tolerance")
		else ""
	)
	sre_tolerance_filter = (
		"and ifnull(sre.custom_is_tolerance, 0) = 0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)

	rows = frappe.db.sql(
		f"""
		select sbr.name, sbr.reserved_qty as staged_qty, sbr.reserved_pieces as staged_pieces,
			sre.reserved_qty as actual_qty, sre.delivered_qty as delivered_qty
		from `tabStaged Batch Reservations Verification` sbr
		inner join `tabBatch Wise Reservation Tool` bwrt on bwrt.name = sbr.parent
		left join `tabStock Reservation Entry` sre
			on sre.from_voucher_type = 'Batch Wise Reservation Tool'
			and sre.from_voucher_detail_no = sbr.name
			and sre.docstatus = 1
			{sre_tolerance_filter}
		where sbr.sales_order_item = %s and bwrt.docstatus = 1
			{sbr_tolerance_filter}
		""",
		sales_order_item,
		as_dict=True,
	)

	total_pieces = 0.0
	for r in rows:
		staged_qty = flt(r.staged_qty)
		open_qty = flt(r.actual_qty) - flt(r.delivered_qty)
		if staged_qty <= 0 or open_qty <= 0:
			continue
		total_pieces += flt(r.staged_pieces) * min(1, open_qty / staged_qty)
	return (
		total_pieces
		+ get_party_transfer_received_pieces(sales_order_item).open
		+ get_stock_upload_pieces(sales_order_item).open
		+ _held_for_line(sales_order_item).base_pieces
	)


def get_party_transfer_received_pieces(sales_order_item):
	"""Pieces this line received from other parties through Party Transfer.

	Split into still-reserved (open) and already delivered, scaled by the
	received reservation's own delivered share - the same way BWRT pieces
	are scaled above.
	"""
	out = frappe._dict(open=0.0, delivered=0.0)
	if not sales_order_item or not frappe.db.table_exists("Party Transfer Item"):
		return out
	rows = frappe.db.sql(
		"""
		select pti.transfer_qty, pti.transfer_pieces,
			sre.reserved_qty, sre.delivered_qty
		from `tabParty Transfer Item` pti
		inner join `tabParty Transfer` pt on pt.name = pti.parent
		inner join `tabStock Reservation Entry` sre
			on sre.from_voucher_type = 'Party Transfer'
			and sre.from_voucher_detail_no = pti.name
			and sre.docstatus = 1
		where pt.to_sales_order_item = %s and pt.docstatus = 1
		""",
		sales_order_item,
		as_dict=True,
	)
	for r in rows:
		basis = flt(r.transfer_qty)
		if basis <= 0 or flt(r.transfer_pieces) <= 0:
			continue
		# The received reservation can later shrink (passed on to a third
		# party), so scale by its current reserved and delivered figures.
		open_qty = max(0.0, flt(r.reserved_qty) - flt(r.delivered_qty))
		out.delivered += flt(r.transfer_pieces) * min(1, flt(r.delivered_qty) / basis)
		out.open += flt(r.transfer_pieces) * min(1, open_qty / basis)
	return out


def get_stock_upload_pieces(sales_order_item):
	"""Pieces of uploaded stock reserved for the line, still reserved (open) and delivered, scaled
	like the Party Transfer's (team feedback 23, 24 Dec 2026)."""
	out = frappe._dict(open=0.0, delivered=0.0)
	if not sales_order_item or not frappe.db.table_exists("Stock Upload Item"):
		return out
	tolerance_filter = (
		"and ifnull(sre.custom_is_tolerance, 0) = 0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)
	for r in frappe.db.sql(
		f"""
		select sui.reserve_qty, sui.reserve_pieces, sre.reserved_qty, sre.delivered_qty
		from `tabStock Reservation Entry` sre
		inner join `tabStock Upload Item` sui on sui.name = sre.from_voucher_detail_no
		where sre.voucher_type = 'Sales Order' and sre.voucher_detail_no = %s and sre.docstatus = 1
			and sre.from_voucher_type = 'Stock Upload'
			{tolerance_filter}
		""",
		sales_order_item,
		as_dict=True,
	):
		basis = flt(r.reserve_qty)
		if basis <= 0 or flt(r.reserve_pieces) <= 0:
			continue
		open_qty = max(0.0, flt(r.reserved_qty) - flt(r.delivered_qty))
		out.delivered += flt(r.reserve_pieces) * min(1, flt(r.delivered_qty) / basis)
		out.open += flt(r.reserve_pieces) * min(1, open_qty / basis)
	return out


def get_bwrt_delivered_qty(sales_order_item):
	"""Base qty already delivered out of Batch Wise Reservation Tool SREs.

	That stock came from free stock, not from a Production Plan, so it must
	not be matched against ``production_plan_qty``.
	"""
	tolerance_filter = (
		"and ifnull(custom_is_tolerance, 0) = 0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)
	return flt(
		frappe.db.sql(
			f"""
			select sum(delivered_qty)
			from `tabStock Reservation Entry`
			where voucher_type = 'Sales Order'
				and voucher_detail_no = %s
				and docstatus = 1
				and from_voucher_type in {free_stock_sources_sql()}
				{tolerance_filter}
			""",
			sales_order_item,
		)[0][0]
		or 0
	)


def get_bwrt_delivered_pieces(sales_order_item):
	"""Pieces already delivered out of Batch Wise Reservation Tool SREs."""
	sbr_tolerance_filter = (
		"and ifnull(sbr.is_tolerance, 0) = 0"
		if frappe.db.has_column("Staged Batch Reservations Verification", "is_tolerance")
		else ""
	)
	sre_tolerance_filter = (
		"and ifnull(sre.custom_is_tolerance, 0) = 0"
		if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance")
		else ""
	)
	rows = frappe.db.sql(
		f"""
		select sbr.reserved_qty as staged_qty, sbr.reserved_pieces as staged_pieces,
			sre.delivered_qty as delivered_qty
		from `tabStaged Batch Reservations Verification` sbr
		inner join `tabBatch Wise Reservation Tool` bwrt on bwrt.name = sbr.parent
		inner join `tabStock Reservation Entry` sre
			on sre.from_voucher_type = 'Batch Wise Reservation Tool'
			and sre.from_voucher_detail_no = sbr.name
			and sre.docstatus = 1
			{sre_tolerance_filter}
		where sbr.sales_order_item = %s and bwrt.docstatus = 1
			{sbr_tolerance_filter}
		""",
		sales_order_item,
		as_dict=True,
	)
	total = 0.0
	for r in rows:
		staged_qty = flt(r.staged_qty)
		if staged_qty <= 0 or flt(r.delivered_qty) <= 0:
			continue
		total += flt(r.staged_pieces) * min(1, flt(r.delivered_qty) / staged_qty)
	return (
		total
		+ get_party_transfer_received_pieces(sales_order_item).delivered
		+ get_stock_upload_pieces(sales_order_item).delivered
	)


def get_delivered_pieces(sales_order_item):
	"""Pieces delivered against the SO line (submitted DNs and stock-updating
	Sales Invoices), net of returns."""
	total = 0.0
	queries = [
		"""
		select sum(case when dn.is_return = 1 then -abs(ifnull(dni.pieces, 0))
			else ifnull(dni.pieces, 0) end)
		from `tabDelivery Note Item` dni
		inner join `tabDelivery Note` dn on dn.name = dni.parent
		where dni.so_detail = %s and dn.docstatus = 1
		""",
	]
	if frappe.db.has_column("Sales Invoice Item", "pieces"):
		queries.append(
			"""
			select sum(case when si.is_return = 1 then -abs(ifnull(sii.pieces, 0))
				else ifnull(sii.pieces, 0) end)
			from `tabSales Invoice Item` sii
			inner join `tabSales Invoice` si on si.name = sii.parent
			where sii.so_detail = %s and si.docstatus = 1
				and si.update_stock = 1 and ifnull(sii.delivery_note, '') = ''
			"""
		)
	for query in queries:
		total += flt(frappe.db.sql(query, sales_order_item)[0][0] or 0)
	return max(0, total)


def pending_for_new_production_plan(
	so_qty, production_plan_qty, delivered, bwrt_open=0, bwrt_delivered=0, production_open=0, rejected=0,
	returned=0,
):
	"""Qty (or pieces) of an SO line still to put on a new Production Plan.

	Delivery is counted once: what left through a planned Work Order is
	already inside ``production_plan_qty``, so only the larger of the two
	is subtracted. Production still reserved for the line
	(``production_open``, Finish Work Order / Stock Transfer reservations)
	counts with the delivery: when the line's own production went beyond its
	plan (e.g. extra pieces in another length), the extra is covered too.
	Batch Wise Reservation Tool stock (open or delivered) came from free
	stock and is subtracted on top.

	SO 100, PP 60, 60 delivered from production -> 40 (not 0).
	SO 100, BWRT 30 delivered, PP 70            -> 0.
	SO 100, no PP, 20 delivered from stock      -> 80.
	SO 10, PP 5.98, 6.435 produced and reserved   -> 3.565.

	``rejected``: the line's own production sent to a rejected warehouse
	(team answer PS1: it always goes back to the line's pending; team
	feedback 11, 2.3). It is added back on top, but never beyond what the
	line has left to deliver.
	SO 2, PP 2, 2.242 made, 2 accepted, 0.242 rejected -> 0.242.

	``returned``: what the customer returned on the line (team feedback 12,
	MAD-119). ``delivered`` is already net of it; it comes back the same way
	as rejected steel, under the same limit, and only as far as it takes the
	line below its order.
	SO 10, PP 10, 10 delivered, 3 returned (delivered 7) -> 3.
	SO 4.2, PP 4.2, 4.425 delivered, 1 returned -> 0.775; planned again -> 0.
	"""
	return max(
		0,
		uncovered_for_production_plan(
			so_qty, production_plan_qty, delivered, bwrt_open, bwrt_delivered, production_open, rejected,
			returned,
		),
	)


def uncovered_for_production_plan(
	so_qty, production_plan_qty, delivered, bwrt_open=0, bwrt_delivered=0, production_open=0, rejected=0,
	returned=0,
):
	"""``pending_for_new_production_plan`` before it is clamped at 0.

	A negative result is how far plans, deliveries and reservations together
	go beyond the order line.
	"""
	delivered_outside_bwrt = max(0, flt(delivered) - flt(bwrt_delivered))
	uncovered = (
		flt(so_qty)
		- max(flt(production_plan_qty), delivered_outside_bwrt + flt(production_open))
		- flt(bwrt_open)
		- flt(bwrt_delivered)
	)
	# A return brings back only what it takes the line below its order: steel
	# delivered beyond the order and then returned was never owed (DCA/26-27/1716:
	# 4.425 delivered on 4.2, 1 returned -> 0.775, and 0 once that is planned).
	returned_back = max(0.0, min(flt(returned), flt(so_qty) - flt(delivered)))
	back = max(0.0, flt(rejected)) + returned_back
	if back > 0:
		# Rejected and returned steel is rolled again; a line delivered in
		# full needs nothing more (as the PO Sheet's Pending To Ready). A new
		# plan for it raises production_plan_qty, which takes it off again.
		uncovered = min(uncovered + back, flt(so_qty) - flt(delivered))
	return flt(uncovered, 6)


def remaining_qty_for_new_production_plan(
	pending_stock_qty, production_plan_qty, reserved_qty=0
):
	"""Qty still free to put on a *new* Production Plan.

	Already-submitted Production Plans own ``production_plan_qty`` on the SO
	line. Partial reservation against that bucket must not open the same
	tonnage for another plan (e.g. SO 140, PP 60, reserved 39.120 → next PP
	gets 80, not 100.880).

	Batch Wise Reservation Tool quantity comes from free stock, so it is a
	separate commitment and subtracts on top (SO 10, PP 5, reserved 2 → next
	PP gets 3).
	"""
	return max(
		0,
		flt(pending_stock_qty) - flt(production_plan_qty) - flt(reserved_qty),
	)


def get_remaining_unreserved_stock_qty(sales_order_item):
	"""SO stock still available to plan on a new Production Plan.

	Uses submitted ``production_plan_qty``. Reservations fill an
	already-planned bucket and are offered again on BWRT for that leftover;
	they must not inflate the next plan's Get Items qty. Production that went
	beyond the plan (e.g. extra pieces made in another length on the Finish
	Work Order) does cover the line, so it is not planned again.
	"""
	so_item = frappe.db.get_value(
		"Sales Order Item",
		sales_order_item,
		[
			"stock_qty",
			"qty",
			"conversion_factor",
			"delivered_qty",
			"production_plan_qty",
			"production_plan_pieces",
		],
		as_dict=True,
	)
	if not so_item:
		return 0
	return max(0, line_plan_figures(sales_order_item, so_item).uncovered)


def line_plan_figures(sales_order_item, so_item=None):
	"""Effective planned qty of an SO line and what is still uncovered.

	``uncovered`` is not clamped: below 0 means the line's plans, deliveries
	and reservations together exceed the order (used when a Delivery Note
	cancel would put back weight a later Production Plan already took).
	"""
	if so_item is None:
		so_item = frappe.db.get_value(
			"Sales Order Item",
			sales_order_item,
			[
				"stock_qty",
				"qty",
				"conversion_factor",
				"delivered_qty",
				"production_plan_qty",
				"production_plan_pieces",
			],
			as_dict=True,
		)
	if not so_item:
		return frappe._dict(planned=0.0, uncovered=0.0)
	conversion_factor = flt(so_item.conversion_factor) or 1
	# Planned production that Work Orders released (closed / cancelled) or
	# that a Party Transfer gave to another order no longer covers this line.
	effective_planned = get_effective_planned(
		sales_order_item, so_item.production_plan_qty, so_item.production_plan_pieces
	).qty
	uncovered = uncovered_for_production_plan(
		flt(so_item.stock_qty) or flt(so_item.qty) * conversion_factor,
		effective_planned,
		flt(so_item.delivered_qty) * conversion_factor,
		get_already_reserved_qty(sales_order_item),
		get_bwrt_delivered_qty(sales_order_item),
		production_open=get_production_coverage(sales_order_item)[0],
		# Steel rejected after it was made goes back to the line (team feedback 11, 2.3).
		rejected=get_rejected_production(sales_order_item).qty,
		# What the customer returned comes back to plan (team feedback 12, MAD-119).
		returned=get_returned_to_plan(sales_order_item).qty,
	)
	return frappe._dict(planned=flt(effective_planned, 6), uncovered=uncovered)


def get_remaining_pieces_for_new_production_plan(sales_order_item, so_pieces, production_plan_pieces):
	"""Pieces still to plan, using the same rule as the qty.

	Always whole bars (team feedback 4, 26 Nov 2026: Get Items showed 18.940
	pieces for SO MU-SO26-00626). Reservations scaled by their delivered
	weight can give fractions; the nearest whole bar is offered.
	"""
	effective_planned_pieces = get_effective_planned(
		sales_order_item, None, production_plan_pieces
	).pieces
	pending = pending_for_new_production_plan(
		so_pieces,
		effective_planned_pieces,
		get_delivered_pieces(sales_order_item),
		get_already_reserved_pieces(sales_order_item),
		get_bwrt_delivered_pieces(sales_order_item),
		production_open=production_open_pieces(sales_order_item, so_pieces),
		rejected=get_rejected_production(sales_order_item).pieces,
		returned=get_returned_to_plan(sales_order_item).pieces,
	)
	return float(math.floor(flt(pending) + 0.5))


def production_open_pieces(sales_order_item, so_pieces):
	"""Production still reserved for the line, in the order's own pieces.

	Extra production can be in another length (more or fewer pieces per
	tonne), so the reserved tonnes are converted at the order line's pieces
	per tonne, to whole pieces. That keeps pieces left in step with tonnes left.
	"""
	open_qty = get_production_coverage(sales_order_item)[0]
	if open_qty <= 0 or flt(so_pieces) <= 0:
		return 0.0
	so_qty = flt(frappe.db.get_value("Sales Order Item", sales_order_item, "stock_qty"))
	if so_qty <= 0:
		return 0.0
	return float(round(flt(so_pieces) * open_qty / so_qty))


class CustomProductionPlan(ERPNextProductionPlan):

	def validate(self):
		super().validate()
		self.validate_production_plan()

	@frappe.whitelist()
	def set_status(self, close: bool | None = None, update_bin: bool = False):
		"""ERPNext's status, plus (fb20): a row whose Sales Order line is closed (Close Lines) counts as done,
		so a plan whose other rows are all produced is Completed instead of In Process for ever."""
		super().set_status(close=close, update_bin=update_bin)
		if close or self.docstatus != 1 or self.status in ("Completed", "Closed", "Cancelled"):
			return
		from madhav.madhav.utils.close_lines import plan_done_by_closed_lines

		if not plan_done_by_closed_lines(self):
			return
		self.status = "Completed"
		if close is not None:  # Re-open on the plan: ERPNext saved its own status already
			self.db_set("status", self.status)
			if update_bin:
				self.update_bin_qty()

	def on_cancel(self):
		super().on_cancel()
		# For Mill stock reserved from this plan stays with its orders (fb11, C4).
		from madhav.madhav.utils.for_mill_plan import note_reservations_stay

		note_reservations_stay(self)

	def validate_production_plan(self):
		for row in self.get("po_items"):  # check correct child table name
			if isinstance(row.length, str):
				row.length = row.length.strip()
			if row.pieces:
				# Nearest whole bar, not cut down (18.94 is 19, not 18).
				row.pieces = int(math.floor(flt(row.pieces) + 0.5))

	@frappe.whitelist()
	def get_items(self):
		self.set("po_items", [])
		if self.get_items_from == "Sales Order":
			with demand_cache():
				self.custom_get_so_items()
		elif self.get_items_from == "Material Request":
			self.get_mr_items()

	@frappe.whitelist()
	def validate_sales_orders(self, sales_order=None):
		"""ERPNext only accepts orders with a line whose qty is above its
		planned qty. An order whose planned quantity was released by a Work
		Order or given away by a Party Transfer can be planned again too."""
		sales_orders = [sales_order] if sales_order else [r.sales_order for r in self.sales_orders if r.sales_order]
		if not sales_orders:
			return
		data = sales_order_query(filters={"company": self.company, "sales_orders": sales_orders})
		available = {d[0] for d in data}
		missing = [so for so in sales_orders if so not in available]
		if missing:
			msg = _("No items are available in the sales order {0} for production").format(missing[0])
			if len(missing) > 1:
				msg = _("No items are available in sales orders {0} for production").format(", ".join(missing))
			frappe.throw(msg, title=_("Production Plan Already Submitted"))

	@frappe.whitelist()
	def get_open_sales_orders(self):
		"""Pull sales orders which are pending to deliver based on criteria selected"""
		with demand_cache():
			open_so = custom_get_sales_orders(self)
		if open_so:
			self.add_so_in_table(open_so)
		else:
			frappe.msgprint(_("Sales orders are not available for production"))

	def add_so_in_table(self, open_so):
		super().add_so_in_table(open_so)
		names = [row.sales_order for row in self.sales_orders if row.sales_order]
		if not names:
			return
		po_by_so = {
			row.name: row.po_no
			for row in frappe.get_all(
				"Sales Order",
				filters={"name": ["in", names]},
				fields=["name", "po_no"],
			)
		}
		for row in self.sales_orders:
			row.po_no = po_by_so.get(row.sales_order) or ""

	def custom_get_so_items(self):
	# Check for empty table or empty rows
		if not self.get("sales_orders") or not self.get_so_mr_list(
			"sales_order", "sales_orders"
		):
			frappe.throw(
				_("Please fill the Sales Orders table"),
				title=_("Sales Orders Required"),
			)

		so_list = self.get_so_mr_list("sales_order", "sales_orders")
		# A finished order is never planned (team, Observation 7), even when a
		# plan saved earlier still lists it.
		so_list = [
			so for so in so_list
			if frappe.db.get_value("Sales Order", so, "status") not in ORDER_STATUSES_NOT_TO_PLAN
		] or [""]

		bom = frappe.qb.DocType("BOM")
		so_item = frappe.qb.DocType("Sales Order Item")

		items_subquery = (
			frappe.qb.from_(bom)
			.select(bom.name)
			.where(bom.is_active == 1)
		)

		item = frappe.qb.DocType("Item")

		# A line whose Work Orders cover its whole qty can still have
		# something to plan when a Work Order was closed / cancelled or its
		# stock was given to another party; the Python rule below decides.
		open_to_plan = so_item.qty > so_item.work_order_qty
		reduced_lines = lines_with_planned_reductions(
			frappe.get_all(
				"Sales Order Item",
				filters={"parent": ["in", so_list], "docstatus": 1},
				pluck="name",
			)
		)
		frappe.flags.pp_reduced_lines = reduced_lines
		if reduced_lines:
			open_to_plan = open_to_plan | so_item.name.isin(list(reduced_lines))

		items_query = (
			frappe.qb.from_(so_item)
			.select(
				so_item.parent,
				so_item.item_code,
				so_item.warehouse,
				so_item.remarks,
				so_item.assorted_length,
				so_item.qty,
				so_item.production_plan_pieces,
				so_item.work_order_qty,
				so_item.delivered_qty,
				so_item.conversion_factor,
				so_item.description,
				so_item.name,
				so_item.bom_no,
			)
			.distinct()
			.where(
				(so_item.parent.isin(so_list))
				& (so_item.docstatus == 1)
				& (so_item.is_manufacture == 1)
				& open_to_plan
			)
		)

		# MAD-246: a closed line needs no more production.
		from madhav.madhav.utils.close_lines import FIELD as LINE_CLOSED, has_field as line_closed_field

		if line_closed_field():
			items_query = items_query.where(so_item[LINE_CLOSED] == 0)

		if self.item_name:
			items_query = items_query.where(
				so_item.item_name.like(f"%{self.item_name}%")
			)

		if self.item_code and frappe.db.exists("Item", self.item_code):
			items_query = items_query.where(
				so_item.item_code == self.item_code
			)
			items_subquery = items_subquery.where(
				self.get_bom_item_condition()
				or bom.item == so_item.item_code
			)

		items_query = items_query.where(
			ExistsCriterion(items_subquery)
		)

		items = items_query.run(as_dict=True)

		for item in items:
			item.pending_qty = (
				flt(item.qty)
				- max(item.work_order_qty, item.delivered_qty, 0)
			) * item.conversion_factor
			# ERPNext's add_items() skips rows with no pending qty. A line
			# whose Work Orders cover its whole qty can still need planning
			# after a Work Order release or a Party Transfer, so give it the
			# remaining qty now (the loop below sets the final figure).
			if item.name in reduced_lines:
				item.pending_qty = get_remaining_unreserved_stock_qty(item.name)

		pi = frappe.qb.DocType("Packed Item")

		pending_qty = (
			frappe.qb.terms.Case()
			.when(
				(so_item.work_order_qty > so_item.delivered_qty),
				(
					(
						(so_item.qty - so_item.work_order_qty) * pi.qty
					)
					/ so_item.qty
				),
			)
			.else_(
				(
					(
						(so_item.qty - so_item.delivered_qty) * pi.qty
					)
					/ so_item.qty
				)
			)
		)

		packed_items_query = (
			frappe.qb.from_(so_item)
			.from_(pi)
			.select(
				pi.parent,
				pi.item_code,
				pi.warehouse.as_("warehouse"),
				pending_qty.as_("pending_qty"),
				pi.parent_item,
				pi.description,
				so_item.name,
			)
			.distinct()
			.where(
				(so_item.parent == pi.parent)
				& (so_item.docstatus == 1)
				& (pi.parent_item == so_item.item_code)
				& (so_item.parent.isin(so_list))
				& (
					(
						(so_item.work_order_qty > so_item.delivered_qty)
						& (so_item.qty > so_item.work_order_qty)
					)
					| (
						(so_item.work_order_qty <= so_item.delivered_qty)
						& (so_item.qty > so_item.delivered_qty)
					)
				)
				& (
					ExistsCriterion(
						frappe.qb.from_(bom)
						.select(bom.name)
						.where(
							(bom.item == pi.item_code)
							& (bom.is_active == 1)
						)
					)
				)
			)
		)

		if self.item_code:
			packed_items_query = packed_items_query.where(
				so_item.item_code == self.item_code
			)

		packed_items = packed_items_query.run(as_dict=True)
		self.add_items(items + packed_items)

		for row in self.po_items:
			if row.sales_order_item:
				so_item_row = frappe.db.get_value(
					"Sales Order Item",
					row.sales_order_item,
					[
						"pieces",
						"remarks",
						"production_plan_pieces",
						"length_size",
						"assorted_length",
					],
					as_dict=True,
				)

				if so_item_row:
					row.pending_pieces = so_item_row.production_plan_pieces or 0

					row.pieces = get_remaining_pieces_for_new_production_plan(
						row.sales_order_item,
						flt(so_item_row.pieces or 0),
						flt(so_item_row.production_plan_pieces or 0),
					)

					row.assorted_length = so_item_row.assorted_length
					row.remark = so_item_row.remarks

					row.section_weight = frappe.db.get_value(
						"Item", row.item_code, "weight_per_meter"
					)
					if so_item_row.length_size:
						row.length = meters_to_inches(so_item_row.length_size)
						row.length_size_m = so_item_row.length_size or 0.0

					# Remaining = SO pending − already planned on submitted PPs.
					# Reservations do not open that tonnage for a new plan.
					row.planned_qty = get_remaining_unreserved_stock_qty(
						row.sales_order_item
					)

			if row.sales_order:
				so_details = frappe.db.get_value(
					"Sales Order",
					row.sales_order,
					["customer", "customer_name"],
					as_dict=True,
				)
				if so_details:
					row.customer = so_details.customer or ""
					row.customer_name = so_details.customer_name or ""

		# Drop lines fully covered by existing reservations (both qty
		# and pieces). New rows have no name yet, so filtering by name
		# also removed every other line on the same plan.
		self.set(
			"po_items",
			[
				row
				for row in self.po_items
				if not (flt(row.planned_qty or 0) <= 0 and flt(row.pieces or 0) <= 0)
			],
		)

		self.calculate_total_planned_qty()

def custom_get_sales_orders(self):
	bom = frappe.qb.DocType("BOM")
	pi = frappe.qb.DocType("Packed Item")
	so = frappe.qb.DocType("Sales Order")
	so_item = frappe.qb.DocType("Sales Order Item")

	open_so_subquery1 = frappe.qb.from_(bom).select(bom.name).where(bom.is_active == 1)

	open_so_subquery2 = (
		frappe.qb.from_(pi)
		.select(pi.name)
		.where(
			(pi.parent == so.name)
			& (pi.parent_item == so_item.item_code)
			& (
				ExistsCriterion(
					frappe.qb.from_(bom)
					.select(bom.name)
					.where((bom.item == pi.item_code) & (bom.is_active == 1))
				)
			)
		)
	)

	item = frappe.qb.DocType("Item")

	# Lines fully covered by submitted plans can still have something to
	# plan after a Work Order release or a Party Transfer; the remaining
	# qty rule further down decides per line.
	open_to_plan = so_item.qty > so_item.production_plan_qty
	reduced_lines = lines_with_planned_reductions(open_orders_only=True)
	frappe.flags.pp_reduced_lines = reduced_lines
	if reduced_lines:
		open_to_plan = open_to_plan | so_item.name.isin(list(reduced_lines))

	open_so_query = (
		frappe.qb.from_(so)
		.join(so_item).on(so_item.parent == so.name)
		.select(
			so.name,
			so.transaction_date,
			so.customer,
			so.base_grand_total,
			so_item.name.as_("so_detail"),
			so_item.qty.as_("so_line_qty"),
			so_item.pieces.as_("so_line_pieces"),
			so_item.production_plan_pieces.as_("so_line_pp_pieces"),
		)
		.distinct()
		.where(
			(so.docstatus == 1)
			& (so.status.notin(list(ORDER_STATUSES_NOT_TO_PLAN)))
			& (so.company == self.company)
			& open_to_plan
			# Fully delivered lines have nothing left to produce.
			& (so_item.qty > so_item.delivered_qty)
			# Only lines we roll: Get Items takes is_manufacture lines only, so an order
			# whose matching line is a trading item gave no row (audit 8 Dec 2026, MAD-172:
			# 65X65 listed 34 orders, none gave a row).
			& (so_item.is_manufacture == 1)
		)
	)

	if self.item_name:
		open_so_query = open_so_query.where(
			so_item.item_name.like(f"%{self.item_name}%")
		)

	date_field_mapper = {
		"from_date": so.transaction_date >= self.from_date,
		"to_date": so.transaction_date <= self.to_date,
		"from_delivery_date": so_item.delivery_date >= self.from_delivery_date,
		"to_delivery_date": so_item.delivery_date <= self.to_delivery_date,
	}

	for field, value in date_field_mapper.items():
		if self.get(field):
			open_so_query = open_so_query.where(value)

	for field in ("customer", "project", "sales_order_status"):
		if self.get(field):
			so_field = "status" if field == "sales_order_status" else field
			open_so_query = open_so_query.where(so[so_field] == self.get(field))

	if self.item_code and frappe.db.exists("Item", self.item_code):
		open_so_query = open_so_query.where(so_item.item_code == self.item_code)
		open_so_subquery1 = open_so_subquery1.where(
			self.get_bom_item_condition() or bom.item == so_item.item_code
		)

	open_so_query = open_so_query.where(
		ExistsCriterion(open_so_subquery1) | ExistsCriterion(open_so_subquery2)
	)

	open_so = open_so_query.run(as_dict=True)

	# Keep an SO only when at least one matching line still has qty or
	# pieces to plan after deliveries, plans and reservations - the same
	# rule Get Items uses to keep a row.
	result, seen = [], set()
	for row in open_so:
		if row.name in seen:
			continue
		qty_left = get_remaining_unreserved_stock_qty(row.so_detail)
		pieces_left = (
			get_remaining_pieces_for_new_production_plan(
				row.so_detail, flt(row.so_line_pieces), flt(row.so_line_pp_pieces)
			)
			if flt(row.so_line_pieces) > 0
			else 0
		)
		if qty_left <= 0 and pieces_left <= 0:
			continue
		seen.add(row.name)
		result.append(
			frappe._dict(
				name=row.name,
				transaction_date=row.transaction_date,
				customer=row.customer,
				base_grand_total=row.base_grand_total,
			)
		)

	return result


@frappe.whitelist()
def sales_order_query(doctype=None, txt=None, searchfield=None, start=None, page_len=None, filters=None):
	"""ERPNext's sales_order_query, also listing orders whose planned quantity
	was released (closed / cancelled Work Order) or given to another order."""
	frappe.has_permission("Production Plan", throw=True)
	filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})

	so_table = frappe.qb.DocType("Sales Order")
	table = frappe.qb.DocType("Sales Order Item")
	open_to_plan = table.qty > table.production_plan_qty
	reduced = lines_with_planned_reductions(open_orders_only=True)
	if reduced:
		open_to_plan = open_to_plan | table.name.isin(list(reduced))

	query = (
		frappe.qb.from_(so_table)
		.join(table)
		.on(table.parent == so_table.name)
		.select(table.parent)
		.distinct()
		.where(open_to_plan & (table.docstatus == 1))
		# Same orders as Get Sales Orders: a finished order is not planned
		# (team, Observation 7). validate_sales_orders uses this query too.
		.where(so_table.status.notin(list(ORDER_STATUSES_NOT_TO_PLAN)))
	)
	if filters.get("company"):
		query = query.where(so_table.company == filters.get("company"))
	if filters.get("sales_orders"):
		query = query.where(so_table.name.isin(filters.get("sales_orders")))
	if filters.get("item_code"):
		query = query.where(table.item_code == filters.get("item_code"))
	if not filters.get("sales_orders"):
		# The picker lists orders with a line we roll (as Get Sales Orders, MAD-172).
		# The save check (validate_sales_orders) passes its own orders and is left as it was,
		# so a plan drafted before this keeps saving.
		query = query.where(table.is_manufacture == 1)
	if txt:
		query = query.where(table.parent.like(f"%{txt}%"))
	if page_len:
		query = query.limit(page_len)
	if start:
		query = query.offset(start)
	return query.run()
