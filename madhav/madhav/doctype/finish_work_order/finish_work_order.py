# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now, nowdate, nowtime
from frappe.utils import flt, cint
from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import get_available_qty_to_reserve
from madhav.madhav.utils.stock_piece_utils import absorb_rounding_dust
from madhav.madhav.utils.close_sales_order import is_for_mill
from madhav.madhav.utils.production_allowance import order_allowance, row_uses_order_allowance, rows_by_order
from madhav.api import FINISHED_ORDER_STATUSES

# MAD-253 (team, 21 Dec 2026): a row made into For Mill (EXTRA) is free stock,
# not the order's. These row fields name the order or its customer.
FOR_MILL_CLEARED_FIELDS = ("party", "party_name", "po_no", "sales_order", "old_sales_order")


def clear_for_mill_party(row):
    """Blank the customer and order on a row whose Target Warehouse is For Mill
    (EXTRA). Returns True when something was cleared."""
    if not is_for_mill(row.get("target_warehouse")):
        return False
    cleared = False
    for field in FOR_MILL_CLEARED_FIELDS:
        if row.get(field):
            setattr(row, field, None)
            cleared = True
    return cleared


# Finished output is treated as 97.5% of input. Required RM is therefore
# (Total Work Order Qty + Scrap Qty) / 0.975; entered RM must be >= that.
RM_YIELD_FACTOR = 0.975

# Where every Finish Work Order is posted (MAD-062).
DEFAULT_FWO_COST_CENTER = "Rolling Division - MUPL"
DEFAULT_FWO_BRANCH = "Rolling Division"


def _pwo_basis_qty(row):
	"""Qty used for both raw-material share and finished-goods output.

	Team feedback 12 (10 Dec 2026), MAD-182 / MAD-188 / MAD-198: always the
	actual weight, Actual Ready Qty, "whether in sale order deliver as qty is
	marked or not", so the raw material is consumed against what was made.
	Before, a Sales Order row with Deliver as Qty off posted Calculated Qty
	(the section weight). Billing is unchanged: the Delivery Note bills the
	invoice weight on Deliver-as-Qty orders and the section weight on the
	others.
	"""
	return flt(getattr(row, "ready_qty", 0))


def qty_needed_to_cover_fg(wo_qty, produced_qty, fg_qty, precision=3, overproduction_pct=0):
	"""Smallest Work Order qty that lets ERPNext accept this manufacture.

	Deliver-as-qty-off posts mill Calculated Qty (pieces × length ×
	section weight), often above the planned WO qty (0.218 vs 0.2). ERPNext's
	Manufacture Stock Entry and WorkOrder.update_work_order_qty refuse FG
	once produced + this entry is above WO.qty × (1 + Manufacturing Settings
	overproduction %).

	Inside that allowance the Work Order keeps its planned qty (team answer
	2.3, 1 Dec 2026: Qty To Manufacture stays at the plan and Manufactured
	shows what the mill made, as on every Work Order before 7 Nov). Only past
	it is the qty raised, and only to (produced + this entry) ÷
	(1 + overproduction %), rounded up. At 0 % that is produced + this
	entry, the earlier behaviour.
	"""
	current = _round_qty(wo_qty, precision)
	total = _round_qty(produced_qty, precision) + _round_qty(fg_qty, precision)
	multiplier = 1 + max(flt(overproduction_pct), 0) / 100.0
	if total <= current * multiplier + 1e-9:
		return current
	factor = 10 ** precision
	needed = math.ceil(total / multiplier * factor - 1e-6) / factor
	if needed * multiplier < total - 1e-9:
		needed += 1.0 / factor
	return max(current, _round_qty(needed, precision))


def get_overproduction_pct():
	return flt(
		frappe.db.get_single_value("Manufacturing Settings", "overproduction_percentage_for_work_order")
	)


def restored_wo_qty_after_fwo_cancel(wo_qty, produced_qty, planned_remaining, precision=3):
	"""Undo a mill expansion of WO.qty. Never go below already-produced.

	``planned_remaining`` is the Finish Work Order row qty (WO remaining
	at fetch). Skip when it is 0 so restore does not wipe a WO that was
	never expanded.
	"""
	planned_remaining = _round_qty(planned_remaining, precision)
	if planned_remaining <= 0:
		return _round_qty(wo_qty, precision)
	original = _round_qty(produced_qty, precision) + planned_remaining
	current = _round_qty(wo_qty, precision)
	if current > original:
		return original
	return current


def ensure_work_order_covers_fg(work_order, fg_qty, precision=3):
	"""Raise Work Order.qty only when mill FG would pass ERPNext's
	over-production allowance (see qty_needed_to_cover_fg)."""
	if not work_order or flt(fg_qty) <= 0:
		return
	row = frappe.db.get_value(
		"Work Order", work_order, ["qty", "produced_qty"], as_dict=True
	)
	if not row:
		return
	needed = qty_needed_to_cover_fg(
		row.qty, row.produced_qty, fg_qty, precision, overproduction_pct=get_overproduction_pct()
	)
	if needed > _round_qty(row.qty, precision):
		frappe.db.set_value(
			"Work Order", work_order, "qty", needed, update_modified=False
		)
		_recount_sales_order_line(work_order)


def _recount_sales_order_line(work_order):
	"""Keep Sales Order Item.work_order_qty in step after a direct WO qty change.

	Raising (or restoring) Work Order.qty with db.set_value skips ERPNext's
	recount, which left 34 open order lines below their Work Orders on
	production (Sep-Nov 2026) and Production Plan offered them again.
	"""
	from madhav.madhav.override.work_order import recount_line_work_order_qty

	recount_line_work_order_qty(
		frappe.db.get_value("Work Order", work_order, "sales_order_item")
	)


def work_order_pending_qty(wo_qty, produced_qty, precision=3):
	"""Work Order Pending Qty = Qty - Produced Qty, never below zero.

	Earlier code wrote ``qty - this row's ready qty``, so a Work Order
	finished across two rows (or two Finish Work Orders) only subtracted
	the last row: 6.5 qty, 4.445 made showed 6.095 pending instead of 2.055.
	"""
	return max(_round_qty(flt(wo_qty) - flt(produced_qty), precision), 0)


def row_takes_any_length(row, sales_order_item=None):
	"""Team feedback 12 (10 Dec 2026), MAD-182 / MAD-197: a row with Variation
	keeps its Sales Order and is reserved to the line at the length rolled,
	whatever it is ("system should not restrict with the condition of 2
	mtr"). Variation comes from the Work Order / the order line (Variation
	Allowed); the row's own flag is filled from them on Fetch and on Save."""
	if cint(getattr(row, "make_it_unplanned", 0)):
		return False
	if cint(getattr(row, "variation", 0)):
		return True
	work_order = getattr(row, "work_order", None)
	if work_order and cint(frappe.db.get_value("Work Order", work_order, "variation_allowed")):
		return True
	if sales_order_item:
		from madhav.madhav.utils.assorted_length import line_variation_allowed

		return line_variation_allowed(sales_order_item)
	return False


def so_length_error_for_row(row_idx, item_code, sales_order, length, window):
	"""Message when an FWO row's length is not the Sales Order line's.

	``window`` is ``(min_length, max_length, so_length)`` from
	``get_auto_reserve_length_window``: the exact length (team feedback 9,
	Q9-1b), none on F/L / T/L lines. Returns None when the line has no
	length rule (no check) or the row length matches.
	"""
	min_length, max_length, so_length = window
	if min_length is None:
		return None
	length = flt(length)
	if length <= 0:
		return frappe._(
			"Row {0}: Length is missing for item {1}. Sales Order {2} line length is {3}."
		).format(row_idx, frappe.bold(item_code), frappe.bold(sales_order), so_length)
	if length < min_length or length > max_length:
		return frappe._(
			"Row {0}: Length {1} for item {2} is not the Sales Order {3} line length {4}. "
			"If the order takes another length, tick Variation Allowed on the order line; "
			"otherwise tick Make it unplanned on the row."
		).format(
			row_idx,
			frappe.bold(length),
			frappe.bold(item_code),
			frappe.bold(sales_order),
			so_length,
		)
	return None


def _round_qty(value, precision=3):
	"""Round a qty without depending on frappe.flt precision init."""
	prec = max(0, int(precision or 0))
	return round(flt(value), prec)


def _stock_qty_dust(precision=3):
	"""One Stock Entry qty precision unit (usually 0.001)."""
	prec = max(0, int(precision or 0))
	if not prec:
		return 0.001
	return _round_qty(10 ** (-prec), prec)


def _is_qty_rounding_dust(remaining, precision=3):
	"""True when a pool shortfall is only share/FIFO round-off.

	Multi-WO RM splits and Ready vs Calculated (e.g. 0.925 vs 0.926) often
	leave Still need 0.001 on the last row. That is not a real shortage.
	"""
	return _round_qty(remaining, precision) <= _stock_qty_dust(precision)


def required_rm_from_wo_and_scrap(total_work_order_qty, scrap_qty, precision=3):
	"""Minimum Raw Material qty: (Total WO Qty + Scrap) / 0.975."""
	return flt(
		(flt(total_work_order_qty) + flt(scrap_qty)) / RM_YIELD_FACTOR,
		precision,
	)


class FinishWorkOrder(Document):
    def before_cancel(self):
        # Team feedback 12, MAD-208: corrections (and cancels) within 72 hours,
        # and only while the batches made are untouched.
        from madhav.madhav.doctype.finish_work_order.correction import check_correction_allowed

        check_correction_allowed(self)

    def on_cancel(self):
        for row in self.pending_work_orders:
            # Cancel SRE first (filter docstatus=1 so a previously-cancelled
            # SRE from a failed attempt doesn't mask the active one)
            sre_name = frappe.db.get_value(
                "Stock Reservation Entry",
                {
                    "from_voucher_type": self.doctype,
                    "from_voucher_no": self.name,
                    "from_voucher_detail_no": row.name,
                    "docstatus": 1,
                },
                "name",
            )

            if sre_name:
                sre = frappe.get_doc("Stock Reservation Entry", sre_name)
                sre.cancel()
                sre.db_set("from_voucher_no", "")

            # Cancel SE immediately after its SRE so the reservation is
            # cleared before the stock ledger validation runs
            had_stock_entry = bool(row.stock_entry_reference)
            if row.stock_entry_reference:
                se = frappe.get_doc("Stock Entry", row.stock_entry_reference)
                if se.docstatus == 1:
                    se.flags.ignore_links = True
                    se.cancel()
                if not self.flags.madhav_correction:
                    # A correction keeps the link, so the amended copy can find
                    # when the production was first submitted (MAD-208).
                    row.db_set("stock_entry_reference", "")

            if had_stock_entry and not row.make_it_unplanned:
                self._restore_work_order_progress(row)

            if row.make_it_unplanned == 1:
                if frappe.db.exists("Work Order", row.work_order):
                    wo = frappe.get_doc("Work Order", row.work_order)
                    if wo.docstatus == 1:
                        wo.flags.ignore_links = True
                        wo.cancel()
                row.db_set("work_order", "")

    def _restore_work_order_progress(self, row):
        if not row.work_order or not frappe.db.exists("Work Order", row.work_order):
            return

        wo = frappe.get_doc("Work Order", row.work_order)
        if wo.docstatus != 1:
            return

        restored_qty = restored_wo_qty_after_fwo_cancel(
            wo.qty, getattr(wo, "produced_qty", 0), getattr(row, "qty", 0)
        )
        if flt(restored_qty, 3) != flt(wo.qty, 3):
            wo.db_set("qty", restored_qty)
            _recount_sales_order_line(row.work_order)

        # The Manufacture Stock Entry's own cancel hook
        # (doc_events/stock_entry.on_cancel) has already taken this row's
        # pieces off completed_pcs; taking them off again counted a cancelled
        # (or corrected, MAD-208) order's bars twice.
        completed_pcs = max(flt(wo.completed_pcs or 0), 0)
        total_pcs = flt(wo.pieces or 0)
        # Stock Entry was cancelled just before this, so produced_qty is
        # already back to its true value.
        pending_qty = work_order_pending_qty(restored_qty, getattr(wo, "produced_qty", 0))

        wo.db_set("completed_pcs", completed_pcs)
        wo.db_set("pending_pcs", max(total_pcs - completed_pcs, 0))
        wo.db_set("pending_qty", pending_qty)

    def on_update(self):
        if self.docstatus == 0:
            self.create_unplanned_work_orders()

    def _collect_save_error(self, message, title=None):
        """Queue every error on manual Save; throw immediately on Submit.

        Fetch auto-save never reaches this. Submit keeps the original
        first-error ``frappe.throw`` so Approve still behaves as before.
        """
        if not self.flags.get("fwo_collect_errors"):
            frappe.throw(message, title=title)
        errors = self.flags.setdefault("fwo_save_errors", [])
        text = str(message or "").strip()
        if text and text not in errors:
            errors.append(text)
        if title and not self.flags.get("fwo_save_error_title"):
            self.flags.fwo_save_error_title = title

    def _raise_collected_save_errors(self):
        if not self.flags.get("fwo_collect_errors"):
            return
        errors = self.flags.get("fwo_save_errors") or []
        if not errors:
            return
        title = self.flags.get("fwo_save_error_title")
        if len(errors) == 1:
            frappe.throw(errors[0], title=title)
        numbered = "<br><br>".join(
            "{0}. {1}".format(idx, msg) for idx, msg in enumerate(errors, 1)
        )
        frappe.throw(
            numbered,
            title=title or frappe._("Please correct the following before Save"),
        )

    def _set_validation_mode(self, collect):
        """Save collects every error; Submit throws the first one (original)."""
        self.flags.fwo_save_errors = []
        self.flags.fwo_collect_errors = bool(collect)

    def set_row_calculations(self):
        for row in self.pending_work_orders:
            if not row.sales_order:
                row.deliver_as_qty = 1
            if row.ready_qty and row.ready_pieces and row.length_size:
                row.calculated_section_weight = (flt(row.ready_qty) * 1000)/(flt(row.ready_pieces) * flt(row.length_size))
                row.calculated_qty = (flt(row.ready_pieces) * flt(row.standard_weight) * flt(row.length_size)) /1000
            if row.make_it_unplanned:
                row.qty = row.ready_qty
                row.pieces = row.ready_pieces

    def fill_raw_material_batches(self):
        """Team feedback 9 (4 Dec 2026), point 8 / Q9-6: billet batches are filled
        by the ERP, oldest first, never typed.

        A raw-material row of a batch item with a qty and no Batch No takes the
        oldest batches with free stock in its Source Warehouse (production
        date, then creation; a Supplier on the row limits it to that
        supplier's batches). When a batch runs short the row splits: the next
        rows take the next batches, pieces shared by weight. If the stock is
        not enough, the row keeps what there is and Save says how much is
        missing. Since 1 Nov, 86 of 121 billet picks were not the oldest and 24
        were split by hand.
        """
        from madhav.madhav.utils.stock_piece_utils import distribute_integer_pieces

        precision = frappe.get_precision("Stock Entry Detail", "qty") or 3
        taken = {}  # (item, warehouse, batch) -> qty already on this FWO
        for rm in self.raw_materials or []:
            if rm.batch_no and flt(rm.qty) > 0:
                key = (rm.item_code, rm.source_warehouse, rm.batch_no)
                taken[key] = flt(taken.get(key)) + flt(rm.qty)

        new_rows = []
        for rm in list(self.raw_materials or []):
            if rm.batch_no or flt(rm.qty) <= 0 or not rm.item_code or not rm.source_warehouse:
                continue
            if not frappe.get_cached_value("Item", rm.item_code, "has_batch_no"):
                continue
            needed = flt(rm.qty, precision)
            parts = []
            for batch in oldest_free_batches(rm.item_code, rm.source_warehouse, rm.get("supplier")):
                key = (rm.item_code, rm.source_warehouse, batch.batch_no)
                free = flt(flt(batch.qty) - flt(taken.get(key)), precision)
                if free <= 0:
                    continue
                take = flt(min(free, needed), precision)
                parts.append((batch, take))
                taken[key] = flt(taken.get(key)) + take
                needed = flt(needed - take, precision)
                if needed <= 0:
                    break
            self.flags.setdefault("rm_batch_reported", set())
            if not parts:
                self.flags.rm_batch_reported.add(rm.idx)
                self._collect_save_error(
                    frappe._("Row #{0}: no free stock of {1} in {2}{3}.").format(
                        rm.idx,
                        frappe.bold(rm.item_code),
                        frappe.bold(rm.source_warehouse),
                        frappe._(" from supplier {0}").format(frappe.bold(rm.supplier)) if rm.get("supplier") else "",
                    ),
                    title=frappe._("Raw Material Stock"),
                )
                continue
            if needed > 0:
                self._collect_save_error(
                    frappe._("Row #{0}: only {1} of {2} free in {3}{4}; {5} more is needed.").format(
                        rm.idx,
                        flt(flt(rm.qty) - needed, precision),
                        frappe.bold(rm.item_code),
                        frappe.bold(rm.source_warehouse),
                        frappe._(" from supplier {0}").format(frappe.bold(rm.supplier)) if rm.get("supplier") else "",
                        needed,
                    ),
                    title=frappe._("Raw Material Stock"),
                )
            pieces = distribute_integer_pieces(cint(rm.pieces), [q for _b, q in parts]) if cint(rm.pieces) else [0] * len(parts)
            for i, (batch, take) in enumerate(parts):
                row = rm if i == 0 else frappe._dict(
                    {f: rm.get(f) for f in ("source_warehouse", "item_code", "item_name", "uom", "work_order", "required_qty")}
                )
                row.batch_no = batch.batch_no
                row.qty = take
                row.available_qty = flt(batch.qty)
                row.length = batch.average_length
                row.section_weight = batch.section_weight
                row.supplier = batch.supplier or rm.get("supplier")
                row.supplier_name = batch.supplier_name or rm.get("supplier_name")
                if cint(rm.pieces):
                    row.pieces = pieces[i]
                if i:
                    new_rows.append((rm, row))
        for after, row in reversed(new_rows):
            child = self.append("raw_materials", dict(row))
            # Keep the split rows right after the row they came from.
            self.raw_materials.remove(child)
            self.raw_materials.insert(self.raw_materials.index(after) + 1, child)
        if new_rows:
            for i, rm in enumerate(self.raw_materials, 1):
                rm.idx = i

    def validate(self):
        # Fetch auto-save only persists QI warehouse / row calcs.
        # Manual Save collects every business error at once.
        # Submit still uses the original first-error throws.
        silent = bool(self.flags.get("fwo_silent_autosave"))
        submitting = getattr(self, "_action", None) == "submit"
        self._set_validation_mode(collect=not silent and not submitting)
        self.clear_for_mill_rows()
        self.apply_quality_inspection_warehouses()
        self.set_default_cost_center()
        self.set_row_calculations()
        self.update_totals()
        self.set_rm_available_qty()
        if silent:
            return

        self.fill_raw_material_batches()
        self.set_rm_available_qty()
        self.check_raw_material_batches()
        # Row-level entry checks. The browser shows some of these as popups /
        # red rows only; enforce them here so Save lists them and Submit
        # (validate runs again) still blocks anything that slipped through.
        self.validate_entry_values()
        self.check_order_allowance()
        # RM is user-entered and split by ready/basis qty. All stock-readiness
        # errors (RM pool, scrap, WH, dimensions) run on manual Save below —
        # not on Fetch auto-save, and not delayed until Approve.
        self.validate_stock_readiness()

    def clear_for_mill_rows(self):
        """MAD-253: rows made into For Mill (EXTRA) carry no customer or order
        (a row duplicated from an order's row kept them), so the stock is free:
        no Sales Order length check, no Quality Inspection, no reservation."""
        for row in self.pending_work_orders or []:
            clear_for_mill_party(row)

    def set_rm_available_qty(self):
        """MAD-235: each raw-material row shows the item's free stock in its Source Warehouse
        (Available in Warehouse), before and after a batch is picked."""
        if self.docstatus == 2:
            return
        cache = {}
        for row in self.raw_materials or []:
            if not (row.item_code and row.source_warehouse):
                row.item_available_qty = 0
                continue
            key = (row.item_code, row.source_warehouse, row.get("supplier") or None)
            if key not in cache:
                cache[key] = get_rm_available_qty(*key)
            row.item_available_qty = cache[key]

    def check_raw_material_batches(self):
        for row in self.raw_materials:
            if not row.item_code:
                continue
            # Zero-qty RM rows are skipped in the consume pool (same as before).
            # Do not hard-block the whole FWO — unused / extra BOM lines with
            # qty 0 were previously allowed and must stay allowed on demo.
            has_batch_no = frappe.get_cached_value("Item", row.item_code, "has_batch_no")
            # A row without a Source Warehouse gets the "set the Source
            # Warehouse" message instead: the batch can't be typed any more, it
            # is filled on Save once the warehouse is there (feedback 9).
            if (
                has_batch_no and not row.batch_no and flt(row.qty) > 0
                and row.source_warehouse
                and row.idx not in (self.flags.get("rm_batch_reported") or ())
            ):
                self._collect_save_error(
                    frappe._("Row #{0}: Batch No is required for item {1} (batch-tracked item).").format(
                        row.idx, row.item_code
                    )
                )
            if row.batch_no and flt(row.qty) > 0:
                batch_item = frappe.db.get_value("Batch", row.batch_no, "item")
                if batch_item and batch_item != row.item_code:
                    self._collect_save_error(
                        frappe._(
                            "Row #{0}: Batch {1} belongs to Item {2}, not {3}. "
                            "Use the same item code as on the batch, or pick a batch for {3}."
                        ).format(
                            row.idx,
                            frappe.bold(row.batch_no),
                            frappe.bold(batch_item),
                            frappe.bold(row.item_code),
                        ),
                        title=frappe._("Batch / Item Mismatch"),
                    )

    def set_default_cost_center(self):
        """Every Finish Work Order is posted to the Rolling Division (all 154 since
        September). The company has no default cost center, so a blank header used
        to fail deep in the Stock Entry with "Cost Center is mandatory for Item
        RM000085" (WO MFG-WO-2026-05117, 21 Nov). Fill the usual values when blank."""
        if not self.cost_center and frappe.db.exists("Cost Center", DEFAULT_FWO_COST_CENTER):
            self.cost_center = DEFAULT_FWO_COST_CENTER
        if not self.branch and frappe.db.exists("Branch", DEFAULT_FWO_BRANCH):
            self.branch = DEFAULT_FWO_BRANCH

    def validate_entry_values(self):
        """Reject invalid user entries on Pending WO, Raw Material and Scrap rows.

        Mirrors the client-side rules in finish_work_order.js (overproduction
        cap, ±20% section-weight band) and adds the basic sanity checks that
        were missing (negative / fractional pieces, qty without pieces).
        Rows with no Ready Qty and no Ready Pieces are not being finished and
        are skipped.
        """
        precision = frappe.get_precision("Stock Entry Detail", "qty") or 3
        over_pct = flt(
            frappe.db.get_single_value(
                "Manufacturing Settings", "overproduction_percentage_for_work_order"
            )
        )
        multiplier = 1 + over_pct / 100.0

        for row in self.pending_work_orders or []:
            ready_qty = flt(row.ready_qty)
            ready_pcs = flt(row.ready_pieces)
            length = flt(row.length_size)
            label = frappe._("Pending Work Orders Row {0} ({1})").format(
                row.idx, frappe.bold(row.item or row.work_order or "")
            )

            negatives = [
                frappe._(field_label)
                for field_label, value in (
                    ("Actual Ready Qty", ready_qty),
                    ("Ready Pieces", ready_pcs),
                    ("Length Size", length),
                )
                if value < 0
            ]
            if negatives:
                self._collect_save_error(
                    frappe._("{0}: {1} cannot be negative.").format(
                        label, ", ".join(negatives)
                    ),
                    title=frappe._("Invalid Entry"),
                )
                continue

            if ready_qty <= 0 and ready_pcs <= 0:
                continue

            if ready_pcs != int(ready_pcs):
                self._collect_save_error(
                    frappe._("{0}: Ready Pieces must be a whole number, got {1}.").format(
                        label, ready_pcs
                    ),
                    title=frappe._("Invalid Entry"),
                )
            if ready_qty > 0 and ready_pcs <= 0:
                self._collect_save_error(
                    frappe._(
                        "{0}: Actual Ready Qty is {1} but Ready Pieces is 0. Enter Ready Pieces."
                    ).format(label, ready_qty),
                    title=frappe._("Invalid Entry"),
                )
            if ready_pcs > 0 and ready_qty <= 0:
                self._collect_save_error(
                    frappe._(
                        "{0}: Ready Pieces is {1} but Actual Ready Qty is 0. Enter Actual Ready Qty."
                    ).format(label, ready_pcs),
                    title=frappe._("Invalid Entry"),
                )
            if length <= 0:
                self._collect_save_error(
                    frappe._("{0}: Length Size must be greater than 0.").format(label),
                    title=frappe._("Invalid Entry"),
                )

            if row_uses_order_allowance(row):
                pass  # with the order's other rows, below (check_order_allowance)
            elif not cint(row.make_it_unplanned):
                # Strict cap, compared at stock precision: anything above
                # Qty × (1 + overproduction %) is rejected, even 0.001
                # (e.g. 0.462 at 100% → 0.924 allowed, 0.925 rejected).
                max_qty = flt(flt(row.qty) * multiplier, precision)
                if flt(row.qty) > 0 and flt(ready_qty, precision) > max_qty:
                    self._collect_save_error(
                        frappe._(
                            "{0}: Actual Ready Qty {1} is more than Qty {2} + {3}% overproduction (max {4})."
                        ).format(label, ready_qty, flt(row.qty), over_pct, flt(max_qty, precision)),
                        title=frappe._("Invalid Entry"),
                    )
                # Every row posts Actual Ready Qty (team feedback 12), so the
                # check above is the cap on what goes into stock.
                max_pcs = flt(row.pieces) * multiplier
                if flt(row.pieces) > 0 and ready_pcs > max_pcs:
                    self._collect_save_error(
                        frappe._(
                            "{0}: Ready Pieces {1} is more than Pieces {2} + {3}% overproduction (max {4})."
                        ).format(label, ready_pcs, flt(row.pieces), over_pct, flt(max_pcs, 2)),
                        title=frappe._("Invalid Entry"),
                    )

            standard = flt(row.standard_weight)
            if ready_qty > 0 and ready_pcs > 0 and length > 0 and standard > 0:
                section_weight = ready_qty * 1000 / (ready_pcs * length)
                low, high = standard * 0.80, standard * 1.20
                if section_weight < low or section_weight > high:
                    self._collect_save_error(
                        frappe._(
                            "{0}: Calculated section weight {1} kg/m is outside ±20% of standard "
                            "{2} kg/m (allowed {3} – {4}). Check Actual Ready Qty, Ready Pieces "
                            "and Length Size."
                        ).format(
                            label,
                            flt(section_weight, 3),
                            standard,
                            flt(low, 3),
                            flt(high, 3),
                        ),
                        title=frappe._("Invalid Entry"),
                    )

        for row in self.raw_materials or []:
            label = frappe._("Raw Materials Row {0}").format(row.idx)
            if flt(row.qty) < 0 or flt(row.pieces) < 0:
                self._collect_save_error(
                    frappe._("{0}: Qty and Pieces cannot be negative.").format(label),
                    title=frappe._("Invalid Entry"),
                )
            elif flt(row.qty) > 0 and not row.item_code:
                self._collect_save_error(
                    frappe._("{0}: Item is required when Qty is entered.").format(label),
                    title=frappe._("Invalid Entry"),
                )

        for row in self.scrap_items or []:
            label = frappe._("Scrap Items Row {0}").format(row.idx)
            if flt(row.qty) < 0:
                self._collect_save_error(
                    frappe._("{0}: Qty cannot be negative.").format(label),
                    title=frappe._("Invalid Entry"),
                )
            elif flt(row.qty) > 0 and (not row.item or not row.warehouse):
                self._collect_save_error(
                    frappe._("{0}: Item and Warehouse are required when Qty is entered.").format(
                        label
                    ),
                    title=frappe._("Invalid Entry"),
                )

    def check_order_allowance(self):
        """Extra production of an order's rows stays within the order's 20 % (team
        feedback 22, point 4), see order_allowance()."""
        for sales_order, rows in rows_by_order(self.pending_work_orders).items():
            limit = order_allowance(sales_order, rows)
            if limit.extra <= limit.left + 0.0005:
                continue
            self._collect_save_error(
                frappe._(
                    "Pending Work Orders Row {0}: {1} t more than planned for Sales Order {2}, but only {3} t of the "
                    "order's 20% extra ({4} t of its {5} t) is left. Lower Actual Ready Qty, or put the rest on a row "
                    "with Make it unplanned."
                ).format(
                    ", ".join(str(r.idx) for r in rows), flt(limit.extra, 3), frappe.bold(sales_order),
                    flt(limit.left, 3), flt(limit.pool, 3), flt(limit.ordered, 3),
                ),
                title=frappe._("More than the order's 20%"),
            )

    def update_totals(self):
        total_wo_qty = 0
        total_wo_pieces = 0
        total_rm_qty = 0
        total_rm_pieces = 0
        total_scrap_qty = 0
        basis_qtys = []

        for row in self.pending_work_orders:
            total_wo_qty += row.ready_qty or 0
            total_wo_pieces += row.ready_pieces or 0
            basis_qtys.append(_pwo_basis_qty(row))

        for row in self.raw_materials:
            # Zero-qty raw material lines stay allowed and do not count.
            total_rm_qty += row.qty or 0
            total_rm_pieces += row.pieces or 0

        for row in self.scrap_items:
            total_scrap_qty += row.qty or 0

        self.total_work_order_qty = total_wo_qty
        self.total_work_order_pieces = total_wo_pieces
        self.total_raw_material_qty = total_rm_qty
        self.total_raw_material_pieces = total_rm_pieces
        self.scrap_qty = total_scrap_qty

        basis_total = sum(basis_qtys)
        # Prevent division by zero. A zero work-order total leaves the ratios at 0.
        if basis_total:
            self.scrap_ratio = total_scrap_qty / basis_total
            self.consumption_ratio = total_rm_qty / basis_total
        else:
            self.scrap_ratio = 0
            self.consumption_ratio = 0

        precision = frappe.get_precision("Stock Entry Detail", "qty") or 3
        if basis_total:
            consumptions = [
                basis * self.consumption_ratio for basis in basis_qtys
            ]
            scrap_shares = [
                basis * self.scrap_ratio for basis in basis_qtys
            ]
        else:
            consumptions = [0 for _basis in basis_qtys]
            scrap_shares = [0 for _basis in basis_qtys]
        consumptions = absorb_rounding_dust(consumptions, total_rm_qty, precision)
        scrap_shares = absorb_rounding_dust(scrap_shares, total_scrap_qty, precision)

        for row, consumption, scrap_qty in zip(
            self.pending_work_orders, consumptions, scrap_shares
        ):
            row.consumption = consumption
            row.scrap_qty = scrap_qty

    def create_unplanned_work_orders(self):

        for row in self.pending_work_orders:

            if row.make_it_unplanned and not row.work_order:

                new_wo = self.create_new_work_order(row)
                row.db_set("work_order", new_wo)

    def create_new_work_order(self, row):

        wo = frappe.new_doc("Work Order")

        # ---- Core Fields ----
        wo.production_item = row.item
        wo.qty = _pwo_basis_qty(row) or row.ready_qty
        wo.stock_uom = row.stock_uom
        wo.company = self.company
        wo.fg_warehouse = row.target_warehouse
        bom = frappe.get_value("BOM", {"item": row.item, "is_default": 1}, "name")
        wo.bom_no = bom

        # ---- Custom / Extended Fields ----
        wo.length = row.length_size
        wo.pieces = row.ready_pieces

        # ---- Optional Clean Defaults ----
        wo.skip_transfer = 1

        # ---- Reference Tracking ----
        wo.custom_reference_wo = row.old_work_order
        wo.custom_finish_doc = self.name

        wo.insert(ignore_permissions=True)
        wo.submit()

        return wo.name


    def create_fg_stock_reservation(
        self,
        item_code,
        warehouse,
        qty,
        so_qty,
        name,
        stock_uom,
        work_order,
        sales_order=None,
        sales_order_item=None,
        batch_no=None,
        quality_required=False,
        from_voucher_type = None,
        from_voucher_no = None,
        from_voucher_detail_no = None,
        length=None,
        any_length=False,
    ):
        from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
            get_auto_reserve_available_qty,
            get_batch_available_qty,
            floor_qty,
            calc_proportional_pieces,
            validate_length_for_so_reservation,
        )

        if not sales_order:
            return
        if is_for_mill(warehouse):
            # MAD-253: For Mill (EXTRA) stock stays free and unreserved.
            return
        from madhav.madhav.utils.extra_production import is_extra_production_order

        if is_extra_production_order(sales_order):
            # MAD-254: extra production stays free stock in For Mill (EXTRA).
            frappe.logger("madhav.reservation").info(
                f"No stock reservation for {item_code} in WO {work_order}: SO {sales_order} is extra production."
            )
            return
        from madhav.madhav.utils.close_sales_order import skip_reservation_for_closed_order

        if skip_reservation_for_closed_order(sales_order, item_code):
            return
        if quality_required:
            # Normal flow (goods wait for QC), not an error: log file only.
            frappe.logger("madhav.reservation").info(
                f"Skipping stock reservation for {item_code} in WO {work_order} linked to SO {sales_order} because quality inspection is required."
            )
            return

        # Point 4: reserve only when FWO target warehouse matches SO item warehouse.
        so_warehouse = frappe.db.get_value(
            "Sales Order Item", sales_order_item, "warehouse"
        ) if sales_order_item else None
        if not so_warehouse or so_warehouse != warehouse:
            frappe.msgprint(
                frappe._(
                    "Stock reservation skipped for {0}: Finish Work Order target "
                    "warehouse {1} does not match Sales Order warehouse {2}."
                ).format(
                    frappe.bold(item_code),
                    frappe.bold(warehouse or "-"),
                    frappe.bold(so_warehouse or "-"),
                ),
                title=frappe._("Reservation Skipped"),
                indicator="orange",
                alert=True,
            )
            return

        # GET SO ITEM
        so_items = frappe.get_all(
            "Sales Order Item",
            filters={
                "parent": sales_order,
                "item_code": item_code,
                "name": sales_order_item,
                "docstatus": 1
            },
            fields=["name", "qty", "delivered_qty", "stock_qty", "conversion_factor"]
        )

        if not so_items:
            frappe.throw(f"SO Item not found for {item_code} in {sales_order}")

        item = so_items[0]
        so_detail = item.name

        # The length rolled must be the line's (any length on F/L / T/L),
        # except on a row with Variation: it is reserved to the line at the
        # length rolled (team feedback 12, MAD-182 / MAD-197).
        if not any_length:
            validate_length_for_so_reservation(
                so_detail,
                length,
                sales_order=sales_order,
                item_code=item_code,
                batch_no=batch_no,
            )

        # Client-confirmed: Max Reserved = Total SO Qty + Over Reservation
        # Allowance % from Stock Settings (e.g. 20% → up to 120% of SO total).
        over_pct = flt(
            frappe.db.get_single_value("Stock Settings", "over_reservation_allowance") or 0
        )
        so_available_qty = get_auto_reserve_available_qty(sales_order)

        if so_available_qty <= 0:
            frappe.msgprint(
                frappe._(
                    "Stock reservation skipped for {0}: Sales Order {1} has no "
                    "remaining quantity within the Over Reservation Allowance "
                    "(Stock Settings allowance: {2}%)."
                ).format(
                    frappe.bold(item_code),
                    frappe.bold(sales_order),
                    frappe.bold(over_pct),
                ),
                title=frappe._("Reservation Skipped"),
                indicator="orange",
                alert=True,
            )
            return

        requested_qty = flt(qty)
        reserve_qty = min(requested_qty, so_available_qty)

        # BATCH / ITEM AVAILABILITY - warehouse-scoped, same helper as BWRT
        has_batch_no = frappe.get_cached_value("Item", item_code, "has_batch_no")

        if batch_no and has_batch_no:
            actual_available_qty = flt(get_batch_available_qty(item_code, warehouse, batch_no))
        else:
            actual_available_qty = flt(get_available_qty_to_reserve(item_code, warehouse, None))

        if actual_available_qty <= 0:
            frappe.throw(
                f"Item {item_code} has no available stock to reserve "
                f"in warehouse {warehouse}"
                + (
                    f" for batch {batch_no}"
                    if batch_no
                    else ""
                )
            )

        reserve_qty = min(
            flt(reserve_qty),
            actual_available_qty,
        )
        reserve_qty = floor_qty(reserve_qty, 3)

        if reserve_qty <= 0:
            return

        if reserve_qty + 0.0005 < requested_qty:
            frappe.msgprint(
                frappe._(
                    "Stock reservation for {0} capped at {1} (requested {2}) on "
                    "Sales Order {3}. Over Reservation Allowance in Stock Settings is {4}%."
                ).format(
                    frappe.bold(item_code),
                    frappe.bold(reserve_qty),
                    frappe.bold(requested_qty),
                    frappe.bold(sales_order),
                    frappe.bold(over_pct),
                ),
                title=frappe._("Partial Reservation"),
                indicator="orange",
                alert=True,
            )

        # CREATE STOCK RESERVATION ENTRY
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

        # FWO books against the shared SO allowance (base + over-allowance).
        # Overflow past the line's ordered qty is tracked as tolerance usage
        # by get_remaining_tolerance_qty — same model as Stock Transfer.
        if frappe.db.has_column("Stock Reservation Entry", "custom_is_tolerance"):
            sre.custom_is_tolerance = 0

        sre.reserved_qty = reserve_qty
        sre.voucher_qty = flt(so_qty)
        sre.available_qty = actual_available_qty
        sre.available_qty_to_reserve = actual_available_qty

        # HANDLE BATCH NO
        if batch_no and has_batch_no and reserve_qty > 0:
            sre.has_batch_no = 1
            sre.has_serial_no = 0
            sre.reservation_based_on = "Serial and Batch"
            sre.use_serial_batch_fields = 1

            entry_length = flt(length) or flt(
                frappe.db.get_value("Batch", batch_no, "average_length") or 0
            )
            sre.append("sb_entries", {
                "batch_no": batch_no,
                "qty": reserve_qty,
                "warehouse": warehouse,
                "pieces": calc_proportional_pieces(reserve_qty, batch_no),
                "length": entry_length,
                "section_weight": frappe.db.get_value(
                    "Batch",
                    batch_no,
                    "section_weight"
                ) or 0,
            })

            # Prevent automatic batch reservation from replacing
            # the explicitly selected batch
            sre.auto_reserve_serial_and_batch = (
                lambda *args, **kwargs: None
            )

        else:
            sre.reservation_based_on = "Qty"

        sre.flags.ignore_permissions = True

        sre.insert()
        sre.submit()
        if sre:
            frappe.logger("madhav.reservation").info(
                f"Reserved {reserve_qty} of {item_code} in {warehouse} for SO {sales_order} (Batch: {batch_no}, source: FWO)"
            )

    def update_remarks_from_so(self):
        for row in self.pending_work_orders:
            if row.sales_order and row.work_order:
                soi = frappe.db.get_value("Work Order", row.work_order, "sales_order_item")
                frappe.db.set_value("Sales Order Item", soi, "remarks", row.remarks or "")

    def _validate_raw_material_batch_stock(self, rm_pool):
        from erpnext.stock.doctype.batch.batch import get_batch_qty

        precision = frappe.get_precision("Stock Entry Detail", "qty")

        required = flt(
            sum(flt(pwo.consumption or 0) for pwo in self.pending_work_orders), precision
        )
        if required <= 0:
            return

        demand = {}
        for rm in rm_pool:
            if required <= 0:
                break
            take = flt(min(required, flt(rm["original_qty"])), precision)
            required = flt(required - take, precision)
            if take <= 0 or not rm.get("batch_no"):
                continue
            key = (rm["item_code"], rm["warehouse"], rm["batch_no"])
            entry = demand.setdefault(key, {"qty": 0.0, "rows": []})
            entry["qty"] += take
            entry["rows"].append(rm["idx"])

        if not demand:
            return

        posting_datetime = f"{self.posting_date} {nowtime()}" if self.posting_date else None

        shortages = []
        for (item_code, warehouse, batch_no), entry in demand.items():
            available_then = flt(
                get_batch_qty(
                    batch_no=batch_no,
                    warehouse=warehouse,
                    item_code=item_code,
                    posting_datetime=posting_datetime,
                    ignore_reserved_stock=True,
                ),
                precision,
            )
            available_now = available_then
            if posting_datetime:
                available_now = flt(
                    get_batch_qty(
                        batch_no=batch_no,
                        warehouse=warehouse,
                        item_code=item_code,
                        ignore_reserved_stock=True,
                    ),
                    precision,
                )
            available = min(available_then, available_now)
            asked = flt(entry["qty"], precision)
            if asked - available > 1.0 / (10 ** precision):
                later = ""
                if available_now < available_then:
                    later = frappe._(
                        " Stock existed on {0} ({1}) but later entries have consumed it down to {2},"
                        " so a back-dated consumption would make those entries negative."
                        " Use a batch that still has stock, or move the Posting Date forward."
                    ).format(self.posting_date, available_then, available_now)

                shortages.append(
                    frappe._(
                        "Row #{0}: batch {1} has {2} of {3} in {4}{5}, cannot consume {6} (short by {7}).{8}"
                    ).format(
                        ", #".join(str(i) for i in sorted(entry["rows"])),
                        frappe.bold(batch_no),
                        available,
                        frappe.bold(item_code),
                        frappe.bold(warehouse),
                        frappe._(" as on {0}").format(self.posting_date)
                        if self.posting_date
                        else "",
                        asked,
                        flt(asked - available, precision),
                        later,
                    )
                )

        if shortages:
            self._collect_save_error(
                "<br>".join(shortages),
                title=frappe._("Insufficient Batch Stock"),
            )

        self._validate_raw_material_item_stock(demand, posting_datetime, precision)

    def _validate_raw_material_item_stock(self, demand, posting_datetime, precision):
        item_demand = {}
        for (item_code, warehouse, _batch_no), entry in demand.items():
            item_demand.setdefault((item_code, warehouse), 0.0)
            item_demand[(item_code, warehouse)] += entry["qty"]

        for (item_code, warehouse), asked in item_demand.items():
            asked = flt(asked, precision)
            available = flt(self._item_stock_at(item_code, warehouse, posting_datetime), precision)
            if asked - available <= 1.0 / (10 ** precision):
                continue

            negatives = self._negative_batches_at(item_code, warehouse, posting_datetime, precision)
            detail = ""
            if negatives:
                detail = frappe._(
                    "<br><br>Batch-wise stock is negative in this warehouse for: {0}."
                    "<br>Fix that first (Repost Item Valuation for this Item and Warehouse),"
                    " the Raw Materials rows themselves are within their batch stock."
                ).format(", ".join(f"{b} ({q})" for b, q in negatives))

            self._collect_save_error(
                frappe._(
                    "Item {0} has {1} in {2}{3}, but this Finish Work Order consumes {4} (short by {5}).{6}"
                ).format(
                    frappe.bold(item_code),
                    available,
                    frappe.bold(warehouse),
                    frappe._(" as on {0}").format(self.posting_date) if self.posting_date else "",
                    asked,
                    flt(asked - available, precision),
                    detail,
                ),
                title=frappe._("Insufficient Warehouse Stock"),
            )

    def _item_stock_at(self, item_code, warehouse, posting_datetime):
        conditions = "item_code = %(item_code)s and warehouse = %(warehouse)s and is_cancelled = 0"
        values = {"item_code": item_code, "warehouse": warehouse}
        if posting_datetime:
            conditions += " and posting_datetime <= %(posting_datetime)s"
            values["posting_datetime"] = posting_datetime

        return (
            frappe.db.sql(
                f"select sum(actual_qty) from `tabStock Ledger Entry` where {conditions}", values
            )[0][0]
            or 0
        )

    def _negative_batches_at(self, item_code, warehouse, posting_datetime, precision):
        conditions = "sle.item_code = %(item_code)s and sle.warehouse = %(warehouse)s and sle.is_cancelled = 0"
        values = {"item_code": item_code, "warehouse": warehouse}
        if posting_datetime:
            conditions += " and sle.posting_datetime <= %(posting_datetime)s"
            values["posting_datetime"] = posting_datetime

        rows = frappe.db.sql(
            f"""
            select batch_no, sum(qty) as qty from (
                select sbe.batch_no as batch_no,
                       sign(sle.actual_qty) * abs(sbe.qty) as qty
                from `tabStock Ledger Entry` sle
                join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
                where {conditions} and sle.serial_and_batch_bundle is not null
                union all
                select sle.batch_no as batch_no, sle.actual_qty as qty
                from `tabStock Ledger Entry` sle
                where {conditions} and sle.serial_and_batch_bundle is null
                      and sle.batch_no is not null
            ) as batch_moves
            group by batch_no
            having sum(qty) < 0
            order by sum(qty)
            """,
            values,
            as_dict=True,
        )
        return [(r.batch_no, flt(r.qty, precision)) for r in rows]

    def apply_quality_inspection_warehouses(self):
        """Persist the Quality Inspection warehouse on the first Save.

        The automatic switch runs only while the row is still on the fetched
        Finished Goods warehouse. A warehouse the user selected is left as it
        is. Make it Unplanned does not force Quality Inspection. A blank or
        other-company warehouse is not written; the draft still saves and
        Submit stops until the company warehouse is valid.

        MAD-254: a row of the extra-production customer's order (Manufacturing
        Settings > Extra Production Customer, Advance Madhav Stelco) has no QC
        and goes to For Mill (EXTRA) instead, while it is still on the
        warehouse the system chose (blank, Finished Goods or Quality Inspection).
        """
        qi_warehouse = None
        if self.company:
            qi_warehouse = frappe.db.get_value(
                "Company", self.company, "default_quality_inspection_warehouse"
            )
        qi_valid = bool(
            qi_warehouse
            and frappe.db.get_value("Warehouse", qi_warehouse, "company") == self.company
        )
        blocked = []
        extra_blocked = []

        from madhav.madhav.utils import extra_production
        from madhav.madhav.utils.qc_line import line_quality_required

        extra_customer = extra_production.extra_production_customer()
        extra_warehouse = None
        if extra_customer:
            extra_warehouse = extra_production.extra_production_warehouse(self.company)

        for row in self.pending_work_orders or []:
            # Always sync the row checkbox from the Sales Order line (team
            # feedback 7, Q5: QC is per line) so a cleared line cannot leave a
            # stale Quality Required flag forcing QI later.
            if row.sales_order and frappe.db.exists("Sales Order", row.sales_order):
                so_line = None
                if row.work_order:
                    so_line = frappe.db.get_value("Work Order", row.work_order, "sales_order_item")
                row.quality_required = line_quality_required(so_line, row.sales_order)
            else:
                row.quality_required = 0

            if not cint(row.make_it_unplanned) and extra_production.is_extra_production_order(
                row.sales_order, extra_customer or ""
            ):
                row.quality_required = 0
                if not extra_warehouse:
                    extra_blocked.append(row)
                    continue
                finished_goods = None
                if row.work_order and frappe.db.exists("Work Order", row.work_order):
                    finished_goods = frappe.db.get_value("Work Order", row.work_order, "fg_warehouse")
                if (not row.target_warehouse) or row.target_warehouse in (finished_goods, qi_warehouse):
                    row.target_warehouse = extra_warehouse
                continue

            if (
                cint(row.make_it_unplanned)
                or not row.sales_order
                or not cint(row.quality_required)
            ):
                continue

            finished_goods = None
            if row.work_order and frappe.db.exists("Work Order", row.work_order):
                finished_goods = frappe.db.get_value(
                    "Work Order", row.work_order, "fg_warehouse"
                )
            current = row.target_warehouse
            still_on_finished_goods = (not current) or (
                finished_goods and current == finished_goods
            )
            if not still_on_finished_goods:
                continue

            if not qi_valid:
                blocked.append(row)
                continue

            row.target_warehouse = qi_warehouse

        if extra_blocked and not self.flags.get("fwo_silent_autosave"):
            self._collect_save_error(
                extra_production.missing_warehouse_message(self.company),
                title=frappe._("For Mill (EXTRA) Warehouse"),
            )

        if not blocked:
            return

        if self.flags.get("fwo_silent_autosave"):
            # Fetch auto-save: keep FG warehouse on those rows, no popup.
            return

        message = frappe._(
            "Company {0} needs a Quality Inspection warehouse that belongs to {0}. "
            "Rows {1} stay on Finished Goods. Set the company QI warehouse, then Save again."
        ).format(
            frappe.bold(self.company),
            ", ".join(str(row.idx) for row in blocked),
        )
        self._collect_save_error(message, title=frappe._("Quality Inspection Warehouse"))

    def _build_rm_consume_pool(self):
        """Positive-qty Raw Material rows with a resolvable source warehouse."""
        rm_pool = []
        for rm in self.raw_materials:
            if not (rm.qty and flt(rm.qty) > 0):
                continue
            warehouse = rm.source_warehouse
            if not warehouse and rm.batch_no:
                warehouse = _warehouse_for_batch_stock(rm.item_code, rm.batch_no)
            if not warehouse:
                if rm.batch_no:
                    message = frappe._(
                        "Row #{0}: Source Warehouse is missing for raw material {1}. "
                        "Batch {2} has no live stock warehouse to auto-fill from — "
                        "set Source Warehouse on the Raw Materials row."
                    ).format(rm.idx, frappe.bold(rm.item_code), frappe.bold(rm.batch_no))
                else:
                    message = frappe._(
                        "Row #{0}: set the Source Warehouse for raw material {1}. "
                        "The batches are then filled on Save, oldest first."
                    ).format(rm.idx, frappe.bold(rm.item_code))
                self._collect_save_error(message, title=frappe._("Missing Source Warehouse"))
                continue
            rm_pool.append(
                {
                    "idx": rm.idx,
                    "item_code": rm.item_code,
                    "warehouse": warehouse,
                    "remaining_qty": flt(rm.qty),
                    "original_qty": flt(rm.qty),
                    "batch_no": rm.batch_no,
                    "pieces": flt(rm.pieces),
                    "length": rm.length,
                    "section_weight": rm.section_weight,
                    "cost_center": self.cost_center,
                    "branch": self.branch,
                }
            )
        return rm_pool

    def _build_scrap_pool(self):
        scrap_pool = []
        for sc in self.scrap_items:
            if sc.qty and flt(sc.qty) > 0:
                scrap_pool.append(
                    {
                        "item_code": sc.item,
                        "remaining_qty": flt(sc.qty),
                        "warehouse": sc.warehouse,
                    }
                )
        return scrap_pool

    def validate_rm_yield(self, precision=None):
        """Block Save/Submit when entered RM is below (WO Qty + Scrap) / 0.975."""
        precision = precision or frappe.get_precision("Stock Entry Detail", "qty") or 3
        required = required_rm_from_wo_and_scrap(
            self.total_work_order_qty, self.scrap_qty, precision
        )
        entered = flt(self.total_raw_material_qty, precision)
        if _is_qty_rounding_dust(required - entered, precision):
            return
        if entered >= required:
            return
        when = (
            frappe._("Save")
            if self.flags.get("fwo_collect_errors")
            else frappe._("submit")
        )
        self._collect_save_error(
            frappe._(
                "Raw Material qty {0} is less than required {1}. "
                "Required RM = (Total Work Order Qty {2} + Scrap Qty {3}) / 0.975. "
                "Increase Raw Materials to at least {1} before {4}."
            ).format(
                entered,
                required,
                flt(self.total_work_order_qty, precision),
                flt(self.scrap_qty, precision),
                when,
            ),
            title=frappe._("Insufficient Raw Material"),
        )

    def _row_is_sales_order_item(self, pwo, so_item):
        """Only the ordered item itself is held to the SO length.

        Sub-assembly Work Orders also carry the Sales Order line (ERPNext
        copies it from the Production Plan), but make a different item.
        """
        if frappe.db.get_value("Work Order", pwo.work_order, "production_plan_sub_assembly_item"):
            return False
        line_item = frappe.db.get_value("Sales Order Item", so_item, "item_code")
        return not line_item or line_item == pwo.item

    def _validate_row_length_against_so(self, pwo, so_item):
        from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
            get_auto_reserve_length_window,
        )

        if row_takes_any_length(pwo, so_item):
            # Team feedback 12, MAD-197: Variation takes any length.
            return

        message = so_length_error_for_row(
            pwo.idx, pwo.item, pwo.sales_order, pwo.length_size,
            get_auto_reserve_length_window(so_item),
        )
        if message:
            self._collect_save_error(
                message, title=frappe._("Length outside Sales Order range")
            )

    def validate_stock_readiness(self):
        """Stock-readiness checks for Save and Submit.

        Manual Save collects every error and shows them together.
        Submit throws on the first error (original Approve behaviour).
        Fetch auto-save never reaches this method.
        """
        precision = frappe.get_precision("Stock Entry Detail", "qty") or 3
        rm_pool = self._build_rm_consume_pool()

        if self.raw_materials and not rm_pool:
            self._collect_save_error(
                frappe._(
                    "Raw Materials rows exist but all have qty 0. "
                    "Enter a positive qty for each raw material, then Save."
                ),
                title=frappe._("Invalid Raw Material Qty"),
            )

        # Use ready/basis qty (not consumption). Consumption is derived from
        # entered RM, so empty RM always made consumption 0 and this guard
        # never fired — Save looked fine until Approve skipped every SE.
        has_wo_to_finish = any(
            flt(_pwo_basis_qty(p)) > 0
            and (p.work_order or cint(p.make_it_unplanned))
            for p in self.pending_work_orders
        )
        skip_consume = not rm_pool
        if has_wo_to_finish and skip_consume:
            self._collect_save_error(
                frappe._(
                    "No Raw Materials to consume. Add rows on the Raw Materials "
                    "table (Item, Qty, Batch, Source Warehouse), then Save — "
                    "Finish Work Order creates the Manufacture Stock Entry from "
                    "this table, it does not pull RM from the Work Order BOM."
                ),
                title=frappe._("Raw Materials Required"),
            )

        # Yield / pool dry-run need a real RM pool. Empty RM would only add
        # contradictory "insufficient / exhausted" on top of "add RM".
        if has_wo_to_finish and not skip_consume:
            self.validate_rm_yield(precision)

        scrap_pool = self._build_scrap_pool()
        # Deep copy remaining qtys so this dry-run does not mutate submit pools.
        rm_sim = [
            {
                "item_code": r["item_code"],
                "remaining_qty": flt(r["remaining_qty"]),
            }
            for r in rm_pool
        ]
        scrap_sim = [
            {
                "item_code": s["item_code"],
                "remaining_qty": flt(s["remaining_qty"]),
            }
            for s in scrap_pool
        ]
        rm_index = 0
        scrap_index = 0

        for pwo in self.pending_work_orders:
            fg_qty = flt(pwo.consumption or 0, precision)
            scrap_required = flt(pwo.scrap_qty or 0, precision)

            # A row being finished must not point at a Closed / Stopped Work
            # Order. Closing gave the unmade quantity back to planning; it is
            # made on a new Production Plan's Work Order instead.
            if pwo.work_order and (fg_qty > 0 or flt(pwo.ready_qty) > 0):
                wo_status = frappe.db.get_value("Work Order", pwo.work_order, "status")
                if wo_status == "Closed":
                    self._collect_save_error(
                        frappe._(
                            "Row {0}: Work Order {1} is Closed. Remove this row; its remaining "
                            "quantity is made on a new Production Plan's Work Order."
                        ).format(pwo.idx, frappe.bold(pwo.work_order)),
                        title=frappe._("Closed Work Order"),
                    )
                    continue
                if wo_status == "Stopped":
                    self._collect_save_error(
                        frappe._(
                            "Row {0}: Work Order {1} is Stopped. Re-open it, or remove this row."
                        ).format(pwo.idx, frappe.bold(pwo.work_order)),
                        title=frappe._("Stopped Work Order"),
                    )
                    continue
                # Nor at a finished order (team, Observation 7): its Work
                # Orders are not production any more.
                order = pwo.sales_order or frappe.db.get_value("Work Order", pwo.work_order, "sales_order")
                order_status = frappe.db.get_value("Sales Order", order, "status") if order else None
                if not cint(pwo.make_it_unplanned) and order_status in FINISHED_ORDER_STATUSES:
                    self._collect_save_error(
                        frappe._(
                            "Row {0}: Sales Order {1} of Work Order {2} is {3}. Remove this row, "
                            "or re-open the order first."
                        ).format(pwo.idx, frappe.bold(order), frappe.bold(pwo.work_order), order_status),
                        title=frappe._("Finished Sales Order"),
                    )
                    continue

            if (
                pwo.sales_order
                and not cint(pwo.make_it_unplanned)
                and not cint(pwo.deliver_as_qty)
                and flt(pwo.ready_qty) > 0
                and flt(pwo.calculated_qty) <= 0
            ):
                self._collect_save_error(
                    frappe._(
                        "Row {0}: Calculated Qty is zero for item {1}. "
                        "Enter pieces, length, and section weight, then Save."
                    ).format(pwo.idx, frappe.bold(pwo.item)),
                    title=frappe._("Missing Dimensions"),
                )

            if fg_qty <= 0:
                continue

            if not pwo.work_order:
                if cint(pwo.make_it_unplanned):
                    # WO is created in on_update after this Save. Defer the
                    # consume dry-run for this row until the next Save.
                    fg_final_qty = flt(_pwo_basis_qty(pwo), 3)
                    if fg_final_qty <= 0:
                        self._collect_save_error(
                            frappe._(
                                "Row {0}: Finished qty is zero for item {1}. "
                                "Set Actual Ready Qty / Ready Pieces, then Save."
                            ).format(pwo.idx, frappe.bold(pwo.item))
                        )
                    continue
                self._collect_save_error(
                    f"Row {pwo.idx}: Work Order is not set for item <b>{pwo.item}</b>."
                )
                continue

            so_item = frappe.db.get_value(
                "Work Order", pwo.work_order, "sales_order_item"
            )
            # Every row tied to a Sales Order line must have the line's length
            # (exact since Q9-1b; any length on F/L / T/L and with Variation,
            # team feedback 12), whether it goes to Quality Inspection or
            # straight to the Sales Order warehouse (team, 14 Nov 2026).
            if pwo.sales_order and so_item and self._row_is_sales_order_item(pwo, so_item):
                self._validate_row_length_against_so(pwo, so_item)

            if skip_consume:
                fg_final_qty = flt(_pwo_basis_qty(pwo), 3)
                if fg_final_qty <= 0:
                    self._collect_save_error(
                        frappe._(
                            "Row {0}: Finished qty is zero for item {1}. "
                            "Set Actual Ready Qty / Ready Pieces, then Save."
                        ).format(pwo.idx, frappe.bold(pwo.item))
                    )
                continue

            remaining_fg_qty = fg_qty
            while remaining_fg_qty > 0.0001 and rm_index < len(rm_sim):
                rm_row = rm_sim[rm_index]
                if rm_row["remaining_qty"] <= 0:
                    rm_index += 1
                    continue
                consume = flt(min(remaining_fg_qty, rm_row["remaining_qty"]), precision)
                if consume <= 0:
                    if rm_row["remaining_qty"] <= 0.0001:
                        rm_row["remaining_qty"] = 0
                        rm_index += 1
                        continue
                    self._collect_save_error(
                        frappe._(
                            "Row {0}: Cannot consume Raw Material {1} — "
                            "computed qty rounds to zero. Check Raw Material qty "
                            "and Work Order ready qty."
                        ).format(pwo.idx, frappe.bold(rm_row["item_code"]))
                    )
                    break
                rm_row["remaining_qty"] -= consume
                remaining_fg_qty -= consume
                if rm_row["remaining_qty"] <= 0.0001:
                    rm_row["remaining_qty"] = 0
                    rm_index += 1

            if _is_qty_rounding_dust(remaining_fg_qty, precision):
                remaining_fg_qty = 0
            else:
                self._collect_save_error(
                    frappe._(
                        "Row {0}: Raw material pool exhausted for Work Order {1}. "
                        "Still need {2}. Increase Raw Materials qty or reduce ready qty."
                    ).format(
                        pwo.idx,
                        frappe.bold(pwo.work_order),
                        flt(remaining_fg_qty, precision),
                    )
                )

            remaining_scrap = scrap_required
            while remaining_scrap > 0.0001 and scrap_index < len(scrap_sim):
                sc_row = scrap_sim[scrap_index]
                if sc_row["remaining_qty"] <= 0:
                    scrap_index += 1
                    continue
                consume_scrap = flt(
                    min(remaining_scrap, sc_row["remaining_qty"]), precision
                )
                if consume_scrap <= 0:
                    if sc_row["remaining_qty"] <= 0.0001:
                        sc_row["remaining_qty"] = 0
                        scrap_index += 1
                        continue
                    break
                sc_row["remaining_qty"] -= consume_scrap
                remaining_scrap -= consume_scrap
                if sc_row["remaining_qty"] <= 0.0001:
                    sc_row["remaining_qty"] = 0
                    scrap_index += 1

            if _is_qty_rounding_dust(remaining_scrap, precision):
                remaining_scrap = 0
            elif flt(remaining_scrap, precision) > 0:
                self._collect_save_error(
                    frappe._(
                        "Row {0}: Scrap is still short by {1}. "
                        "The scrap lines have to add up to the scrap entered."
                    ).format(pwo.idx, flt(remaining_scrap, precision)),
                    title=frappe._("Scrap Quantity"),
                )

            fg_final_qty = flt(_pwo_basis_qty(pwo), 3)
            if fg_final_qty <= 0:
                self._collect_save_error(
                    frappe._(
                        "Row {0}: Finished qty is zero for item {1}. "
                        "Set Actual Ready Qty / Ready Pieces, then Save."
                    ).format(pwo.idx, frappe.bold(pwo.item))
                )

        # Live batch / warehouse stock (from main) — same timing as pool dry-run.
        if not skip_consume:
            self._validate_raw_material_batch_stock(rm_pool)

        self._raise_collected_save_errors()

    def before_submit(self):
        # Original submit validations: throw on the first error.
        # Save already collected the same checks; this is the Approve backstop.
        # Stock Entry / reservation failures still throw from the posting loop.
        self._set_validation_mode(collect=False)
        self.apply_quality_inspection_warehouses()
        self.set_default_cost_center()
        if not self.cost_center:
            frappe.throw(
                _("Please set the Cost Center before submitting. The stock entries for the raw materials and the finished goods need it."),
                title=_("Cost Center missing"),
            )
        self.update_remarks_from_so()
        # Refresh consumption / scrap shares before building the SE pool.
        self.update_totals()
        self.validate_stock_readiness()

        # Holds data collected while creating Stock Entries so on_submit
        # can create the Stock Reservation Entries afterwards.
        self._fg_reservation_data = []

        # ==============================
        # BUILD FIFO RAW MATERIAL POOL
        # ==============================
        rm_pool = self._build_rm_consume_pool()
        rm_index = 0

        # ==============================
        # BUILD FIFO SCRAP POOL
        # ==============================
        scrap_pool = self._build_scrap_pool()
        scrap_index = 0

        precision = frappe.get_precision("Stock Entry Detail", "qty") or 3

        # ==============================
        # ITERATE PENDING WORK ORDERS
        # ==============================
        for pwo in self.pending_work_orders:

            fg_qty = flt(pwo.consumption or 0, precision)
            scrap_required = flt(pwo.scrap_qty or 0, precision)

            if fg_qty <= 0:
                continue

            if not pwo.work_order:
                frappe.throw(
                    f"Row {pwo.idx}: Work Order is not set for item <b>{pwo.item}</b>."
                )

            try:
                # ==============================
                # CREATE STOCK ENTRY
                # ==============================
                # Keep from_bom=1 — this is the path that was stable on demo
                # (client: working ~2 days ago). FWO still builds RM+FG rows
                # itself; get_items() is never called. from_bom=0 + zero-row
                # stripping recently caused "raw material missing" regressions.
                se = frappe.new_doc("Stock Entry")
                se.stock_entry_type = "Manufacture"
                se.purpose = "Manufacture"
                se.company = self.company
                se.work_order = pwo.work_order
                se.from_bom = 1
                # Match Work Order BOM for from_bom=1 (display / costing only —
                # rows still come from FWO Raw Materials FIFO below, not get_items).
                se.bom_no = frappe.db.get_value("Work Order", pwo.work_order, "bom_no")
                se.finished_good = pwo.item
                se.fg_completed_qty = _pwo_basis_qty(pwo)
                se.finished_good_quantity = _pwo_basis_qty(pwo)

                # ✅ FIXED: Set BOTH posting_date AND posting_time
                se.set_posting_time = 1
                se.posting_date = self.posting_date or nowdate()
                # se.posting_time = self.posting_time or nowtime()  # ✅ UNCOMMENTED

                se.flags.ignore_permissions = True
                se.flags.ignore_mandatory = True
                se.flags.ignore_bom_validation = True
                se.flags.ignore_work_order_validation = True
                se.flags.madhav_fwo_manufacture = True

                remaining_fg_qty = fg_qty

                # ==============================
                # FIFO RAW MATERIAL CONSUMPTION
                # ==============================
                while remaining_fg_qty > 0.0001 and rm_index < len(rm_pool):
                    rm_row = rm_pool[rm_index]

                    if rm_row["remaining_qty"] <= 0:
                        rm_index += 1
                        continue

                    consume = flt(min(remaining_fg_qty, rm_row["remaining_qty"]), precision)

                    # Precision can round a dust remainder to 0; never post a
                    # zero-qty Stock Entry row (ERPNext Invalid Quantity).
                    if consume <= 0:
                        if rm_row["remaining_qty"] <= 0.0001:
                            rm_row["remaining_qty"] = 0
                            rm_index += 1
                            continue
                        frappe.throw(
                            frappe._(
                                "Row {0}: Cannot consume Raw Material {1} — "
                                "computed qty rounds to zero. Check Raw Material qty "
                                "and Work Order ready qty."
                            ).format(pwo.idx, frappe.bold(rm_row["item_code"]))
                        )

                    is_last = consume >= rm_row["remaining_qty"] - 0.0001
                    original_qty = flt(rm_row.get("original_qty") or 0)
                    if is_last:
                        piece_qty = flt(rm_row.get("pieces") or 0)
                        avg_len = flt(rm_row.get("length") or 0)
                    elif original_qty > 0 and flt(rm_row.get("pieces") or 0) > 0:
                        piece_qty = max(
                            0,
                            int(round(flt(rm_row["pieces"]) * (consume / original_qty))),
                        )
                        avg_len = flt(rm_row.get("length") or 0)
                    else:
                        piece_qty = 0
                        avg_len = flt(rm_row.get("length") or 0)

                    se.append("items", {
                        "item_code": rm_row["item_code"],
                        "s_warehouse": rm_row["warehouse"],
                        "qty": consume,
                        "pieces": piece_qty,
                        "average_length": avg_len,
                        "section_weight": rm_row["section_weight"],
                        "batch_no": rm_row["batch_no"],
                        "required_stock_in_pieces": 0,
                        "use_serial_batch_fields": 1,
                        "cost_center": rm_row["cost_center"],
                        "branch": rm_row["branch"]
                    })

                    rm_row["remaining_qty"] -= consume
                    if piece_qty and flt(rm_row.get("pieces") or 0) > 0:
                        rm_row["pieces"] = max(0, flt(rm_row["pieces"]) - piece_qty)
                    remaining_fg_qty -= consume

                    if rm_row["remaining_qty"] <= 0.0001:
                        rm_row["remaining_qty"] = 0
                        rm_index += 1

                # One precision unit is share/FIFO round-off (e.g. Still need
                # 0.001) — not a real RM shortage. Clear it and continue.
                if _is_qty_rounding_dust(remaining_fg_qty, precision):
                    remaining_fg_qty = 0
                else:
                    frappe.throw(
                        frappe._(
                            "Row {0}: Raw material pool exhausted for Work Order {1}. "
                            "Still need {2}. Increase Raw Materials qty or reduce ready qty."
                        ).format(
                            pwo.idx,
                            frappe.bold(pwo.work_order),
                            flt(remaining_fg_qty, precision),
                        )
                    )

                # ==============================
                # FIFO SCRAP
                # ==============================
                remaining_scrap = scrap_required

                while remaining_scrap > 0.0001 and scrap_index < len(scrap_pool):
                    sc_row = scrap_pool[scrap_index]

                    if sc_row["remaining_qty"] <= 0:
                        scrap_index += 1
                        continue

                    consume_scrap = flt(min(remaining_scrap, sc_row["remaining_qty"]), precision)
                    if consume_scrap <= 0:
                        if sc_row["remaining_qty"] <= 0.0001:
                            sc_row["remaining_qty"] = 0
                            scrap_index += 1
                            continue
                        break

                    se.append("items", {
                        "item_code": sc_row["item_code"],
                        "t_warehouse": sc_row["warehouse"],
                        "qty": consume_scrap,
                        "is_scrap_item": 1,
                        "required_stock_in_pieces": 1,
                        "use_serial_batch_fields": 1,
                        "cost_center": self.cost_center,
                        "branch": self.branch
                    })

                    sc_row["remaining_qty"] -= consume_scrap
                    remaining_scrap -= consume_scrap

                    if sc_row["remaining_qty"] <= 0.0001:
                        sc_row["remaining_qty"] = 0
                        scrap_index += 1

                if _is_qty_rounding_dust(remaining_scrap, precision):
                    remaining_scrap = 0
                elif flt(remaining_scrap, precision) > 0:
                    frappe.throw(
                        frappe._(
                            "Row {0}: Scrap is still short by {1}. "
                            "The scrap lines have to add up to the scrap entered."
                        ).format(pwo.idx, flt(remaining_scrap, precision)),
                        title=frappe._("Scrap Quantity"),
                    )

                # ==============================
                # FINISHED GOOD
                # ==============================
                fg_final_qty = flt(_pwo_basis_qty(pwo), 3)
                if fg_final_qty <= 0:
                    frappe.throw(
                        frappe._(
                            "Row {0}: Finished qty is zero for item {1}. "
                            "Set Actual Ready Qty / Ready Pieces before submit."
                        ).format(pwo.idx, frappe.bold(pwo.item))
                    )

                se.append("items", {
                    "item_code": pwo.item,
                    "t_warehouse": pwo.target_warehouse,
                    "qty": fg_final_qty,
                    "pieces": pwo.ready_pieces,
                    "average_length": pwo.length_size,
                    "section_weight": pwo.standard_weight,
                    "assorted_length": pwo.assorted_length,
                    "is_finished_item": 1,
                    "required_stock_in_pieces": 1,
                    "cost_center": self.cost_center,
                    "branch": self.branch
                })

                se.fg_completed_qty = fg_final_qty

                # Mill output above the planned WO qty stays inside ERPNext's
                # over-production allowance as a rule; WO.qty is raised only
                # when this entry would pass it (team answer 2.3).
                ensure_work_order_covers_fg(pwo.work_order, fg_final_qty)

                # P4: single clear point before ERPNext Stock Entry validation.
                # Zero-qty RM (stale FWO row / batch-qty overwrite / dust
                # remainder) must never reach validate_qty_is_not_zero.
                # Positive RM + FG rows are left untouched.
                se.flags.madhav_fwo_manufacture = True
                _sanitize_fwo_manufacture_stock_entry(se, pwo.work_order)
                # Quantities FWO computed for each row (FIFO consume, scrap, FG).
                # CustomStockEntry re-applies them through ERPNext validate so a
                # core recalculation cannot zero a real consume row between
                # insert and submit (seen on site: RM positive when built, 0 by
                # submit -> "Quantity for Item RMxxxx cannot be zero").
                se.flags.madhav_fwo_row_qty = [
                    (row.item_code, flt(row.qty)) for row in se.get("items")
                ]

                se.insert()
                # Flag is not persisted on the doc; re-set before submit validate.
                se.flags.madhav_fwo_manufacture = True
                se.submit()
                pwo.db_set("stock_entry_reference", se.name)
                
                # ==============================
                # GET FG BATCH FROM STOCK ENTRY
                # ==============================
                fg_batch_no = None
                fg_bundle_name = None
                
                # Reload the submitted Stock Entry to get all details
                submitted_se = frappe.get_doc("Stock Entry", se.name)
                
                for item in submitted_se.items:
                    if item.is_finished_item:
                        # Check if serial_and_batch_bundle exists
                        if item.serial_and_batch_bundle:
                            fg_bundle_name = item.serial_and_batch_bundle
                            
                            try:
                                # Get the bundle document
                                bundle = frappe.get_doc("Serial and Batch Bundle", fg_bundle_name)
                                
                                # Extract batch from bundle entries
                                if bundle.entries and len(bundle.entries) > 0:
                                    for entry in bundle.entries:
                                        if entry.batch_no:
                                            fg_batch_no = entry.batch_no
                                            break
                                    
                            except Exception as bundle_error:
                                frappe.log_error(
                                    title=f"Error getting batch from bundle {fg_bundle_name}",
                                    message=str(bundle_error)
                                )
                        
                        break  # Stop after finding the finished item

                # Stamp Length / Section Weight / Assorted Length (T/L, F/L) onto
                # the Batch — auto-created batches otherwise stay blank and Stock
                # Transfer Fetch Details shows blank Length / Section Weight.
                if fg_batch_no:
                    stamp_fg_batch(fg_batch_no, pwo)

                # ==============================
                # QUEUE STOCK RESERVATION DATA
                # ==============================
                self._fg_reservation_data.append({
                    "item_code": pwo.item,
                    "warehouse": pwo.target_warehouse,
                    "qty": fg_final_qty,
                    "so_qty": pwo.sales_order_qty,
                    "name": pwo.name,
                    "stock_uom": pwo.stock_uom,
                    "work_order": pwo.work_order,
                    "sales_order": pwo.sales_order,
                    "sales_order_item": frappe.db.get_value("Work Order", pwo.work_order, "sales_order_item"),
                    "batch_no": fg_batch_no,
                    "quality_required": pwo.quality_required,
                    "from_voucher_type": self.doctype,
                    "from_voucher_no": self.name,
                    "from_voucher_detail_no": pwo.name,
                    "length": flt(pwo.length_size),
                    "any_length": row_takes_any_length(
                        pwo, frappe.db.get_value("Work Order", pwo.work_order, "sales_order_item")
                    ),
                })

            except Exception as e:
                frappe.log_error(
                    title=f"Stock Entry Failed for WO {pwo.work_order}",
                    message=frappe.get_traceback()
                )
                # A submitted FWO without its corresponding manufacture
                # stock/SRE leaves the SO reservation state unknowable.
                # Do not log and continue with a partially completed FWO.
                frappe.throw(
                    frappe._("Could not create finished stock for Work Order {0}: {1}").format(
                        pwo.work_order, str(e)
                    )
                )

            # ==============================
            # UPDATE WORK ORDER PCS
            # ==============================
            doc = frappe.get_doc("Work Order", pwo.work_order)
            completed = flt(doc.completed_pcs or 0)
            total = flt(doc.pieces or 0)
            pcs = flt(pwo.ready_pieces or 0)
            doc.db_set("completed_pcs", completed + pcs)
            doc.db_set("pending_pcs", total - (completed + pcs))
            # The Manufacture Stock Entry is submitted above, so produced_qty
            # already includes this row (and earlier rows for the same WO).
            doc.db_set("pending_qty", work_order_pending_qty(doc.qty, doc.produced_qty))
        # ==============================
        # EXCESS RM
        # ==============================
        excess = sum([rm["remaining_qty"] for rm in rm_pool if rm["remaining_qty"] > 0])
        self.db_set("excess_rm_qty", flt(excess, precision))

    def on_submit(self):
        # By this point every Stock Entry (Manufacture) has already been
        # created and submitted in before_submit. Now that this document
        # itself is submitted, create the Stock Reservation Entries.
        for data in getattr(self, "_fg_reservation_data", []):
            self.create_fg_stock_reservation(
                item_code=data["item_code"],
                warehouse=data["warehouse"],
                qty=data["qty"],
                so_qty=data["so_qty"],
                name=data["name"],
                stock_uom=data["stock_uom"],
                work_order=data["work_order"],
                sales_order=data["sales_order"],
                sales_order_item=data["sales_order_item"],
                batch_no=data["batch_no"],
                quality_required=data["quality_required"],
                from_voucher_type=data["from_voucher_type"],
                from_voucher_no=data["from_voucher_no"],
                from_voucher_detail_no=data["from_voucher_detail_no"],
                length=data.get("length"),
                any_length=data.get("any_length"),
            )


@frappe.whitelist()
def work_order_party(work_order):
    """Customer, PO and order of a Work Order, for a row moved out of For Mill
    (EXTRA) again (MAD-253); as Fetch fills them."""
    frappe.has_permission("Work Order", "read", work_order, throw=True)
    wo = frappe.db.get_value("Work Order", work_order, ["sales_order", "customer", "po_no"], as_dict=True)
    if not wo or not wo.sales_order:
        return {}
    return {
        "sales_order": wo.sales_order,
        "party": wo.customer,
        "party_name": frappe.db.get_value("Sales Order", wo.sales_order, "customer_name"),
        "po_no": wo.po_no,
    }


def stamp_fg_batch(batch_no, pwo):
    """Fill the finished batch's Length Size, Section Weight and Assorted Length (T/L, F/L)
    from the Finish Work Order row. Only blanks are filled: a value already on the batch is
    never wiped. Returns the values written.

    Team item 12 (16 Dec 2026): F/L was never copied, so a batch made by an F/L row showed
    no Assorted Length."""
    wanted = {}
    if flt(pwo.get("length_size")):
        wanted["average_length"] = flt(pwo.get("length_size"))
    sw = flt(pwo.get("calculated_section_weight")) or flt(pwo.get("standard_weight"))
    if sw:
        wanted["section_weight"] = sw
    assorted = (pwo.get("assorted_length") or "").strip()
    if assorted and frappe.db.has_column("Batch", "assorted_length"):
        wanted["assorted_length"] = assorted
    if not wanted:
        return {}

    cur = frappe.db.get_value("Batch", batch_no, list(wanted), as_dict=True) or {}
    final = {}
    for field, value in wanted.items():
        if field == "assorted_length":
            if not (cur.get(field) or "").strip():
                final[field] = value
        elif not flt(cur.get(field)):
            final[field] = value
    if final:
        frappe.db.set_value("Batch", batch_no, final, update_modified=False)
    return final


def _sanitize_fwo_manufacture_stock_entry(se, work_order):
    """Drop zero-qty rows on an FWO-built Manufacture SE before ERPNext validate.

    Diagnosis (P4 FWO Submission Issue): error
      "Row #1: Quantity for Item RMxxxx cannot be zero"
    happens when a zero-qty raw-material row reaches Stock Entry validation.
    FWO does not intentionally post that row — sources include leftover FWO
    Raw Material lines, precision dust, or batch-qty UI overwrite.

    Rules (must not break normal FWO / other SE flows):
      - Remove only rows with qty <= 0
      - Keep every positive-qty RM / scrap / FG row
      - After cleanup, require at least one consume row (s_warehouse + qty > 0)
        and one finished row — else raise a clear FWO message instead of the
        generic ERPNext Invalid Quantity / Raw Materials Missing errors
    """
    removed = []
    for row in list(se.get("items") or []):
        if flt(row.qty) <= 0:
            removed.append(row.item_code or "?")
            frappe.log_error(
                title="FWO zero-qty row removed",
                message=frappe.as_json({
                    "work_order": work_order,
                    "removed_row": {
                        "item_code": row.item_code, "qty": flt(row.qty),
                        "s_warehouse": row.s_warehouse, "t_warehouse": row.t_warehouse,
                        "batch_no": row.get("batch_no"),
                        "is_finished_item": row.get("is_finished_item"),
                        "is_scrap_item": row.get("is_scrap_item"),
                    },
                    "all_se_items_before_removal": [
                        {"item_code": r.item_code, "qty": flt(r.qty),
                         "s_warehouse": r.s_warehouse, "t_warehouse": r.t_warehouse}
                        for r in (se.get("items") or [])
                    ],
                }, indent=2),
            )
            se.remove(row)

    if not any(cint(row.is_finished_item) for row in (se.get("items") or [])):
        frappe.throw(
            frappe._(
                "Work Order {0}: Finished qty is missing on Stock Entry."
            ).format(frappe.bold(work_order)),
            title=frappe._("Missing Finished Good"),
        )

    has_rm = any(
        row.s_warehouse and flt(row.qty) > 0 for row in (se.get("items") or [])
    )
    if not has_rm:
        extra = ""
        if removed:
            extra = " " + frappe._(
                "Removed zero-qty row(s) for: {0}."
            ).format(", ".join(frappe.bold(i) for i in removed))
        frappe.throw(
            frappe._(
                "Work Order {0}: No raw material qty to consume on the Manufacture "
                "Stock Entry.{1} Check Finish Work Order → Raw Materials — each "
                "consume row needs qty > 0, Batch (if batch-tracked), and Source Warehouse."
            ).format(frappe.bold(work_order), extra),
            title=frappe._("Raw Materials Required"),
        )


def oldest_free_batches(item_code, warehouse, supplier=None):
    """Batches of the item with stock in the warehouse, oldest first.

    Oldest: Batch production date, then creation (Madhav's FIFO everywhere).
    Free: ledger stock less open reservations. ``supplier`` keeps only
    batches received on that supplier's Purchase Receipts. Disabled batches
    and batches with no ledger stock (the 70 imported ones) never appear."""
    from madhav.madhav.utils.reserved_length_groups import fifo_sort_key

    if not item_code or not warehouse:
        return []
    rows = frappe.db.sql(
        """
        select moves.batch_no, sum(moves.qty) as qty
        from (
            select sbe.batch_no, sign(sle.actual_qty) * abs(sbe.qty) as qty
            from `tabStock Ledger Entry` sle
            join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
            where sle.item_code = %(item)s and sle.warehouse = %(wh)s and sle.is_cancelled = 0
            union all
            select sle.batch_no, sle.actual_qty as qty
            from `tabStock Ledger Entry` sle
            where sle.item_code = %(item)s and sle.warehouse = %(wh)s and sle.is_cancelled = 0
                and ifnull(sle.serial_and_batch_bundle, '') = '' and ifnull(sle.batch_no, '') != ''
        ) moves
        group by moves.batch_no
        having sum(moves.qty) > 0.0005
        """,
        {"item": item_code, "wh": warehouse},
        as_dict=True,
    )
    if not rows:
        return []
    stock = {r.batch_no: flt(r.qty) for r in rows}
    reserved = dict(
        frappe.db.sql(
            """
            select sbe.batch_no, sum(sbe.qty - ifnull(sbe.delivered_qty, 0))
            from `tabStock Reservation Entry` sre
            join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
            where sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')
                and sre.warehouse = %(wh)s and sbe.batch_no in %(b)s
            group by sbe.batch_no
            """,
            {"wh": warehouse, "b": tuple(stock)},
        )
    )
    batches = frappe.db.sql(
        """
        select b.name as batch_no, b.manufacturing_date as batch_date, b.creation,
            b.average_length, b.section_weight, pr.supplier, pr.supplier_name
        from `tabBatch` b
        left join `tabPurchase Receipt` pr
            on pr.name = b.reference_name and b.reference_doctype = 'Purchase Receipt'
        where b.name in %(b)s and ifnull(b.disabled, 0) = 0 and b.item = %(item)s
        """,
        {"b": tuple(stock), "item": item_code},
        as_dict=True,
    )
    out = []
    for b in batches:
        if supplier and b.supplier != supplier:
            continue
        b.qty = flt(stock.get(b.batch_no)) - flt(reserved.get(b.batch_no))
        if b.qty > 0.0005:
            out.append(b)
    out.sort(key=fifo_sort_key)
    return out


@frappe.whitelist()
def rm_available_qty(item_code, warehouse, supplier=None):
    """Browser call for the Raw Materials row (item, warehouse or supplier changed)."""
    frappe.has_permission("Finish Work Order", "read", throw=True)
    return get_rm_available_qty(item_code, warehouse, supplier)


def get_rm_available_qty(item_code, warehouse, supplier=None):
    """MAD-235 (team 17 Dec): the raw material's available qty in the Source Warehouse, shown as
    soon as the item is picked, before a batch.

    Free stock, the same figure Save's batch fill can take: for a batch item, the ledger stock of
    its enabled batches less open Stock Reservations (``oldest_free_batches``; with a Supplier on
    the row, that supplier's batches only); otherwise the Bin's actual qty less reserved stock.
    Production cannot consume stock reserved for an order, so reserved stock is left out.
    """
    if not item_code or not warehouse:
        return 0.0
    precision = frappe.get_precision("Stock Entry Detail", "qty") or 3
    if frappe.get_cached_value("Item", item_code, "has_batch_no"):
        free = sum(flt(b.qty) for b in oldest_free_batches(item_code, warehouse, supplier or None))
    else:
        b = frappe.db.get_value(
            "Bin", {"item_code": item_code, "warehouse": warehouse}, ["actual_qty", "reserved_stock"], as_dict=True
        ) or {}
        free = flt(b.get("actual_qty")) - flt(b.get("reserved_stock"))
    return max(flt(free, precision), 0.0)


def _warehouse_for_batch_stock(item_code, batch_no):
    """Warehouse that currently holds live qty for this batch (highest first).

    Used when Finish Work Order Raw Materials has Batch + Qty but Source
    Warehouse was left blank (common after BOM auto-fetch). Does not invent
    stock — only returns a warehouse that already has positive batch qty.
    """
    if not item_code or not batch_no:
        return None

    rows = frappe.db.sql(
        """
        SELECT sle.warehouse,
               SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)) AS bal
        FROM `tabStock Ledger Entry` sle
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sle.serial_and_batch_bundle
        WHERE sle.is_cancelled = 0
          AND sle.item_code = %s
          AND sbe.batch_no = %s
          AND IFNULL(sle.serial_and_batch_bundle, '') != ''
        GROUP BY sle.warehouse
        HAVING bal > 0.0001
        ORDER BY bal DESC
        LIMIT 1
        """,
        (item_code, batch_no),
    )
    if rows:
        return rows[0][0]

    # Legacy / non-bundle batch balance
    rows = frappe.db.sql(
        """
        SELECT warehouse, SUM(actual_qty) AS bal
        FROM `tabStock Ledger Entry`
        WHERE is_cancelled = 0
          AND item_code = %s
          AND batch_no = %s
        GROUP BY warehouse
        HAVING bal > 0.0001
        ORDER BY bal DESC
        LIMIT 1
        """,
        (item_code, batch_no),
    )
    return rows[0][0] if rows else None


@frappe.whitelist()
def silent_autosave_after_fetch(doc):
	"""First Fetch on a new FWO: save without business-validation errors.

	Applies QI warehouse / row totals only. Manual Save still runs the full
	checks (RM yield, batch, QI warehouse, etc.).
	"""
	import json

	if isinstance(doc, str):
		doc = json.loads(doc)

	fwo = frappe.get_doc(doc)
	if cint(fwo.docstatus) != 0:
		frappe.throw(frappe._("Only draft Finish Work Orders can be auto-saved after fetch."))

	fwo.flags.fwo_silent_autosave = True
	fwo.flags.ignore_version = True
	fwo.save()
	return fwo.as_dict()


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_available_batches(doctype, txt, searchfield, start, page_len, filters):

    item_code = filters.get("item_code")
    warehouse = filters.get("warehouse")
    supplier = filters.get("supplier")

    if not item_code or not warehouse:
        return []

    supplier_condition = ""
    if supplier:
        supplier_condition = " AND pr.supplier = %(supplier)s "

    return frappe.db.sql(f"""
        SELECT
            sbe.batch_no,
            CONCAT(
                ROUND(SUM(sbe.qty - IFNULL(sbe.delivered_qty, 0)), 3),
                ', ',
                sabb.posting_date,
                ', ',
                sabb.voucher_no
            ) as description

        FROM
            `tabSerial and Batch Entry` sbe

        INNER JOIN
            `tabSerial and Batch Bundle` sabb
            ON sabb.name = sbe.parent

        INNER JOIN
            `tabBatch` b
            ON b.name = sbe.batch_no
            AND b.item = %(item_code)s

        LEFT JOIN
            `tabPurchase Receipt` pr
            ON pr.name = b.reference_name
            AND b.reference_doctype = 'Purchase Receipt'

        WHERE
            sabb.item_code = %(item_code)s
            AND sbe.warehouse = %(warehouse)s
            AND sabb.is_cancelled = 0
            AND sbe.batch_no LIKE %(txt)s
            {supplier_condition}

        GROUP BY
            sbe.batch_no

        HAVING
            SUM(sbe.qty - IFNULL(sbe.delivered_qty, 0)) > 0

        ORDER BY
            sabb.posting_date ASC

        LIMIT %(start)s, %(page_len)s
    """, {
        "item_code": item_code,
        "warehouse": warehouse,
        "supplier": supplier,
        "txt": f"%{txt}%",
        "start": start,
        "page_len": page_len
    })


@frappe.whitelist()
def get_bom_raw_materials_for_items(items):
	"""Disabled: Fetch Pending Work Orders must not auto-fill Raw Materials.

	Previously this scaled default BOM components into the FWO Raw Materials
	table. Shop-floor flow expects RM to be entered manually (item / batch /
	warehouse / qty). Kept as a whitelist stub so any cached client still
	calling it receives an empty list instead of populating RM rows.
	"""
	return []