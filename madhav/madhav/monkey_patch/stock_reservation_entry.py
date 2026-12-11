from __future__ import annotations
import frappe
from frappe import _
from frappe.utils import flt, cint

# Team feedback 9 (4 Dec 2026), point 1 / Q9-1: Reserve takes only stock of
# the exact ordered length, oldest first. Other lengths are reserved only when
# the user ticks the batches in the Reserve dialog (picked_batches). Before,
# a ±2 m window was taken without asking (MU-SO26-00668: 5.15 m and 10.5 m
# bars for a 5.62 m line).
#
# Team feedback 11 (8 Dec 2026), 1.3 / MAD-181: lines with an assorted length
# (F/L 10-12 m, T/L 5-7 m, madhav.madhav.utils.assorted_length) take nothing
# by themselves: the list opens with the batches inside the range only and the
# user ticks them (``pick_only``). Before, they took any length, oldest first
# (MU-SO26-00671, F/L: a 3.555 m batch was reserved).
EXACT_LENGTH_TOLERANCE = 0.005


def _get_batch_constraints(voucher_type, voucher_detail_no, item_code=None,from_voucher_type=None):
    """Length rule of a Sales Order line for automatic batch picking.

    ``min_length`` / ``max_length``: the exact ordered length (± 5 mm); on
    an F/L / T/L line its range, with ``pick_only`` (nothing taken by itself,
    only the batches the user ticks) and ``assorted`` (F/L or T/L).
    ``picked_batches``: {batch_no: qty} the user ticked in the Reserve dialog
    (frappe.flags.stock_reservation_item_ranges); nothing else is taken.
    """
    # For Batch Wise Reservation Tool, don't apply length constraints
    # Let auto batch selection work without length filtering
    if from_voucher_type == "Batch Wise Reservation Tool":
        return frappe._dict({"min_length": None, "max_length": None})

    constraints = frappe._dict({"min_length": None, "max_length": None})

    if voucher_type != "Sales Order" or not voucher_detail_no:
        return constraints

    if not frappe.db.has_column("Sales Order Item", "length_size"):
        return constraints

    line = frappe.db.get_value(
        "Sales Order Item", voucher_detail_no, ["length_size", "assorted_length"], as_dict=True
    ) or frappe._dict()

    flag_ranges = getattr(frappe.flags, "stock_reservation_item_ranges", {}) or {}
    flag_data = flag_ranges.get(voucher_detail_no) or {}
    constraints["picked_batches"] = dict(flag_data.get("picked_batches") or {})

    from madhav.madhav.utils.assorted_length import assorted_range

    bounds = assorted_range(line.get("assorted_length"))
    if bounds:
        constraints.update({
            "min_length": bounds[0],
            "max_length": bounds[1],
            "pick_only": 1,
            "assorted": line.get("assorted_length").strip().upper(),
        })
        return constraints

    min_length, max_length = _default_length_window(line.get("length_size"))
    if min_length is None:
        return constraints
    constraints.update({"min_length": min_length, "max_length": max_length})
    return constraints


def _default_length_window(length_size):
    """(min_length, max_length) of the exact length; (None, None) without a length."""
    length_size = flt(length_size)
    if length_size <= 0:
        return None, None
    return length_size - EXACT_LENGTH_TOLERANCE, length_size + EXACT_LENGTH_TOLERANCE


def _batch_in_window(length, min_length=None, max_length=None):
    """Inclusive bounds, as the old SQL filter. A batch without a length
    (0 or empty) is never inside a window: the user must accept it."""
    if length is None or flt(length) <= 0:
        return min_length is None and max_length is None
    if min_length is not None and flt(length) < flt(min_length):
        return False
    if max_length is not None and flt(length) > flt(max_length):
        return False
    return True


def _split_batches_by_window(batch_nos, min_length=None, max_length=None):
    """Split batches into (inside, outside) the length window, each oldest first.

    Oldest first is Madhav's FIFO everywhere (Delivery Note reserved pool):
    production date, then when the batch was created
    (``reserved_length_groups.fifo_sort_key``). Disabled batches are left out.
    Rows: ``{batch_no, length, assorted_length, batch_date, creation}``.

    Team feedback 7 Q2 (3 Dec 2026): reserve on FIFO basis. Before, batches
    inside the window were taken shortest first.
    """
    from madhav.madhav.utils.reserved_length_groups import fifo_sort_key

    if not batch_nos:
        return [], []

    min_length = flt(min_length) if min_length not in (None, "") else None
    max_length = flt(max_length) if max_length not in (None, "") else None

    rows = frappe.get_all(
        "Batch",
        filters={"name": ["in", list(set(batch_nos))], "disabled": 0},
        fields=[
            "name as batch_no",
            "average_length as length",
            "assorted_length",
            "manufacturing_date as batch_date",
            "creation",
            "pieces as batch_pieces",
            "batch_qty",
            "section_weight",
        ],
    )
    rows.sort(key=fifo_sort_key)

    inside, outside = [], []
    for row in rows:
        (inside if _batch_in_window(row.length, min_length, max_length) else outside).append(row)
    return inside, outside


def _get_eligible_batches_ordered(batch_nos, min_length=None, max_length=None):
    """
    From the given batch_nos list, return only those whose average_length
    is within [min_length, max_length] (both inclusive), oldest first (FIFO).
    """
    inside, _outside = _split_batches_by_window(batch_nos, min_length, max_length)
    return [r.batch_no for r in inside]


def _get_eligible_batches(batch_nos, min_length=None, max_length=None):
    return set(
        _get_eligible_batches_ordered(
            batch_nos, min_length=min_length, max_length=max_length
        )
    )


def _free_batch_qty(item_code, warehouse):
    """{batch_no: free qty} in the warehouse, less what other reservations hold."""
    import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as _sabb

    available_batches = _sabb.get_auto_batch_nos(
        frappe._dict(
            {
                "item_code": item_code,
                "warehouse": warehouse,
                "qty": 0,
                "based_on": frappe.db.get_single_value(
                    "Stock Settings", "pick_serial_and_batch_based_on"
                ),
            }
        )
    ) or []
    out = {}
    for b in available_batches:
        if b.batch_no and flt(b.qty) > 0:
            out[b.batch_no] = flt(out.get(b.batch_no)) + flt(b.qty)
    return out


def free_pieces(row, free_qty, item_code=None):
    """Whole bars still free on a batch row of ``_split_batches_by_window``.

    From the batch's piece count, scaled to the free qty (as the Batch-Wise
    Reservation Tool does); from weight when the batch has no piece count.
    None when it can't be told (no length or weight)."""
    free_qty = flt(free_qty)
    if free_qty <= 0:
        return 0
    physical = cint(row.get("batch_pieces"))
    basis = flt(row.get("batch_qty"))
    if physical > 0:
        if basis <= 0:
            return physical
        return max(0, min(physical, int(round(physical * free_qty / basis))))
    section_weight = flt(row.get("section_weight")) or (
        flt(frappe.get_cached_value("Item", item_code, "weight_per_meter")) if item_code else 0
    )
    length = flt(row.get("length"))
    if length <= 0 or section_weight <= 0:
        return None
    return int(round(free_qty * 1000 / (length * section_weight)))


def get_reservation_plan(item_code, warehouse, min_length=None, max_length=None, pick_only=False):
    """Free batch stock for a Sales Order line, split by its length rule.

    ``inside``: the exact ordered length, oldest first, taken by Reserve.
    ``outside``: the other lengths, oldest first, offered for ticking in the
    Reserve dialog. Rows carry ``qty`` and ``pieces`` (free).
    Batches with no whole bar free ("crumbs", e.g. 0.002 t left on an empty
    batch) are never offered or taken (team feedback 9, point 1).

    ``pick_only`` (F/L / T/L line, min/max its range; team feedback 11, 1.3):
    nothing is taken by itself, ``outside`` is the batches inside the range
    and the rest are left out (``rejected``, by batch).
    """
    free = _free_batch_qty(item_code, warehouse)
    rejected = {}
    if pick_only:
        from madhav.madhav.utils.assorted_length import length_in_bounds

        rows, _none = _split_batches_by_window(list(free))
        outside, rejected = [], {}
        for r in rows:
            if length_in_bounds(r.length, (min_length, max_length)):
                outside.append(r)
            else:
                rejected[r.batch_no] = r
        inside = []
    else:
        inside, outside = _split_batches_by_window(list(free), min_length, max_length)
    crumbs = []
    kept_inside, kept_outside = [], []
    for rows, kept in ((inside, kept_inside), (outside, kept_outside)):
        for row in rows:
            row.qty = free.get(row.batch_no, 0)
            row.pieces = free_pieces(row, row.qty, item_code)
            (crumbs if row.pieces == 0 else kept).append(row)
    return frappe._dict(
        inside=kept_inside,
        outside=kept_outside,
        crumbs=crumbs,
        inside_qty=sum(r.qty for r in kept_inside),
        outside_qty=sum(r.qty for r in kept_outside),
        pick_only=1 if pick_only else 0,
        rejected=rejected,
    )


def picked_qty_by_batch(plan, picked, sales_order_item=None):
    """{batch_no: qty} of the ticked batches, checked against the plan.

    ``picked``: rows ``{batch_no, pieces}`` (or ``qty``) from the dialog. Only
    free batches at other lengths can be ticked (on an F/L / T/L line, only
    those inside its range); pieces give whole bars at the batch's own weight
    per bar, all pieces the whole free qty."""
    from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
        qty_for_pieces,
    )

    offered = {r.batch_no: r for r in plan.outside}
    out = {}
    for p in picked or []:
        p = frappe._dict(p)
        row = offered.get(p.batch_no)
        if not row and plan.get("pick_only") and sales_order_item:
            from madhav.madhav.utils.assorted_length import throw_if_out_of_range

            throw_if_out_of_range(sales_order_item, batch_no=p.batch_no)
        if not row:
            frappe.throw(
                _("Batch {0} can't be reserved here: it is not free stock of this item at another length.").format(
                    frappe.bold(p.batch_no)
                ),
                title=_("Ticked Batches"),
            )
        if row.pieces and p.get("pieces") not in (None, ""):
            qty = qty_for_pieces(p.pieces, row.qty, row.pieces)
        else:
            qty = min(flt(p.get("qty")) or flt(row.qty), flt(row.qty))
        if qty > 0:
            out[row.batch_no] = flt(out.get(row.batch_no)) + qty
    return out


def _get_filtered_available_qty(item_code, warehouse, constraints):
    """
    Return total available qty considering only batches that pass length filter,
    plus the stock at other lengths when the user accepted it.
    """
    plan = get_reservation_plan(
        item_code,
        warehouse,
        constraints.get("min_length"),
        constraints.get("max_length"),
        pick_only=cint(constraints.get("pick_only")),
    )
    return plan.inside_qty + sum(picked_qty_by_batch(
        plan, [{"batch_no": b, "qty": q} for b, q in (constraints.get("picked_batches") or {}).items()]
    ).values())


def _get_batch_debug_details(item_code, warehouse, constraints):
    """For error messages — show what batches exist vs what passed the filter."""
    import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as _sabb

    available_batches = (
        _sabb.get_auto_batch_nos(
            frappe._dict(
                {
                    "item_code": item_code,
                    "warehouse": warehouse,
                    "qty": 0,
                    "based_on": frappe.db.get_single_value(
                        "Stock Settings", "pick_serial_and_batch_based_on"
                    ),
                }
            )
        )
        or []
    )

    available_batch_nos = [b.batch_no for b in available_batches if b.batch_no]
    eligible_batch_nos = _get_eligible_batches_ordered(
        available_batch_nos,
        min_length=constraints.get("min_length"),
        max_length=constraints.get("max_length"),
    )

    return frappe._dict(
        {
            "warehouse": warehouse,
            "available_batches": available_batch_nos,
            "eligible_batches": eligible_batch_nos,
        }
    )


# ---------------------------------------------------------------------------
# Consolidated message builder
# ---------------------------------------------------------------------------

def _build_stock_reservation_summary(prep_items, filtered_out, reservation_results):
    """
    Build a single well-structured HTML message combining:
    1. Preparation summary (table of items with eligible batches)
    2. Filtered-out items (if any)
    3. Reservation results (batches used per item)
    """
    from frappe.utils import flt

    parts = []

    # --- Section 1: Preparation Summary ---
    if prep_items:
        # Deduplicate by item_code (keep first occurrence)
        seen = set()
        unique_items = []
        for item in prep_items:
            if item["item_code"] not in seen:
                seen.add(item["item_code"])
                unique_items.append(item)

        show_other = any(flt(i.get("other_lengths_qty")) > 0 for i in unique_items)
        rows = ""
        for item in unique_items:
            rows += (
                "<tr>"
                "<td>{item_code}</td>"
                "<td style='text-align:right'>{batches}</td>"
                "<td style='text-align:right'>{available}</td>"
                "<td style='text-align:right'>{requested}</td>"
                "{other}"
                "</tr>"
            ).format(
                item_code=item["item_code"],
                batches=item["eligible_batches"],
                available=flt(item["total_eligible_qty"], 3),
                requested=flt(item["requested_qty"], 3),
                other=(
                    "<td style='text-align:right'>{0}</td>".format(
                        flt(item.get("other_lengths_qty"), 3)
                    )
                    if show_other
                    else ""
                ),
            )

        parts.append(
            "<p><b>{title}</b></p>"
            "<table class='table table-bordered' style='width:100%'>"
            "<thead><tr>"
            "<th>{h_item}</th>"
            "<th style='text-align:right'>{h_batches}</th>"
            "<th style='text-align:right'>{h_avail}</th>"
            "<th style='text-align:right'>{h_req}</th>"
            "{h_other}"
            "</tr></thead>"
            "<tbody>{rows}</tbody>"
            "</table>".format(
                title=_("Preparation Summary"),
                h_item=_("Item Code"),
                h_batches=_("Eligible Batches"),
                h_avail=_("Available Qty"),
                h_req=_("Requested Qty"),
                h_other=(
                    "<th style='text-align:right'>{0}</th>".format(
                        _("Ticked Batches")
                    )
                    if show_other
                    else ""
                ),
                rows=rows,
            )
        )

    # --- Section 2: Filtered-Out Items ---
    if filtered_out:
        # Each skipped row says why (feedback 9: "no free stock at 10 m, tick
        # batches of other lengths"); the old text asked to change the length.
        seen = set()
        lines = []
        for entry in filtered_out:
            text = entry.get("message") or _("{0}: no free stock.").format(entry.get("item_code"))
            if text not in seen:
                seen.add(text)
                lines.append(f"• {text}")

        parts.append(
            "<br><p><b>{title}</b></p>"
            "<p>{items}</p>".format(
                title=_("⚠️ Items Skipped (No Eligible Batches)"),
                items="<br>".join(lines),
            )
        )

    # --- Section 3: Reservation Results ---
    if reservation_results:
        # Deduplicate by item_code
        seen = set()
        unique_results = []
        for r in reservation_results:
            if r.item_code not in seen:
                seen.add(r.item_code)
                unique_results.append(r)

        rows = ""
        for r in unique_results:
            status_badge = {
                "Reserved": '<span class="badge badge-success">{0}</span>'.format(
                    _("Reserved")
                ),
                "Partial": '<span class="badge badge-warning">{0}</span>'.format(
                    _("Partial")
                ),
                "No Eligible Batches": '<span class="badge badge-danger">{0}</span>'.format(
                    _("Failed")
                ),
                "Sent to QC": '<span class="badge badge-info">{0}</span>'.format(
                    _("Sent to Quality Inspection")
                ),
            }.get(r.status, r.status)

            rows += (
                "<tr>"
                "<td>{item_code}</td>"
                "<td style='text-align:right'>{batches}</td>"
                "<td>{status}</td>"
                "</tr>"
            ).format(
                item_code=r.item_code,
                batches=r.batch_count,
                status=status_badge,
            )

        parts.append(
            "<br><p><b>{title}</b></p>"
            "<table class='table table-bordered' style='width:100%'>"
            "<thead><tr>"
            "<th>{h_item}</th>"
            "<th style='text-align:right'>{h_batches}</th>"
            "<th>{h_status}</th>"
            "</tr></thead>"
            "<tbody>{rows}</tbody>"
            "</table>".format(
                title=_("Reservation Results"),
                h_item=_("Item Code"),
                h_batches=_("Batches Used"),
                h_status=_("Status"),
                rows=rows,
            )
        )

    return "<br>".join(parts) if parts else ""


# ---------------------------------------------------------------------------
# Stamp custom fields on SRE sb_entries after reservation
# ---------------------------------------------------------------------------


def _update_sb_entries_custom_fields(doc):
    """Stamp length, pieces and section_weight on each Serial and Batch Entry row.

    Intended for newly auto-reserved SO lines only: batch-first length and
    integer pieces are derived here so reservation rows match physical batch
    dimensions. DN cancel restore reuses snapshot values instead — see
    ``_recreate_stock_reservation_from_snapshot`` in delivery_note.py.
    """
    if doc.voucher_type != "Sales Order" or not doc.voucher_detail_no:
        return

    from madhav.madhav.utils.stock_piece_utils import (
        cap_resolved_pieces_for_batch,
        int_pieces_from_qty,
        resolve_entry_length,
        resolve_entry_section_weight,
    )

    so_item = frappe.get_doc("Sales Order Item", doc.voucher_detail_no)

    for row in doc.get("sb_entries", []):
        length = resolve_entry_length(row, row.batch_no, doc.voucher_detail_no)
        section_weight = resolve_entry_section_weight(
            row, doc.item_code, length, row.batch_no
        )
        row.length = length
        row.section_weight = section_weight

        entry_qty = flt(row.qty)
        if entry_qty and length and section_weight:
            row.pieces = int_pieces_from_qty(entry_qty, length, section_weight)
        else:
            row.pieces = cint(so_item.get("pieces"))
        # Ceil from weight can be one bar above FWO/Batch (21 → 22).
        # Cap pieces only; reserved qty stays the reservation weight.
        row.pieces = cap_resolved_pieces_for_batch(row.pieces, row.batch_no)

def auto_reserve_serial_and_batch(self, based_on=None):
    """
    Intercept ERPNext's auto batch picking for a Sales Order line.

    Takes the batches of the exact ordered length, oldest first, then only
    the batches the user ticked in the Reserve dialog, each up to the qty
    ticked (on an F/L / T/L line only the ticked batches, inside its range).
    Batches with no whole bar free are never taken (team feedback 9, point 1).
    """
    import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as _sabb

    constraints = _get_batch_constraints(
        self.voucher_type, self.voucher_detail_no, self.item_code ,self.from_voucher_type
    )

    # No length rule on this item — run original unchanged
    if constraints.get("min_length") is None and constraints.get("max_length") is None:
        _ORIGINAL_AUTO_RESERVE_SERIAL_AND_BATCH(self, based_on=based_on)
        _update_sb_entries_custom_fields(self)
        return

    based_on_value = based_on or frappe.db.get_single_value(
        "Stock Settings", "pick_serial_and_batch_based_on"
    )

    # Step 1: Get all available batches for this item+warehouse
    available_batches = _sabb.get_auto_batch_nos(
        frappe._dict(
            {
                "item_code": self.item_code,
                "warehouse": self.warehouse,
                "qty": 0,
                "based_on": based_on_value,
            }
        )
    )

    if not available_batches:
        _ORIGINAL_AUTO_RESERVE_SERIAL_AND_BATCH(self, based_on=based_on)
        _update_sb_entries_custom_fields(self)
        return

    # Step 2: exact length, oldest first; then the ticked batches.
    plan = get_reservation_plan(
        self.item_code,
        self.warehouse,
        constraints.get("min_length"),
        constraints.get("max_length"),
        pick_only=cint(constraints.get("pick_only")),
    )
    picked = picked_qty_by_batch(
        plan,
        [{"batch_no": b, "qty": q} for b, q in (constraints.get("picked_batches") or {}).items()],
        sales_order_item=self.voucher_detail_no,
    )
    eligible_ordered = [r.batch_no for r in plan.inside] + [b for b in picked if b]
    take_cap = dict(picked)

    if not eligible_ordered:
        results = frappe.flags.setdefault("stock_reservation_results", [])
        results.append(
            frappe._dict(
                {
                    "item_code": self.item_code,
                    "batch_count": 0,
                    "status": "No Eligible Batches",
                    "min_length": constraints.get("min_length"),
                    "max_length": constraints.get("max_length"),
                }
            )
        )
        _update_sb_entries_custom_fields(self)
        return

    # Step 3: Build ordered batch list preserving qty from get_auto_batch_nos
    eligible_set = set(eligible_ordered)
    batch_qty_map = {}
    for b in available_batches:
        if b.batch_no in eligible_set:
            if b.batch_no in batch_qty_map:
                batch_qty_map[b.batch_no].qty = flt(batch_qty_map[b.batch_no].qty) + flt(b.qty)
            else:
                batch_qty_map[b.batch_no] = frappe._dict(b)

    ordered_batches = []
    for bn in eligible_ordered:
        if bn in batch_qty_map:
            batch = frappe._dict(batch_qty_map[bn])
            if bn in take_cap:
                batch.qty = min(flt(batch.qty), flt(take_cap[bn]))
            ordered_batches.append(batch)

    # Debug: Log how many eligible batches we found
    frappe.logger("madhav.reservation").debug(
        f"Found {len(ordered_batches)} eligible batches for item {self.item_code}"
    )

    # Step 4: Patch get_auto_batch_nos to return ALL eligible batches
    _original_get_auto_batch_nos = _sabb.get_auto_batch_nos

    def _patched_get_auto_batch_nos(kwargs):
        if (
            kwargs.get("item_code") == self.item_code
            and kwargs.get("warehouse") == self.warehouse
        ):
            qty = flt(kwargs.get("qty"))

            # If we're requesting the full quantity for reservation
            if qty > 0:
                # We need to return batches that can fulfill the required qty
                # BUT we should include all eligible batches in the selection
                # Let's calculate cumulative qty and include all batches until we meet the requirement
                cumulative_qty = 0
                selected_batches = []

                for batch in ordered_batches:
                    if cumulative_qty < qty:
                        # Include this batch in the selection
                        # Calculate how much to take from this batch
                        remaining_needed = qty - cumulative_qty
                        take_qty = min(batch.qty, remaining_needed)

                        # Create a copy with the taken qty
                        batch_copy = frappe._dict(batch)
                        batch_copy.qty = take_qty
                        selected_batches.append(batch_copy)
                        cumulative_qty += take_qty
                    else:
                        break

                # If we still need more quantity but have no more batches,
                # return what we have (will trigger shortage error)
                if cumulative_qty < qty:
                    results = frappe.flags.setdefault("stock_reservation_results", [])
                    results.append(
                        frappe._dict(
                            {
                                "item_code": self.item_code,
                                "batch_count": len(selected_batches),
                                "status": "Partial",
                                "available_qty": cumulative_qty,
                                "requested_qty": qty,
                            }
                        )
                    )

                return selected_batches if selected_batches else ordered_batches
            else:
                # When qty is 0, return ALL eligible batches (this is for the initial selection)
                return ordered_batches

        return _original_get_auto_batch_nos(kwargs)

    _sabb.get_auto_batch_nos = _patched_get_auto_batch_nos

    try:
        _ORIGINAL_AUTO_RESERVE_SERIAL_AND_BATCH(self, based_on=based_on)

        # Collect result silently — caller will emit one consolidated message
        if hasattr(self, "sb_entries") and self.sb_entries:
            batch_count = len(
                set([entry.batch_no for entry in self.sb_entries if entry.batch_no])
            )
            results = frappe.flags.setdefault("stock_reservation_results", [])
            results.append(
                frappe._dict(
                    {
                        "item_code": self.item_code,
                        "batch_count": batch_count,
                        "status": "Reserved",
                    }
                )
            )
    finally:
        _sabb.get_auto_batch_nos = _original_get_auto_batch_nos

    _update_sb_entries_custom_fields(self)

def create_stock_reservation_entries_for_so_items(
    sales_order,
    items_details=None,
    from_voucher_type=None,
    notify=True,
):
    """
    Before calling ERPNext's original function:
    1. Read max_length per item from the dialog (via items_details)
    2. Set frappe.flags so auto_reserve_serial_and_batch can read constraints
    3. Filter out items with no eligible batches (show clear warning)
    4. Cap qty_to_reserve to eligible batch stock
    5. Create Serial and Batch Bundle with specified batch_no if provided
    """
    if from_voucher_type in ["Purchase Receipt","Stock Entry"]:
        return _ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS(
            sales_order=sales_order,
            items_details=items_details,
            from_voucher_type=from_voucher_type,
            notify=notify,
        )
    from madhav.madhav.utils.qc_line import line_quality_required

    items_details = list(items_details or [])
    qc_rows = []  # team feedback 12: QC lines go to Quality Inspection
    qc_untick = []  # on submit: QC lines left out of ERPNext's own call
    frappe.flags.stock_reservation_item_ranges = {}
    frappe.flags.stock_reservation_results = []  # collected by auto_reserve_serial_and_batch

    try:
        if items_details:
            updated_items_details = []
            filtered_out_items = []
            successful_items = []

            for row in items_details:
                row = frappe._dict(row)
                so_item = frappe.get_doc(
                    "Sales Order Item", row.get("sales_order_item")
                )
                warehouse = row.get("warehouse") or so_item.warehouse
                # Team feedback 12 (MAD-147 / MAD-205): a line with Quality
                # Required is picked as below, then sent to QC instead of
                # reserved (_send_qc_rows_to_qc). It may take only what the
                # line still needs past what is already held in QC for it.
                qc_open = None
                if line_quality_required(so_item.name, so_item.parent):
                    qc_open, refusal = _qc_line_open_qty(so_item, warehouse)
                    if refusal:
                        filtered_out_items.append({"item_code": so_item.item_code, "message": refusal})
                        continue
                    row["_qc"] = 1
                has_batch_no = frappe.get_cached_value(
                    "Item", so_item.item_code, "has_batch_no"
                )

                # Team feedback 9, point 1: the line's own length rule (exact
                # length); other lengths only as the batches the user ticked
                # (picked_batches on the row). F/L / T/L: only the ticked
                # batches, inside the range (team feedback 11, 1.3).
                frappe.flags.stock_reservation_item_ranges[so_item.name] = {"picked_batches": {}}

                constraints = _get_batch_constraints(
                    "Sales Order", so_item.name, so_item.item_code, from_voucher_type
                )

                if has_batch_no:
                    plan = get_reservation_plan(
                        so_item.item_code,
                        warehouse,
                        constraints.get("min_length"),
                        constraints.get("max_length"),
                        pick_only=cint(constraints.get("pick_only")),
                    )
                    picked = picked_qty_by_batch(plan, row.get("picked_batches"), sales_order_item=so_item.name)
                    frappe.flags.stock_reservation_item_ranges[so_item.name]["picked_batches"] = picked

                    conversion_factor = (
                        flt(row.get("conversion_factor"))
                        or flt(so_item.conversion_factor)
                        or 1
                    )
                    requested_qty = flt(row.get("qty_to_reserve")) * conversion_factor
                    if qc_open is not None:
                        requested_qty = min(requested_qty, qc_open)
                    picked_qty = sum(picked.values())
                    exact_taken = min(plan.inside_qty, requested_qty)
                    if picked_qty > requested_qty - exact_taken + QTY_EPSILON and plan.pick_only:
                        frappe.throw(
                            _(
                                "Row #{0}: the ticked batches ({1}) are more than Item {2} still needs ({3}). "
                                "Reduce the pieces."
                            ).format(
                                so_item.idx,
                                flt(picked_qty, 3),
                                frappe.bold(so_item.item_code),
                                flt(requested_qty, 3),
                            ),
                            title=_("Ticked Batches"),
                        )
                    if picked_qty > requested_qty - exact_taken + QTY_EPSILON:
                        frappe.throw(
                            _(
                                "Row #{0}: the ticked batches ({1}) are more than Item {2} still needs "
                                "after the exact length ({3}). Reduce the pieces."
                            ).format(
                                so_item.idx,
                                flt(picked_qty, 3),
                                frappe.bold(so_item.item_code),
                                flt(max(0, requested_qty - exact_taken), 3),
                            ),
                            title=_("Ticked Batches"),
                        )
                    eligible_stock_qty = plan.inside_qty + picked_qty

                    if eligible_stock_qty <= 0:
                        filtered_out_items.append(
                            {
                                "item_code": so_item.item_code,
                                "message": (
                                    _assorted_nothing_ticked(so_item, constraints, plan)
                                    if plan.pick_only
                                    else _(
                                        "Row #{0}: No free stock of Item {1} at {2} m. "
                                        "Tick batches of other lengths in the Reserve dialog if the customer accepts them."
                                    ).format(
                                        so_item.idx,
                                        frappe.bold(so_item.item_code),
                                        frappe.bold(flt(so_item.length_size)),
                                    )
                                ),
                            }
                        )
                        continue

                    requested_qty = min(requested_qty, eligible_stock_qty)

                    if requested_qty <= 0:
                        filtered_out_items.append(
                            {
                                "item_code": so_item.item_code,
                                "message": _(
                                    "Row #{0}: Quantity to reserve for Item {1} becomes 0 after length filter."
                                ).format(so_item.idx, frappe.bold(so_item.item_code)),
                            }
                        )
                        continue

                    row.qty_to_reserve = requested_qty / conversion_factor

                    successful_items.append(
                        {
                            "item_code": so_item.item_code,
                            "eligible_batches": len(plan.inside) + len(picked),
                            "total_eligible_qty": eligible_stock_qty,
                            "requested_qty": requested_qty,
                            "other_lengths_qty": picked_qty,
                        }
                    )

                elif qc_open is not None:
                    conversion_factor = flt(row.get("conversion_factor")) or flt(so_item.conversion_factor) or 1
                    row.qty_to_reserve = min(flt(row.get("qty_to_reserve")), qc_open / conversion_factor)

                updated_items_details.append(row)

            # Show success message if items were successfully prepared
            if successful_items and notify:
                # Store for consolidated message — don't emit yet
                frappe.flags.stock_reservation_prep_items = successful_items

            if filtered_out_items:
                # Store for consolidated message — don't emit yet
                frappe.flags.stock_reservation_filtered_out = filtered_out_items

            if not updated_items_details:
                # Every row was filtered out (e.g. no batch matched the
                # length window) — surface that to the user instead of
                # silently returning, which the caller was previously
                # reporting back as a plain "success".
                if notify and filtered_out_items:
                    summary_html = _build_stock_reservation_summary(
                        [], filtered_out_items, []
                    )
                    if summary_html:
                        frappe.msgprint(
                            summary_html,
                            title=_("Stock Reservation Summary"),
                            indicator="orange",
                        )
                return {"status": "no_eligible_items", "filtered_out": filtered_out_items}

            items_details = updated_items_details

        else:
            # Called on SO submit / Update Items (no dialog) — set length window per item
            for so_item in sales_order.get("items") or []:
                if not so_item.get("reserve_stock"):
                    continue

                has_batch_no = frappe.get_cached_value(
                    "Item", so_item.item_code, "has_batch_no"
                )
                constraints = _get_batch_constraints(
                    "Sales Order", so_item.name, so_item.item_code, from_voucher_type
                )
                if has_batch_no:
                    so_item.qty_to_reserve = _get_filtered_available_qty(
                        so_item.item_code, so_item.warehouse, constraints
                    )

                # Team feedback 12: a QC line is sent to QC (see the dialog
                # path). Only this call skips it here; the tick is kept.
                if line_quality_required(so_item.name, so_item.parent):
                    qc_open, refusal = _qc_line_open_qty(so_item, so_item.warehouse)
                    so_item.reserve_stock = 0
                    qc_untick.append(so_item)
                    if refusal:
                        if notify:
                            frappe.msgprint(refusal, title=_("Stock Reservation"), indicator="orange")
                        continue
                    qty = qc_open
                    if has_batch_no:
                        qty = min(qty, flt(so_item.qty_to_reserve))
                    if qty > QTY_EPSILON:
                        qc_rows.append(frappe._dict(
                            sales_order_item=so_item.name,
                            warehouse=so_item.warehouse,
                            conversion_factor=flt(so_item.conversion_factor) or 1,
                            qty_to_reserve=qty / (flt(so_item.conversion_factor) or 1),
                            reserve_stock=1,
                        ))


        for row in items_details:
            row["reserve_stock"] = 1

        dialog = bool(items_details)
        if dialog:
            qc_rows = [row for row in items_details if row.get("_qc")]
            items_details = [row for row in items_details if not row.get("_qc")]

        # Call the original function (lines without QC; on submit, every
        # ticked line but the QC ones)
        result = None
        if items_details or not dialog:
            result = _ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS(
                sales_order=sales_order,
                items_details=items_details or None,
                from_voucher_type=from_voucher_type,
                notify=notify,
            )
        for so_item in qc_untick:
            so_item.reserve_stock = 1
        sent = _send_qc_rows_to_qc(sales_order, qc_rows, from_voucher_type) if qc_rows else None

        # Show final consolidated message after reservation
        if notify:
            prep_items = frappe.flags.get("stock_reservation_prep_items") or []
            filtered_out = frappe.flags.get("stock_reservation_filtered_out") or []
            reservation_results = frappe.flags.get("stock_reservation_results") or []

            if prep_items or filtered_out or reservation_results:
                summary_html = _build_stock_reservation_summary(
                    prep_items, filtered_out, reservation_results
                )
                if summary_html:
                    frappe.msgprint(
                        summary_html,
                        title=_("Stock Reservation Summary"),
                        indicator="green",
                    )
            if sent:
                _qc_sent_message(sales_order, sent)

        return result

    finally:
        frappe.flags.stock_reservation_item_ranges = {}
        frappe.flags.stock_reservation_results = []
        frappe.flags.stock_reservation_prep_items = []
        frappe.flags.stock_reservation_filtered_out = []


# ---------------------------------------------------------------------------
# Team feedback 12 (10 Dec 2026, MAD-147 / MAD-205): Reserve on a QC line
# sends the stock to Quality Inspection; it is reserved when QC accepts it.
# ---------------------------------------------------------------------------

def _qc_line_open_qty(so_item, warehouse):
    """(stock qty a QC line may still send to QC, refusal or None).

    What ERPNext would still reserve on the line, less what is already held
    in QC for it and not reserved yet (MAD-134): Reserve counts only
    reservations, so a second Reserve would send the same need again."""
    from erpnext.selling.doctype.sales_order.sales_order import get_unreserved_qty
    from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
        get_sre_reserved_qty_details_for_voucher,
    )

    from madhav.madhav.utils.qc_line import held_qty, reserve_from_qc_warehouse_refusal

    refusal = reserve_from_qc_warehouse_refusal(so_item, warehouse)
    if refusal:
        return 0.0, refusal
    reserved = get_sre_reserved_qty_details_for_voucher("Sales Order", so_item.parent)
    held = held_qty(sales_order_item=so_item.name)
    open_qty = flt(get_unreserved_qty(so_item, reserved) - held, 6)
    if open_qty <= QTY_EPSILON:
        return 0.0, _(
            "Row #{0}: {1} is already reserved or Under Inspection for this line ({2} in Quality Inspection)."
        ).format(so_item.idx, frappe.bold(so_item.item_code), flt(held, 3))
    return open_qty, None


def _picks_without_reserving(sales_order, rows, from_voucher_type=None):
    """The batches Reserve would reserve for ``rows``, without reserving.

    ERPNext's Reserve (with Madhav's length rules and ticked batches) runs
    inside a savepoint; the batches it put on each new reservation are read,
    then everything it wrote is rolled back."""
    lines = list({r.get("sales_order_item") for r in rows})
    filters = {"voucher_type": "Sales Order", "voucher_no": sales_order.name, "voucher_detail_no": ["in", lines]}
    before = set(frappe.get_all("Stock Reservation Entry", filters=filters, pluck="name"))
    save_point = "madhav_reserve_to_qc"
    frappe.db.savepoint(save_point)
    picks = []
    try:
        _ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS(
            sales_order=sales_order,
            items_details=[dict(r) for r in rows],
            from_voucher_type=from_voucher_type,
            notify=False,
        )
        for name in frappe.get_all(
            "Stock Reservation Entry", filters=dict(filters, docstatus=1), pluck="name", order_by="creation"
        ):
            if name in before:
                continue
            sre = frappe.get_doc("Stock Reservation Entry", name)
            entries = [e for e in sre.get("sb_entries") or [] if flt(e.qty) > 0]
            for e in entries or [None]:
                picks.append(frappe._dict(
                    sales_order_item=sre.voucher_detail_no,
                    item_code=sre.item_code,
                    batch_no=e.batch_no if e else None,
                    qty=flt(e.qty if e else sre.reserved_qty, 3),
                    pieces=cint(e.get("pieces")) if e else 0,
                    length=flt(e.get("length")) if e else 0,
                    section_weight=flt(e.get("section_weight")) if e else 0,
                    warehouse=(e.warehouse if e else None) or sre.warehouse,
                ))
    finally:
        frappe.db.rollback(save_point=save_point)
    return picks


def _send_qc_rows_to_qc(sales_order, rows, from_voucher_type=None):
    """QC lines of a Reserve: pick as Reserve does, then send to QC."""
    from madhav.madhav.utils.qc_line import send_reserve_to_qc

    results = frappe.flags.setdefault("stock_reservation_results", [])
    start = len(results)
    picks = _picks_without_reserving(sales_order, rows, from_voucher_type)
    for r in results[start:]:
        if r.get("status") == "Reserved":
            r.status = "Sent to QC"
    if not picks:
        return None
    return send_reserve_to_qc(sales_order, picks)


def _qc_sent_message(sales_order, sent):
    idx = {d.name: d.idx for d in sales_order.get("items") or []}
    lines = []
    for r in sent.rows:
        lines.append(
            _("Row #{0}: {1}: {2} t ({3} pcs) sent to {4}.").format(
                idx.get(r.sales_order_item, ""), frappe.bold(r.item_code), flt(r.qty, 3), cint(r.pieces), r.warehouse
            )
        )
    lines.extend(sent.warnings or [])
    text = "<br>".join(lines)
    text += "<br><br>" + _(
        "These lines have Quality Required, so the stock is not reserved yet: it is reserved for the order "
        "when a Stock Transfer accepts it to Finished Goods, and freed if QC rejects it."
    )
    text += "<br>" + _("Moved by {0}, made by {1}. To take it back, cancel {1}.").format(
        ", ".join(frappe.utils.get_link_to_form("Stock Entry", m) for m in sent.moves) or "-",
        frappe.utils.get_link_to_form("Batch Wise Reservation Tool", sent.tool),
    )
    frappe.msgprint(text, title=_("Sent to Quality Inspection"), indicator="blue")


# ---------------------------------------------------------------------------
# Team feedback 7 Q2 (3 Dec 2026): ask before reserving other lengths
# ---------------------------------------------------------------------------

QTY_EPSILON = 0.0005


def _assorted_range_text(constraints):
    from madhav.madhav.utils.assorted_length import range_text

    return range_text(constraints.get("assorted"))


def _assorted_nothing_ticked(so_item, constraints, plan):
    """Skipped-row reason on an F/L / T/L line (team feedback 11, 1.3)."""
    if not plan.outside:
        return _("Row #{0}: No free stock of Item {1} inside {2} ({3}).").format(
            so_item.idx, frappe.bold(so_item.item_code), constraints.get("assorted"),
            _assorted_range_text(constraints),
        )
    return _(
        "Row #{0}: Item {1} is {2}: nothing is reserved by itself. Tick the batches in the list."
    ).format(so_item.idx, frappe.bold(so_item.item_code), constraints.get("assorted"))


def preview_reservation_rows(sales_order, items_details):
    """What the Reserve Stock dialog would reserve, before anything is written.

    Team feedback 9, point 1: for each dialog row of a batch item, the stock
    of the exact ordered length that Reserve takes by itself, oldest first;
    and when that doesn't cover the row, every free batch of the item at
    other lengths (length, free pieces, weight, warehouse, date), for the
    user to tick. Batches with no whole bar free are left out. Rows with
    ``needs_pick`` open the tick list.

    Team feedback 11, 1.3: an F/L / T/L row takes nothing by itself; the list
    opens straight away with the batches inside its range only.
    """
    out = []
    for row in items_details or []:
        row = frappe._dict(row)
        so_item = frappe.get_doc("Sales Order Item", row.get("sales_order_item"))
        if so_item.parent != sales_order.name:
            frappe.throw(
                _("Sales Order Item {0} does not belong to {1}").format(
                    so_item.name, sales_order.name
                )
            )
        if not frappe.get_cached_value("Item", so_item.item_code, "has_batch_no"):
            continue
        # Team feedback 12: a QC line is sent to QC, for what the line still
        # needs past what is held in QC for it; none from a QC warehouse.
        from madhav.madhav.utils.qc_line import line_quality_required

        qc_open = None
        if line_quality_required(so_item.name, so_item.parent):
            qc_open, refusal = _qc_line_open_qty(so_item, row.get("warehouse") or so_item.warehouse)
            if refusal:
                continue

        constraints = _get_batch_constraints("Sales Order", so_item.name, so_item.item_code)
        pick_only = cint(constraints.get("pick_only"))
        if constraints.get("min_length") is None:
            continue  # line without a length: ERPNext picks as before

        warehouse = row.get("warehouse") or so_item.warehouse
        conversion_factor = (
            flt(row.get("conversion_factor")) or flt(so_item.conversion_factor) or 1
        )
        requested = flt(row.get("qty_to_reserve")) * conversion_factor
        if qc_open is not None:
            requested = min(requested, qc_open)

        plan = get_reservation_plan(
            so_item.item_code,
            warehouse,
            constraints.get("min_length"),
            constraints.get("max_length"),
            pick_only=pick_only,
        )
        shortfall = max(0.0, requested - plan.inside_qty)
        # Less than half a bar short is weighing dust (MU-SO26-00509 row 45:
        # 0.002 t on 8 m bars): no tick list for it.
        bar_weight = flt(so_item.length_size) * flt(
            frappe.get_cached_value("Item", so_item.item_code, "weight_per_meter")
        ) / 1000
        needs_more = shortfall > QTY_EPSILON and not (0 < shortfall < bar_weight / 2)
        other = [
            frappe._dict(
                batch_no=b.batch_no,
                length=flt(b.length),
                assorted_length=(b.assorted_length or "").strip() or None,
                pieces=b.pieces,
                qty=flt(b.qty, 3),
                warehouse=warehouse,
                batch_date=b.batch_date or (str(b.creation)[:10] if b.creation else None),
            )
            for b in plan.outside
        ] if needs_more else []

        out.append(
            frappe._dict(
                sales_order_item=so_item.name,
                idx=so_item.idx,
                item_code=so_item.item_code,
                item_name=so_item.item_name,
                warehouse=warehouse,
                length_size=flt(so_item.length_size),
                assorted_length=so_item.get("assorted_length") or None,
                pick_only=pick_only,
                range_text=_assorted_range_text(constraints) if pick_only else None,
                stock_uom=so_item.stock_uom,
                requested_qty=flt(requested, 3),
                inside_qty=flt(min(plan.inside_qty, requested), 3),
                shortfall=flt(shortfall, 3),
                other_batches=other,
                needs_pick=1 if other else 0,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Bind patches — runs once at import time via hooks.py
# ---------------------------------------------------------------------------

from erpnext.stock.doctype.stock_reservation_entry import (
    stock_reservation_entry as _sre_module,
)

_ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS = (
    _sre_module.create_stock_reservation_entries_for_so_items
)
_ORIGINAL_AUTO_RESERVE_SERIAL_AND_BATCH = (
    _sre_module.StockReservationEntry.auto_reserve_serial_and_batch
)

from frappe.query_builder.functions import IfNull, Sum

def get_sre_reserved_qty_for_items_and_warehouses(
    item_code_list: list, warehouse_list: list | None = None, batch_list: list | None = None
) -> dict:
    """Open reserved qty, as ERPNext's own function returns it.

    Without ``batch_list``: ``{(item_code, warehouse): reserved_qty}``, the
    shape the Item dashboard, Stock Balance and Stock Balance Madhav look up.
    Batch reservations count their open batch rows (the header total over-
    counts multi-batch rows); Qty reservations count their header.

    With ``batch_list``: ``{(item_code, warehouse, batch_no): reserved_qty}``
    for those batches only.

    Round 4 fix: this returned batch keys for every caller, so the Reserved
    Stock column read 0 everywhere (dashboard showed 0 for FG003793 while
    20.865 t was reserved, 20 Nov 2026).
    """

    if not item_code_list:
        return {}

    sre = frappe.qb.DocType("Stock Reservation Entry")
    srei = frappe.qb.DocType("Serial and Batch Entry")

    def batch_rows(group_by_batch):
        query = (
            frappe.qb.from_(sre)
            .inner_join(srei)
            .on((sre.name == srei.parent) & (srei.parenttype == "Stock Reservation Entry"))
            .where(
                (sre.docstatus == 1)
                & sre.item_code.isin(item_code_list)
                & (sre.status.notin(["Delivered", "Cancelled"]))
                & (sre.reservation_based_on == "Serial and Batch")
            )
        )
        if warehouse_list:
            query = query.where(sre.warehouse.isin(warehouse_list))
        if batch_list:
            query = query.where(srei.batch_no.isin(batch_list))
        fields = [sre.item_code, sre.warehouse]
        if group_by_batch:
            fields.append(srei.batch_no)
        return (
            query.select(*fields, Sum(srei.qty - IfNull(srei.delivered_qty, 0)).as_("reserved_qty"))
            .groupby(*fields)
            .run(as_dict=True)
        )

    if batch_list:
        return {
            (d["item_code"], d["warehouse"], d["batch_no"]): d["reserved_qty"]
            for d in batch_rows(True)
        }

    out = {}
    for d in batch_rows(False):
        key = (d["item_code"], d["warehouse"])
        out[key] = flt(out.get(key)) + flt(d["reserved_qty"])

    qty_query = (
        frappe.qb.from_(sre)
        .select(sre.item_code, sre.warehouse, Sum(sre.reserved_qty - sre.delivered_qty).as_("reserved_qty"))
        .where(
            (sre.docstatus == 1)
            & sre.item_code.isin(item_code_list)
            & (sre.status.notin(["Delivered", "Cancelled"]))
            & (sre.reservation_based_on != "Serial and Batch")
        )
        .groupby(sre.item_code, sre.warehouse)
    )
    if warehouse_list:
        qty_query = qty_query.where(sre.warehouse.isin(warehouse_list))
    for d in qty_query.run(as_dict=True):
        key = (d["item_code"], d["warehouse"])
        out[key] = flt(out.get(key)) + flt(d["reserved_qty"])

    return {k: v for k, v in out.items() if flt(v) > 0}
