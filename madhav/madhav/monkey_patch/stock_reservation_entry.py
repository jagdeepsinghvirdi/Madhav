from __future__ import annotations
import frappe
from frappe import _
from frappe.utils import flt, cint

def _get_batch_constraints(voucher_type, voucher_detail_no, item_code=None,from_voucher_type=None):
    """
    Read length_size from SO Item and return min/max length constraints.
    min_length = length_size
    max_length = length_size + 1.5
    These can be overridden per-item via frappe.flags.stock_reservation_item_ranges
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

    length_size = flt(
        frappe.db.get_value("Sales Order Item", voucher_detail_no, "length_size")
    )

    if length_size <= 0:
        return constraints

    default_min, default_max = _default_length_window(length_size)

    # Check if dialog passed a custom max_length for this item
    flag_ranges = getattr(frappe.flags, "stock_reservation_item_ranges", {}) or {}
    flag_data = flag_ranges.get(voucher_detail_no) or {}

    raw_max = flag_data.get("max_length")
    raw_min = flag_data.get("min_length")

    max_length = flt(raw_max) if raw_max not in (None, "") else default_max
    min_length = flt(raw_min) if raw_min not in (None, "") else default_min

    # REMOVED: previously "min_length = flt(min_length) or default_min" -
    # `or` treats 0 as falsy, so an explicit min_length of 0 was silently
    # replaced with default_min. Only fall back when genuinely unset.
    if min_length is None:
        min_length = default_min
    if max_length is None:
        max_length = default_max

    # Restored (team feedback 4 usage review, 26 Nov 2026): the 10 Sep change
    # (2dea563) dropped these lines, so the function returned None for every
    # Sales Order line with a length and "Reserve Stock" on the Sales Order
    # crashed ("'NoneType' object has no attribute 'get'", demo 25 Nov).
    if min_length > max_length:
        min_length, max_length = max_length, min_length

    constraints.update({"min_length": min_length, "max_length": max_length})
    # Team feedback 7 Q2: stock outside the window only after the user
    # accepted it in the Reserve Stock dialog (madhav.api.preview_stock_reservation).
    if cint(flag_data.get("allow_outside_window")):
        constraints["allow_outside_window"] = 1
    return constraints


def _default_length_window(length_size):
    """Return (min_length, max_length) for batch filtering; never None when length_size > 0."""
    length_size = flt(length_size)
    if length_size <= 0:
        return None, None
    return length_size - 2, length_size + 2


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


def get_reservation_plan(item_code, warehouse, min_length=None, max_length=None):
    """Free batch stock for a Sales Order line, split by the length window.

    Returns ``inside`` and ``outside`` (each oldest first, rows carry ``qty``)
    with their totals. The Reserve Stock button takes ``inside`` first and,
    only when the user accepts, ``outside`` after it (team feedback 7 Q2).
    """
    free = _free_batch_qty(item_code, warehouse)
    inside, outside = _split_batches_by_window(list(free), min_length, max_length)
    for row in inside + outside:
        row.qty = free.get(row.batch_no, 0)
    return frappe._dict(
        inside=inside,
        outside=outside,
        inside_qty=sum(r.qty for r in inside),
        outside_qty=sum(r.qty for r in outside),
    )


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
    )
    if cint(constraints.get("allow_outside_window")):
        return plan.inside_qty + plan.outside_qty
    return plan.inside_qty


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
                        _("From Other Lengths")
                    )
                    if show_other
                    else ""
                ),
                rows=rows,
            )
        )

    # --- Section 2: Filtered-Out Items ---
    if filtered_out:
        # Deduplicate
        seen = set()
        unique_filtered = []
        for entry in filtered_out:
            code = entry.get("item_code")
            if code not in seen:
                seen.add(code)
                unique_filtered.append(code)

        items_str = "<br>".join(f"• {item}" for item in unique_filtered)
        parts.append(
            "<br><p><b>{title}</b></p>"
            "<p>{items}</p>"
            "<p><i>{reason}</i></p>".format(
                title=_("⚠️ Items Skipped (No Eligible Batches)"),
                items=items_str,
                reason=_(
                    "Required length is not available in stock. "
                    "Please adjust the length or check available inventory."
                ),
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
    Intercept ERPNext's auto batch picking.
    Instead of picking any available batch, pick batches whose
    average_length is within the line's length window (length ± 2 m or the
    range typed in the dialog), oldest first; then, only when the user
    accepted it, batches at other lengths, oldest first.
    """
    import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as _sabb

    constraints = _get_batch_constraints(
        self.voucher_type, self.voucher_detail_no, self.item_code ,self.from_voucher_type
    )

    # No length constraints on this item — run original unchanged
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

    # Step 2: batches inside the length window, oldest first (FIFO). Batches
    # at other lengths follow, oldest first, only when the user accepted them
    # in the Reserve Stock dialog (team feedback 7 Q2).
    all_batch_nos = [b.batch_no for b in available_batches if b.batch_no]
    inside, outside = _split_batches_by_window(
        all_batch_nos,
        min_length=constraints.get("min_length"),
        max_length=constraints.get("max_length"),
    )
    eligible_ordered = [r.batch_no for r in inside]
    if cint(constraints.get("allow_outside_window")):
        eligible_ordered += [r.batch_no for r in outside]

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

    ordered_batches = [batch_qty_map[bn] for bn in eligible_ordered if bn in batch_qty_map]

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
    items_details = list(items_details or [])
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
                has_batch_no = frappe.get_cached_value(
                    "Item", so_item.item_code, "has_batch_no"
                )

                # Length window for batch filter — never store None when length_size exists
                dialog_min_length = row.get("min_length")
                dialog_max_length = row.get("max_length")
                if dialog_min_length in (None, "", 0) or dialog_max_length in (None, "", 0):
                    default_min, default_max = _default_length_window(so_item.length_size)
                    if dialog_min_length in (None, "", 0):
                        dialog_min_length = default_min
                    if dialog_max_length in (None, "", 0):
                        dialog_max_length = default_max

                # Store in flags so auto_reserve_serial_and_batch reads it.
                # allow_outside_window: the user accepted stock at other
                # lengths in the Reserve Stock dialog (team feedback 7 Q2).
                frappe.flags.stock_reservation_item_ranges[so_item.name] = {
                    "min_length": dialog_min_length,
                    "max_length": dialog_max_length,
                    "allow_outside_window": cint(row.get("allow_outside_window")),
                }

                constraints = _get_batch_constraints(
                    "Sales Order", so_item.name, so_item.item_code, from_voucher_type
                )

                if has_batch_no:
                    plan = get_reservation_plan(
                        so_item.item_code,
                        warehouse,
                        constraints.get("min_length"),
                        constraints.get("max_length"),
                    )
                    allow_outside = cint(constraints.get("allow_outside_window"))
                    eligible_stock_qty = plan.inside_qty + (
                        plan.outside_qty if allow_outside else 0
                    )

                    # No silent widening (team feedback 7 Q2): stock at other
                    # lengths is reserved only when the user accepted it
                    # (allow_outside_window on the row). Before, a default
                    # window that missed every batch was widened to all
                    # lengths without asking.

                    # Get batch details for debugging
                    debug = _get_batch_debug_details(
                        so_item.item_code, warehouse, constraints
                    )

                    if eligible_stock_qty <= 0:
                        filtered_out_items.append(
                            {
                                "item_code": so_item.item_code,
                                "message": _(
                                    "Row #{0}: No eligible batch for Item {1}. "
                                    "Length range: {2}m – {3}m. "
                                    "Available batches: [{4}]. "
                                    "Eligible batches: [{5}]."
                                ).format(
                                    so_item.idx,
                                    frappe.bold(so_item.item_code),
                                    frappe.bold(constraints.get("min_length", "-")),
                                    frappe.bold(constraints.get("max_length", "-")),
                                    frappe.bold(
                                        ", ".join(debug.available_batches) or "None"
                                    ),
                                    frappe.bold(
                                        ", ".join(debug.eligible_batches) or "None"
                                    ),
                                ),
                            }
                        )
                        continue

                    # Log eligible batches count
                    frappe.logger("madhav.reservation").debug(
                        f"Item {so_item.item_code}: Found {len(debug.eligible_batches)} eligible batches with total qty {eligible_stock_qty}"
                    )

                    # Cap qty to what's actually available in eligible batches
                    conversion_factor = (
                        flt(row.get("conversion_factor"))
                        or flt(so_item.conversion_factor)
                        or 1
                    )
                    requested_qty = flt(row.get("qty_to_reserve"))

                    requested_qty = requested_qty * conversion_factor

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
                            "eligible_batches": len(plan.inside) + (len(plan.outside) if allow_outside else 0),
                            "total_eligible_qty": eligible_stock_qty,
                            "requested_qty": requested_qty,
                            "other_lengths_qty": (
                                max(0.0, requested_qty - plan.inside_qty)
                                if allow_outside
                                else 0.0
                            ),
                        }
                    )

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

                default_min, default_max = _default_length_window(so_item.length_size)
                if default_min is not None:
                    frappe.flags.stock_reservation_item_ranges[so_item.name] = {
                        "min_length": default_min,
                        "max_length": default_max,
                    }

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


        for row in items_details:
            row["reserve_stock"] = 1

        # Call the original function
        result = _ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS(
            sales_order=sales_order,
            items_details=items_details or None,
            from_voucher_type=from_voucher_type,
            notify=notify,
        )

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

        return result

    finally:
        frappe.flags.stock_reservation_item_ranges = {}
        frappe.flags.stock_reservation_results = []
        frappe.flags.stock_reservation_prep_items = []
        frappe.flags.stock_reservation_filtered_out = []


# ---------------------------------------------------------------------------
# Team feedback 7 Q2 (3 Dec 2026): ask before reserving other lengths
# ---------------------------------------------------------------------------

QTY_EPSILON = 0.0005


def preview_reservation_rows(sales_order, items_details):
    """What the Reserve Stock dialog would reserve, before anything is written.

    For each dialog row of a batch item with a length window: the stock inside
    the window (oldest first) and, when that does not cover the row, the
    batches at other lengths that would cover the rest (oldest first, grouped
    by length). Rows with ``needs_confirm`` are shown to the user; only after
    the user accepts does the client send ``allow_outside_window`` on them.
    """
    from madhav.madhav.utils.stock_piece_utils import (
        cap_resolved_pieces_for_batch,
        int_pieces_from_qty,
        resolve_entry_length,
        resolve_entry_section_weight,
    )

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

        min_length, max_length = row.get("min_length"), row.get("max_length")
        if min_length in (None, "", 0) or max_length in (None, "", 0):
            default_min, default_max = _default_length_window(so_item.length_size)
            if min_length in (None, "", 0):
                min_length = default_min
            if max_length in (None, "", 0):
                max_length = default_max
        if min_length is None and max_length is None:
            continue  # line without a length: ERPNext picks as before
        if min_length is not None and max_length is not None and flt(min_length) > flt(max_length):
            min_length, max_length = max_length, min_length

        warehouse = row.get("warehouse") or so_item.warehouse
        conversion_factor = (
            flt(row.get("conversion_factor")) or flt(so_item.conversion_factor) or 1
        )
        requested = flt(row.get("qty_to_reserve")) * conversion_factor

        plan = get_reservation_plan(so_item.item_code, warehouse, min_length, max_length)
        shortfall = max(0.0, requested - plan.inside_qty)

        groups, take_total, left = {}, 0.0, shortfall
        for batch in plan.outside:
            if left <= QTY_EPSILON:
                break
            take = min(flt(batch.qty), left)
            left -= take
            take_total += take
            length = flt(batch.length)
            # Bars as the reservation will stamp them (_update_sb_entries_custom_fields):
            # a batch without a length is counted at the line's length.
            piece_length = resolve_entry_length(
                {"batch_no": batch.batch_no}, batch.batch_no, so_item.name
            )
            section_weight = resolve_entry_section_weight(
                {"batch_no": batch.batch_no}, so_item.item_code, piece_length, batch.batch_no
            )
            pieces = (
                cap_resolved_pieces_for_batch(
                    int_pieces_from_qty(take, piece_length, section_weight), batch.batch_no
                )
                if piece_length and section_weight
                else 0
            )
            key = (round(length, 2), (batch.assorted_length or "").strip())
            g = groups.setdefault(
                key,
                frappe._dict(
                    length=key[0], assorted_length=key[1] or None, qty=0.0, pieces=0, batches=[]
                ),
            )
            g.qty += take
            g.pieces += cint(pieces)
            g.batches.append(batch.batch_no)

        for g in groups.values():
            g.qty = flt(g.qty, 3)

        out.append(
            frappe._dict(
                sales_order_item=so_item.name,
                idx=so_item.idx,
                item_code=so_item.item_code,
                warehouse=warehouse,
                length_size=flt(so_item.length_size),
                min_length=flt(min_length) if min_length is not None else None,
                max_length=flt(max_length) if max_length is not None else None,
                stock_uom=so_item.stock_uom,
                requested_qty=flt(requested, 3),
                inside_qty=flt(min(plan.inside_qty, requested), 3),
                shortfall=flt(shortfall, 3),
                outside_available_qty=flt(plan.outside_qty, 3),
                outside_qty=flt(take_total, 3),
                outside_lengths=list(groups.values()),
                needs_confirm=1 if shortfall > QTY_EPSILON and take_total > QTY_EPSILON else 0,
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
