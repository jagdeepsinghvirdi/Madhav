import frappe
import json
from frappe.utils import flt, cint, nowtime, nowdate
from frappe import _

from madhav.madhav.utils.stock_piece_utils import (
	cap_pieces_using_sre_batches,
	cap_resolved_pieces_for_batch,
	distribute_integer_pieces,
	dn_pieces_for_invoice_change,
	int_pieces_from_qty,
	invoice_qty_tolerance_result,
	qty_from_pieces,
	resolve_entry_length,
	resolve_entry_pieces,
	resolve_entry_section_weight,
	resolve_sre_dn_length,
	sum_undelivered_pieces_from_sre_rows,
	sync_dn_item_length_from_entries,
)

DEFAULT_INVOICE_QTY_TOLERANCE_PERCENT = 3

def on_submit(doc, method=None):
    if not doc.items:
        return
    _on_submit(doc)
    # After the release above and the bar counts: weight left on a batch with
    # no bar is taken out (team answer 4.8 / sheet 7 Q8, 5 Dec 2026).
    from madhav.doc_events.leftover_weight import remove_leftover_weight

    remove_leftover_weight(doc)


def before_cancel(doc, method=None):
    """Cancel the note's leftover removal before its stock comes back."""
    from madhav.doc_events.leftover_weight import cancel_leftover_removal

    cancel_leftover_removal(doc)


def _on_submit(doc):
    release_fully_delivered_so_reservations(doc)

    keys = {
        (d.item_code, d.warehouse, d.batch_no)
        for d in doc.items
        if d.item_code and d.warehouse and d.batch_no
    }

    if not keys:
        stamp_bundle_pieces_from_rows(doc)
        sync_batch_master_qty_from_delivery(doc)
        return

    item_codes = list({k[0] for k in keys})
    warehouses = list({k[1] for k in keys})
    batch_nos = list({k[2] for k in keys})

    sre_rows = frappe.db.sql(
        """
        SELECT
            parent.item_code,
            parent.warehouse,
            child.batch_no,
            parent.reserved_qty
        FROM `tabStock Reservation Entry` parent
        JOIN `tabSerial and Batch Entry` child
            ON child.parent = parent.name
        WHERE parent.docstatus = 1
          AND parent.item_code IN %(item_codes)s
          AND parent.warehouse IN %(warehouses)s
          AND child.batch_no IN %(batch_nos)s
        """,
        {
            "item_codes": item_codes,
            "warehouses": warehouses,
            "batch_nos": batch_nos,
        },
        as_dict=True,
    )

    reserved_lookup = {}
    for r in sre_rows:
        key = (r.item_code, r.warehouse, r.batch_no)
        reserved_lookup[key] = reserved_lookup.get(key, 0) + flt(r.reserved_qty)

    # Not on a return: its Qty is negative and its Invoice Qty keeps the
    # original's, so they never match and the "Error with Qty" note showed
    # on every return with a typed Batch No (3 Dec 2026).
    is_return = cint(getattr(doc, "is_return", 0))
    for row in doc.items:
        if _no_invoice_qty_to_compare(row):
            continue
        if not is_return and row.invoice_qty != row.qty:
            frappe.msgprint(
                _(
                    "Row {0}: Invoice qty {1} is not equal to Delivery qty {2} "
                    "for Item {3}, Batch {4} in Warehouse {5}"
                ).format(
                    row.idx,
                    row.invoice_qty,
                    row.qty,
                    row.item_code,
                    row.batch_no,
                    row.warehouse,
                ),
                title="Error with Qty",
            )
        # Removed the throw block here.
        # If invoice_qty <= batch_qty, we don't cancel SRE, so qty will naturally be < reserved_qty which is valid.

    stamp_bundle_pieces_from_rows(doc)
    sync_batch_master_qty_from_delivery(doc)


def _no_invoice_qty_to_compare(row):
    """A row typed by hand (no Sales Order, no Sales Invoice) with no Invoice Qty
    and Deliver as Qty off: nothing to compare Qty with.

    Trading goods are delivered this way from "Delivery Note first" (21 Dec
    2026). Their batch is typed, or filled by ERPNext on Save when one batch
    holds the Qty, and every such note showed "Invoice qty 0.0 is not equal to
    Delivery qty" after a good Submit. Rows from an order or an invoice keep
    the message as before.
    """
    return not (
        flt(row.get("invoice_qty"))
        or cint(row.get("custom_deliver_as_qty"))
        or row.get("against_sales_order")
        or row.get("so_detail")
        or row.get("against_sales_invoice")
        or row.get("si_detail")
    )


def stamp_bundle_pieces_from_rows(doc):
    from madhav.madhav.utils.stock_piece_utils import distribute_integer_pieces

    for row in doc.items:
        if not row.serial_and_batch_bundle:
            continue

        row_pieces = cint(flt(row.get("pieces")))
        if row_pieces <= 0:
            continue

        entries = frappe.get_all(
            "Serial and Batch Entry",
            filters={
                "parent": row.serial_and_batch_bundle,
                "parenttype": "Serial and Batch Bundle",
            },
            fields=["name", "batch_no", "qty", "pieces"],
            order_by="idx asc",
        )
        entries = [e for e in entries if e.batch_no]
        if not entries:
            continue

        if any(cint(flt(e.pieces)) > 0 for e in entries):
            continue

        allocation = distribute_integer_pieces(
            row_pieces, [abs(flt(e.qty)) for e in entries]
        )
        for entry, pieces in zip(entries, allocation):
            frappe.db.set_value(
                "Serial and Batch Entry", entry.name, "pieces", pieces,
                update_modified=False,
            )


from frappe.utils import flt, get_datetime, add_to_date, nowtime


def before_insert(self, method):
    fix_group_cost_center(self)
    populate_missing_batch_bundle(self)
    # Qty stays the reserved weight (previous flow restored, client Nov 2026).
    # The Pcs × Length × SW formula now only fills the SW Qty column.
    change_qty_serial_and_batch(self)
    populate_missing_batch_bundle_from_si(self)
    set_dn_sw_qty(self)

def before_validate(self, method):
    """
    Align each SO-linked DN row's warehouse with reserved stock before
    core validate_against_stock_reservation_entries runs.

    Two mapper paths can stamp the Sales Order Item's *nominal* warehouse
    (e.g. Finished Goods) even when stock was reserved in For Mill (EXTRA):
      1. Core set_missing_values between before_insert and validate
      2. Bundle created against the SO warehouse while SRE sits elsewhere

    Sync order (first match wins), and only when the current warehouse is
    missing or not in the reserved-warehouse list — never rewrite a row
    that is already on a valid reserved warehouse (preserves existing flow).

    Note: ``super().validate()`` can still rewrite warehouses after this
    hook. The DeliveryNote monkey-patch re-runs the same sync immediately
    before ``validate_against_stock_reservation_entries`` so multi-SRE /
    Mill-EXTRA flows stay aligned.
    """
    # Re-run on every save (not only insert): Create DN / Duplicate leftovers
    # can carry a FIFO batch_no that is not the reserved batch; clear +
    # rebuild from SRE and stamp custom_sre so WH pin survives validate.
    # Trading rows (no order): a Batch No ERPNext filled for Qty 1 is cleared when the batch
    # holds less than the row's Qty, so Submit takes the oldest batches (team feedback 14).
    clear_short_batch_on_rows_without_order(self)
    populate_missing_batch_bundle(self)
    scale_return_row_pieces(self)
    # Previous flow restored (client Nov 2026): Qty is not rebuilt from
    # Pcs × Length × SW, and change_qty_serial_and_batch runs on insert only
    # (reserved weight). The formula value is shown in SW Qty instead.
    _sync_dn_item_warehouse_to_reservation(self)
    # Saved draft: a changed row Qty resizes its draft bundle (team, 14 Nov 2026).
    sync_draft_bundles_to_row_qty(self)
    set_dn_sw_qty(self)
    # Display only: reserved batch's Assorted Length on blank rows.
    _fill_dn_assorted_length_from_reservations(self)


def clear_short_batch_on_rows_without_order(doc):
    """On a draft Delivery Note row with no Sales Order or invoice behind it, a Batch No that holds
    less than the row's Qty is cleared, with a message. ERPNext fills Batch No when the item is
    picked (for Qty 1) and keeps it when the Qty is raised, so Submit then failed with
    'negative stock' on that batch; with Batch No empty ERPNext takes the oldest batches."""
    if doc.docstatus != 0 or doc.get("is_return"):
        return
    from erpnext.stock.doctype.batch.batch import get_batch_qty

    cleared = []
    for d in doc.get("items") or []:
        if (
            not d.get("batch_no")
            or not d.get("warehouse")
            or d.get("serial_and_batch_bundle")
            or d.get("against_sales_order")
            or d.get("so_detail")
            or d.get("against_sales_invoice")
        ):
            continue
        need = flt(d.get("stock_qty")) or flt(d.get("qty")) * (flt(d.get("conversion_factor")) or 1)
        have = flt(get_batch_qty(batch_no=d.batch_no, warehouse=d.warehouse))
        if have + 1e-6 < need:
            cleared.append(_("Row {0}: batch {1} holds only {2} of {3}.").format(d.idx, d.batch_no, flt(have, 3), flt(need, 3)))
            d.batch_no = None
    if cleared:
        frappe.msgprint(
            "<br>".join(cleared) + "<br>" + _("Batch No was cleared on these rows: on Submit the oldest batches are taken."),
            title=_("Batch cleared"),
            indicator="orange",
        )


def return_row_pieces(original_pieces, original_qty, return_qty):
    """Pieces coming back on a (partial) return, in proportion to the qty."""
    original_qty = abs(flt(original_qty))
    if original_qty <= 0 or cint(original_pieces) <= 0:
        return 0
    share = min(abs(flt(return_qty)) / original_qty, 1)
    return max(1 if share > 0 else 0, int(round(cint(original_pieces) * share)))


def scale_return_row_pieces(doc):
    """Prepare return rows against the original Delivery Note.

    - The original row delivered through a Serial and Batch Bundle but also
      carries use_serial_batch_fields = 1, which the return copies. ERPNext
      only builds a return's (Inward) bundle from the original for rows with
      that flag off, so with it on the return got a brand-new batch and
      failed ("Batch ... is not present in the original Delivery Note").
      Clear it on rows that point at a bundled original row.
    - The row copies the original Pieces; scale it to the qty returned,
      unless the user typed a different count.
    """
    if not cint(getattr(doc, "is_return", 0)):
        return
    for row in doc.get("items") or []:
        if not getattr(row, "dn_detail", None):
            continue
        original = frappe.db.get_value(
            "Delivery Note Item", row.dn_detail, ["pieces", "qty", "serial_and_batch_bundle"], as_dict=True
        )
        if not original:
            continue
        if (
            original.serial_and_batch_bundle
            and not getattr(row, "serial_and_batch_bundle", None)
            and not getattr(row, "batch_no", None)
            and cint(getattr(row, "use_serial_batch_fields", 0))
        ):
            row.use_serial_batch_fields = 0
        if cint(original.pieces) <= 0:
            continue
        current = cint(flt(getattr(row, "pieces", 0)))
        if current and current != cint(original.pieces):
            continue
        row.pieces = return_row_pieces(original.pieces, original.qty, row.qty)


def _custom_sre_name(row):
    """DN Item.custom_sre when present (Get Items / multi-SRE mapping)."""
    if hasattr(row, "get"):
        name = row.get("custom_sre")
        if name:
            return name
    return getattr(row, "custom_sre", None)


def _warehouse_from_custom_sre(row):
    """Warehouse from the DN row's linked SRE, including Cancelled.

    ``before_submit`` cancels SREs used for Deliver-as-Qty overage before
    ``create_stock_reconciliation`` re-validates the DN. After that cancel,
    active reserved warehouses for the SO line may only list a *sibling*
    SRE (same item, other warehouse — FG vs For Mill EXTRA). Ignoring a
    cancelled ``custom_sre`` then flips the row/bundle onto the sibling WH
    and posts negative stock. The linked SRE warehouse stays authoritative
    for this row even when status is Cancelled.
    """
    explicit_sre = _custom_sre_name(row)
    if not explicit_sre:
        return None

    sre_vals = frappe.db.get_value(
        "Stock Reservation Entry",
        explicit_sre,
        [
            "warehouse",
            "docstatus",
            "status",
            "voucher_no",
            "voucher_detail_no",
        ],
        as_dict=True,
    )
    if not sre_vals or not sre_vals.warehouse:
        return None
    if cint(sre_vals.docstatus) not in (1, 2):
        return None
    if sre_vals.status == "Delivered":
        return None
    if row.against_sales_order and sre_vals.voucher_no != row.against_sales_order:
        return None
    if row.so_detail and sre_vals.voucher_detail_no != row.so_detail:
        return None
    return sre_vals.warehouse


def _sync_dn_item_warehouse_to_reservation(doc):
    from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
        get_sre_reserved_warehouses_for_voucher,
    )

    # A return (credit) is inward: ERPNext builds its bundle from the original
    # Delivery Note on submit and leaves reservations alone. Building one from
    # the Sales Order reservation made an Outward bundle the return could not
    # submit with (team, 14 Nov 2026).
    if cint(getattr(doc, "is_return", 0)):
        return

    for row in doc.get("items") or []:
        if not row.against_sales_order or not row.so_detail:
            continue

        reserved_warehouses = get_sre_reserved_warehouses_for_voucher(
            "Sales Order", row.against_sales_order, row.so_detail
        )
        reserved_set = set(reserved_warehouses or [])
        target_wh = None

        # 1) Explicit SRE on the DN row — authoritative for this SO line
        #    (multi-WH same item: FG + For Mill EXTRA), including Cancelled
        #    SREs after Deliver-as-Qty overage cancel in before_submit.
        target_wh = _warehouse_from_custom_sre(row)

        # No active reservation and no usable custom_sre — leave alone.
        if not reserved_warehouses and not target_wh:
            continue

        # 2) Batch matched on an SRE sb_entries row for this SO line
        #    (before bundle — bundle may still carry the SO nominal WH)
        batch_no = row.batch_no
        if not target_wh and not batch_no and row.serial_and_batch_bundle:
            batch_no = frappe.db.get_value(
                "Serial and Batch Entry",
                {
                    "parent": row.serial_and_batch_bundle,
                    "parenttype": "Serial and Batch Bundle",
                },
                "batch_no",
                order_by="idx asc",
            )
        if not target_wh and batch_no and reserved_set:
            batch_wh = _sre_warehouse_for_batch(
                row.against_sales_order, row.so_detail, batch_no
            )
            if batch_wh and batch_wh in reserved_set:
                target_wh = batch_wh

        # 3) Serial and Batch Bundle warehouse (when it is a reserved WH)
        if not target_wh and row.serial_and_batch_bundle and reserved_set:
            bundle_wh = frappe.db.get_value(
                "Serial and Batch Bundle",
                row.serial_and_batch_bundle,
                "warehouse",
            )
            if bundle_wh and bundle_wh in reserved_set:
                target_wh = bundle_wh

        # Specific match (custom_sre / batch / reserved bundle) always wins —
        # even when the row already sits on *another* reserved warehouse
        # (e.g. SO nominal Finished Goods while this batch is on Mill EXTRA).
        if target_wh:
            if row.warehouse != target_wh:
                row.warehouse = target_wh
                if row.serial_and_batch_bundle:
                    _align_bundle_warehouse(row.serial_and_batch_bundle, target_wh)
            continue

        if not reserved_warehouses:
            continue

        # No specific match: only rewrite when current WH is missing / not
        # reserved — preserves dual-warehouse flows that already pick a
        # valid reserved warehouse (2 SREs / 2 stock entries, same item).
        if row.warehouse and row.warehouse in reserved_set:
            continue

        # Row already carries a concrete batch / bundle. Do not fall through
        # to reserved_warehouses[0] — after a Mill EXTRA SRE is cancelled,
        # only FG siblings remain reserved and this would restamp Mill stock
        # onto Finished Goods (then merge duplicate FG batches).
        if row.batch_no or row.serial_and_batch_bundle:
            continue

        # Multiple reserved WHs and no specific match: do not pick [0]
        # (would swap FG ↔ Mill EXTRA for the same item). Stale custom_sre
        # on a single reserved WH still falls through below.
        if len(reserved_warehouses) > 1:
            continue

        target_wh = reserved_warehouses[0]
        if not target_wh or row.warehouse == target_wh:
            continue

        row.warehouse = target_wh
        if row.serial_and_batch_bundle:
            _align_bundle_warehouse(row.serial_and_batch_bundle, target_wh)


def _align_bundle_warehouse(bundle_name, warehouse):
    if not bundle_name or not warehouse:
        return
    bundle_wh = frappe.db.get_value(
        "Serial and Batch Bundle", bundle_name, "warehouse"
    )
    if bundle_wh == warehouse:
        return
    frappe.db.set_value(
        "Serial and Batch Bundle",
        bundle_name,
        "warehouse",
        warehouse,
        update_modified=False,
    )
    frappe.db.sql(
        """
        UPDATE `tabSerial and Batch Entry`
        SET warehouse = %s
        WHERE parent = %s AND parenttype = 'Serial and Batch Bundle'
          AND IFNULL(warehouse, '') != %s
        """,
        (warehouse, bundle_name, warehouse),
    )


def _sre_warehouse_for_batch(sales_order, so_detail, batch_no):
    """Warehouse of the active SRE that still holds this batch for the SO line."""
    if not batch_no:
        return None
    rows = frappe.db.sql(
        """
        SELECT sre.warehouse
        FROM `tabStock Reservation Entry` sre
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sre.name
            AND sbe.parenttype = 'Stock Reservation Entry'
        WHERE sre.docstatus = 1
          AND sre.voucher_type = 'Sales Order'
          AND sre.voucher_no = %s
          AND sre.voucher_detail_no = %s
          AND sre.status NOT IN ('Delivered', 'Cancelled')
          AND sbe.batch_no = %s
          AND (IFNULL(sbe.qty, 0) - IFNULL(sbe.delivered_qty, 0)) > 0
        ORDER BY sre.creation
        """,
        (sales_order, so_detail, batch_no),
    )
    # Team feedback 7, Q5: part of a batch can be accepted (reserved in
    # Finished Goods) while the rest waits in QC for the same line. Deliver
    # the accepted part.
    from madhav.madhav.utils.qc_line import qc_warehouses

    qc = qc_warehouses()
    accepted = [r[0] for r in rows if r[0] not in qc]
    return accepted[0] if accepted else (rows[0][0] if rows else None)


def _batch_available_pieces_for_row(row, batch_no=None):
    """Live piece balance for a DN row's batch; Batch.pieces as legacy fallback."""
    batch_no = batch_no or getattr(row, "batch_no", None)
    if not batch_no:
        return 0
    available = 0.0
    has_live = False
    if row.item_code and row.warehouse:
        # Prefer Piece Stock Ledger. Fall back to Batch.pieces only when the
        # ledger has never tracked this batch — not when live balance is 0.
        has_live = bool(
            frappe.db.sql(
                """
                SELECT 1 FROM `tabPiece Stock Ledger Entry` psle
                WHERE psle.is_cancelled = 0
                  AND (
                    psle.batch_no = %(batch_no)s
                    OR (
                        IFNULL(psle.batch_no, '') = ''
                        AND psle.serial_and_batch_bundle IS NOT NULL
                        AND EXISTS (
                            SELECT 1 FROM `tabSerial and Batch Entry` sbe
                            WHERE sbe.parent = psle.serial_and_batch_bundle
                              AND sbe.batch_no = %(batch_no)s
                        )
                    )
                  )
                LIMIT 1
                """,
                {"batch_no": batch_no},
            )
        )
        available = get_batch_available_pieces(
            row.item_code, row.warehouse, batch_no
        )
    if not has_live:
        available = flt(frappe.db.get_value("Batch", batch_no, "pieces") or 0)
    return flt(available)


def _cap_dn_row_pieces_to_available(doc):
    """Clamp Deliver-as-Qty DN row pieces to what the batch physically holds.

    Deliver-as-Qty derives pieces from invoice_qty via int_pieces_from_qty
    (rounds up). Qty shortfall can be topped by Stock Reconciliation, but
    pieces cannot — so a row asking for 8 from a 4-piece batch must be
    capped before ``_validate_piece_availability`` runs.

    Only Deliver-as-Qty rows are capped so normal reserved / SABB flows
    keep their explicit piece selection and fail loudly if over-picked.
    Multiple DaQ rows on the same batch share one availability budget.
    """
    remaining = {}
    for row in (doc.get("items") if hasattr(doc, "get") else None) or getattr(doc, "items", None) or []:
        if not cint(getattr(row, "custom_deliver_as_qty", 0)):
            continue
        demands = _row_piece_demands(row)
        if len(demands) != 1:
            continue
        batch_no, requested = next(iter(demands.items()))
        if not batch_no or not requested:
            continue
        key = (batch_no, row.warehouse or "")
        if key not in remaining:
            remaining[key] = _batch_available_pieces_for_row(row, batch_no)
        avail = remaining[key]
        requested = flt(requested)
        if requested > avail + 0.0001:
            row.pieces = cint(avail) if avail > 0 else 0
        remaining[key] = max(avail - flt(row.pieces), 0)


def _dn_row_batch_nos(row):
    """Batches this DN row actually ships."""
    batches = set()
    if row.batch_no:
        batches.add(row.batch_no)
    if row.serial_and_batch_bundle:
        batches.update(
            frappe.get_all(
                "Serial and Batch Entry",
                filters={
                    "parent": row.serial_and_batch_bundle,
                    "parenttype": "Serial and Batch Bundle",
                },
                pluck="batch_no",
            )
        )
    batches.discard(None)
    return batches


def _row_piece_demands(row):
    """Map batch_no → integer pieces demanded by one Delivery Note Item row."""
    pieces = cint(flt(getattr(row, "pieces", 0) or 0))
    if pieces <= 0:
        return {}

    batch_no = getattr(row, "batch_no", None)
    if batch_no:
        return {batch_no: pieces}

    bundle = getattr(row, "serial_and_batch_bundle", None)
    if not bundle:
        return {}

    batches = _dn_row_batch_nos(row)
    if len(batches) == 1:
        return {next(iter(batches)): pieces}

    entries = frappe.get_all(
        "Serial and Batch Entry",
        filters={"parent": bundle, "parenttype": "Serial and Batch Bundle"},
        fields=["batch_no", "pieces"],
    )
    out = {}
    for entry in entries:
        if not entry.batch_no:
            continue
        entry_pieces = cint(flt(entry.pieces))
        if entry_pieces > 0:
            out[entry.batch_no] = out.get(entry.batch_no, 0) + entry_pieces
    return out


def _piece_pool_key(row, batch_no):
    return (batch_no, row.warehouse or "", row.item_code or "")


def _validate_piece_availability(doc):
    """
    Pieces requested against a batch must never exceed the batch's
    actual available pieces - unlike qty (which auto-corrects via
    Stock Reconciliation on shortfall), an over-piece selection is
    always a hard error, since pieces are discrete physical units that
    can't be partially topped up the way weight/qty can.

    Availability prefers the Piece Stock Ledger (warehouse-aware); Batch
    master pieces are the fallback for batches that predate PSLE.
    """
    remaining = {}
    for row in doc.items or []:
        for batch_no, need in _row_piece_demands(row).items():
            key = _piece_pool_key(row, batch_no)
            if key not in remaining:
                remaining[key] = _batch_available_pieces_for_row(row, batch_no)
            left = flt(remaining[key])
            if need > left + 0.0001:
                frappe.throw(
                    _(
                        "Row #{0}: Length/Pieces ({1}) exceed available pieces ({2}) for Batch {3}."
                    ).format(row.idx, int(need), int(left), frappe.bold(batch_no))
                )
            remaining[key] = left - need


@frappe.whitelist()
def get_max_pieces_for_dn_item(items, row_name, is_return=0):
    """Max Length/Pieces allowed on one row after other rows on this DN.

    None (no limit) on a return: its pieces come back in, so the batch's
    pieces in the return warehouse (usually none yet) are no limit. Checking
    them refused a return with a typed Batch No ("has 0 pieces", team
    feedback 7 demo check, 3 Dec 2026). before_submit skips returns too.
    """
    if cint(is_return):
        return None
    if isinstance(items, str):
        items = json.loads(items)

    rows = [frappe._dict(d) for d in (items or [])]
    target = next((r for r in rows if r.name == row_name), None)
    if not target or not target.item_code:
        return None

    batch_no = target.batch_no
    if not batch_no and target.serial_and_batch_bundle:
        batches = _dn_row_batch_nos(target)
        if len(batches) == 1:
            batch_no = next(iter(batches))
    if not batch_no:
        return None

    avail = _batch_available_pieces_for_row(target, batch_no)
    used = 0
    pool = _piece_pool_key(target, batch_no)
    for row in rows:
        if row.name == row_name:
            continue
        for other_batch, pieces in _row_piece_demands(row).items():
            if _piece_pool_key(row, other_batch) == pool:
                used += pieces

    return max(0, cint(avail - used))

def fix_group_cost_center(self):
    """
    Delivery Notes made via the standard "Create > Delivery Note" button
    run core ERPNext's get_mapped_doc + set_missing_values(), which can
    overwrite a row's cost_center with the company's group/root cost
    center even when the source Sales Order Item already had a valid
    leaf-level cost center set. ERPNext refuses to submit against a group
    cost center ("... is a group cost center and group cost centers
    cannot be used in transactions"), so this silently blocks submit
    despite the correct value being available one hop away on the SO.

    Re-sync from the SO Item whenever the DN row ended up on a group
    cost center (or with none at all) but the SO row has a valid leaf
    cost center to fall back to.
    """
    for item in self.items:
        if not item.so_detail:
            continue

        current = item.get("cost_center")
        if current and not frappe.db.get_value("Cost Center", current, "is_group"):
            # Already a valid leaf cost center — leave it alone.
            continue

        so_cost_center = frappe.db.get_value("Sales Order Item", item.so_detail, "cost_center")
        if not so_cost_center:
            continue

        if frappe.db.get_value("Cost Center", so_cost_center, "is_group"):
            # SO row itself only has a group center — nothing safe to copy.
            continue

        item.cost_center = so_cost_center

def populate_missing_batch_bundle_from_si(self):
    """
    Delivery Notes made via the standard "Make > Delivery Note" button on a
    Sales Invoice land here with item_code/qty/rate/si_detail/
    against_sales_invoice set, but batch_no and warehouse are not
    guaranteed to have been copied from the source Sales Invoice Item.
    Without batch_no/warehouse on the row, get_available_qty_for_item()
    has nothing to fall back on for SI-originated Deliver-as-Qty rows —
    there is no Stock Reservation Entry for a plain Sales Invoice, and no
    Serial and Batch Bundle exists yet at before_submit time (core only
    builds one during its own on_submit stock ledger step) — so
    difference_qty always came back as the full invoice_qty (a false
    shortfall on every row, every time).

    Copy batch_no/warehouse (and length/pieces/section_weight, where the
    columns exist) straight from the Sales Invoice Item here, matching
    what was already selected at invoicing time, so the SLE fallback in
    get_available_qty_for_item has real data to work with.

    A Sales Invoice Item does not always carry its batch in batch_no —
    when the invoice was raised through a Serial and Batch Bundle the
    field is blank and the batches live inside the bundle instead. Those
    rows are resolved through the bundle rather than skipped, otherwise
    they arrive at before_submit batchless and every unit of the invoice
    qty reads as a shortfall.
    """
    # A return (credit) is inward: ERPNext builds its bundle from the original
    # Delivery Note on submit and leaves reservations alone. Building one from
    # the Sales Order reservation made an Outward bundle the return could not
    # submit with (team, 14 Nov 2026).
    if cint(getattr(self, "is_return", 0)):
        return

    for item in self.items:
        if not item.against_sales_invoice or not item.si_detail:
            continue
        if item.serial_and_batch_bundle or item.batch_no:
            continue
        if not frappe.db.exists("Sales Invoice Item", item.si_detail):
            continue

        si_fields = ["batch_no", "warehouse"]
        for optional in (
            "serial_and_batch_bundle",
            "length",
            "section_weight",
            "pieces",
            "average_length",
        ):
            if frappe.db.has_column("Sales Invoice Item", optional):
                si_fields.append(optional)

        si_item = frappe.db.get_value(
            "Sales Invoice Item", item.si_detail, si_fields, as_dict=True
        )
        if not si_item:
            continue

        if si_item.get("batch_no"):
            item.batch_no = si_item.batch_no
            if hasattr(item, "use_serial_batch_fields"):
                item.use_serial_batch_fields = 1
        elif not _resolve_batches_from_si_bundle(
            item, si_item.get("serial_and_batch_bundle"), si_item.get("warehouse")
        ):
            continue

        if si_item.get("warehouse"):
            item.warehouse = si_item.warehouse

        if si_item.get("length") and hasattr(item, "length") and not flt(item.get("length")):
            item.length = si_item.length
        if si_item.get("section_weight") and hasattr(item, "section_weight") and not flt(item.get("section_weight")):
            item.section_weight = si_item.section_weight
        if si_item.get("pieces") and hasattr(item, "pieces") and not flt(item.get("pieces")):
            item.pieces = si_item.pieces
        # SI's "average_length" maps to DN Item's "length_size" field
        # (same concept, different fieldname).
        if si_item.get("average_length") and hasattr(item, "length_size") and not flt(item.get("length_size")):
            item.length_size = si_item.average_length

def _resolve_batches_from_si_bundle(item, si_bundle, si_warehouse):
    """Carry the batches of a Sales Invoice Item's Serial and Batch Bundle
    onto the Delivery Note row, for invoices raised without batch_no set.

    A single batch is copied to batch_no (the shape core ERPNext expects
    alongside use_serial_batch_fields); several batches get their own
    outward DN bundle, since one row cannot name more than one batch.

    Returns whether any batch could be resolved — a False result leaves
    the row batchless on purpose so before_submit can ask for a batch
    rather than silently reconciling stock.
    """
    if not si_bundle:
        return False

    entries = frappe.get_all(
        "Serial and Batch Entry",
        filters={"parent": si_bundle, "parenttype": "Serial and Batch Bundle"},
        fields=["batch_no", "qty", "pieces", "length", "section_weight"],
        order_by="idx",
    )
    entries = [e for e in entries if e.batch_no]
    if not entries:
        return False

    warehouse = (
        item.warehouse
        or si_warehouse
        or frappe.db.get_value("Serial and Batch Bundle", si_bundle, "warehouse")
    )

    if len(entries) == 1:
        item.batch_no = entries[0].batch_no
        if hasattr(item, "use_serial_batch_fields"):
            item.use_serial_batch_fields = 1
    else:
        bundle = frappe.new_doc("Serial and Batch Bundle")
        bundle.item_code = item.item_code
        bundle.warehouse = warehouse
        bundle.voucher_type = "Delivery Note"
        bundle.type_of_transaction = "Outward"

        for entry in entries:
            bundle.append(
                "entries",
                {
                    "batch_no": entry.batch_no,
                    "qty": -abs(flt(entry.qty)),
                    "warehouse": warehouse,
                    "pieces": flt(entry.pieces),
                    "length": flt(entry.length),
                    "section_weight": flt(entry.section_weight),
                },
            )

        bundle.total_qty = -sum(abs(flt(e.qty)) for e in entries)
        bundle.flags.ignore_permissions = True
        bundle.insert(ignore_permissions=True)
        item.serial_and_batch_bundle = bundle.name

    if warehouse and not item.warehouse:
        item.warehouse = warehouse

    return True


def populate_missing_batch_bundle(self):
    """
    Delivery Notes made via the standard "Create > Delivery Note" button
    (core get_mapped_doc) never run our SRE/batch-bundle logic — that only
    happens in make_delivery_note_custom (the "Get Items From > Sales
    Order" dialog). Rows can end up with neither batch_no nor
    serial_and_batch_bundle set, even though the SO has active,
    batch-tracked Stock Reservation Entries backing the row.

    Attach the correct Serial and Batch Bundle here so both creation paths
    converge on the same data shape before any invoice_qty /
    reconciliation logic runs.

    Reservations for a single SO line can be spread across multiple SREs,
    and those SREs can legitimately sit in DIFFERENT warehouses. A single
    DN Item row can only reference one warehouse/bundle, so:
      - SREs are grouped by warehouse first.
      - The warehouse holding the most reserved qty becomes this row's
        bundle/warehouse.
      - Any remaining warehouses get their own additional DN Item rows,
        rather than being silently merged into the primary bundle (which
        previously caused over-counted / warehouse-inconsistent bundles).

    Also: a FIFO / Duplicate-filled ``batch_no`` that is NOT on any active
    SRE for this SO line is cleared and rebuilt from reservation, and
    ``custom_sre`` is stamped so Mill EXTRA vs FG warehouse pin survives
    ``set_missing_values``.
    """
    # A return (credit) is inward: ERPNext builds its bundle from the original
    # Delivery Note on submit and leaves reservations alone. Building one from
    # the Sales Order reservation made an Outward bundle the return could not
    # submit with (team, 14 Nov 2026).
    if cint(getattr(self, "is_return", 0)):
        return

    meta_has_sre = frappe.get_meta("Delivery Note Item").has_field("custom_sre")

    for item in self.items:
        if not item.against_sales_order or not item.so_detail:
            continue

        # FIFO / Duplicate often leaves a batch that is not the reserved one.
        # Clear it only when THIS warehouse still has an active reservation to
        # rebuild from — otherwise keep the physical batch (e.g. Mill EXTRA
        # after a BWRT SRE was cancelled for Deliver-as-Qty overage).
        if (
            item.batch_no
            and not item.serial_and_batch_bundle
            and not _batch_is_reserved_for_so_line(
                item.against_sales_order, item.so_detail, item.batch_no
            )
            and _so_line_has_active_batch_sre_in_warehouse(
                item.against_sales_order, item.so_detail, item.warehouse
            )
        ):
            item.batch_no = None

        if item.serial_and_batch_bundle or item.batch_no:
            if meta_has_sre and not _custom_sre_name(item) and item.batch_no:
                _stamp_custom_sre_from_batch(item)
            continue

        sre_list = frappe.get_all(
            "Stock Reservation Entry",
            filters={
                "voucher_type": "Sales Order",
                "voucher_no": item.against_sales_order,
                "voucher_detail_no": item.so_detail,
                "docstatus": 1,
            },
            fields=[
                "name",
                "reservation_based_on",
                "item_code",
                "warehouse",
                "has_serial_no",
                "has_batch_no",
                "voucher_detail_no",
            ],
        )

        batch_sres = [s for s in sre_list if s.reservation_based_on == "Serial and Batch"]
        if not batch_sres:
            continue

        # Row already pinned to a warehouse (multi-WH same SO line): only
        # rebuild from that warehouse. Pulling every SRE onto this row
        # merged sibling FG reservations (same batch twice) and wiped Mill.
        warehouse_scoped = False
        if item.warehouse:
            scoped = [s for s in batch_sres if s.warehouse == item.warehouse]
            if scoped:
                batch_sres = scoped
                warehouse_scoped = True

        by_warehouse = {}
        for sre in batch_sres:
            by_warehouse.setdefault(sre.warehouse, []).append(sre)

        ordered = sorted(
            by_warehouse.items(),
            key=lambda kv: _total_sre_reserved_qty(kv[1]),
            reverse=True,
        )
        primary_warehouse, primary_sres = ordered[0]

        if len(primary_sres) == 1:
            bundle_name = get_ssb_bundle_for_voucher_from_sre(primary_sres[0])
        else:
            bundle_name = _build_merged_batch_bundle(item, primary_sres, primary_warehouse)

        if bundle_name:
            item.serial_and_batch_bundle = bundle_name
            item.warehouse = primary_warehouse
            if meta_has_sre and len(primary_sres) == 1:
                item.custom_sre = primary_sres[0].name

        if warehouse_scoped:
            continue

        for other_warehouse, other_sres in ordered[1:]:
            _append_dn_row_for_other_warehouse(self, item, other_warehouse, other_sres)


def _so_line_has_active_batch_sre_in_warehouse(sales_order, so_detail, warehouse):
    """True when this SO line still has an active Serial/Batch SRE in warehouse."""
    if not sales_order or not so_detail or not warehouse:
        return False
    return bool(
        frappe.db.sql(
            """
            SELECT 1
            FROM `tabStock Reservation Entry` sre
            WHERE sre.docstatus = 1
              AND sre.voucher_type = 'Sales Order'
              AND sre.voucher_no = %s
              AND sre.voucher_detail_no = %s
              AND sre.warehouse = %s
              AND sre.reservation_based_on = 'Serial and Batch'
              AND sre.status NOT IN ('Delivered', 'Cancelled')
            LIMIT 1
            """,
            (sales_order, so_detail, warehouse),
        )
    )


def _batch_is_reserved_for_so_line(sales_order, so_detail, batch_no):
    """True when an active SRE for this SO line still holds this batch."""
    if not sales_order or not so_detail or not batch_no:
        return False
    return bool(
        frappe.db.sql(
            """
            SELECT 1
            FROM `tabStock Reservation Entry` sre
            INNER JOIN `tabSerial and Batch Entry` sbe
                ON sbe.parent = sre.name
                AND sbe.parenttype = 'Stock Reservation Entry'
            WHERE sre.docstatus = 1
              AND sre.voucher_type = 'Sales Order'
              AND sre.voucher_no = %s
              AND sre.voucher_detail_no = %s
              AND sre.status NOT IN ('Delivered', 'Cancelled')
              AND sbe.batch_no = %s
              AND (IFNULL(sbe.qty, 0) - IFNULL(sbe.delivered_qty, 0)) > 0
            LIMIT 1
            """,
            (sales_order, so_detail, batch_no),
        )
    )


def _stamp_custom_sre_from_batch(item):
    """Pin custom_sre from an *active* SRE that holds this row's batch.

    Never stamp a Cancelled SRE here — Link fields reject cancelled
    documents on save (``Cannot link cancelled document``). Warehouse
    allowance for cancelled Mill EXTRA SREs is handled separately in
    ``_allowed_warehouses_for_dn_item`` via batch lookup.
    """
    if not item.batch_no or not item.against_sales_order or not item.so_detail:
        return

    active = frappe.db.sql(
        """
        SELECT sre.name
        FROM `tabStock Reservation Entry` sre
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sre.name
            AND sbe.parenttype = 'Stock Reservation Entry'
        WHERE sre.docstatus = 1
          AND sre.voucher_type = 'Sales Order'
          AND sre.voucher_no = %s
          AND sre.voucher_detail_no = %s
          AND sre.status NOT IN ('Delivered', 'Cancelled')
          AND sbe.batch_no = %s
          AND (IFNULL(sbe.qty, 0) - IFNULL(sbe.delivered_qty, 0)) > 0
        ORDER BY sre.creation
        LIMIT 1
        """,
        (item.against_sales_order, item.so_detail, item.batch_no),
    )
    if active:
        item.custom_sre = active[0][0]


def _sre_warehouse_for_batch_including_cancelled(sales_order, so_detail, batch_no):
    """Warehouse of an SRE (active or Cancelled) that held this batch on the SO line.

    Deliver-as-Qty overage cancels the Mill EXTRA SRE before submit finishes.
    Active reserved warehouses then only list Finished Goods siblings, but the
    DN row still ships the Mill batch. Validation must allow that warehouse
    without writing a cancelled name into ``custom_sre`` (Link rejects it).
    """
    if not sales_order or not so_detail or not batch_no:
        return None
    rows = frappe.db.sql(
        """
        SELECT sre.warehouse
        FROM `tabStock Reservation Entry` sre
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sre.name
            AND sbe.parenttype = 'Stock Reservation Entry'
        WHERE sre.voucher_type = 'Sales Order'
          AND sre.voucher_no = %s
          AND sre.voucher_detail_no = %s
          AND sbe.batch_no = %s
          AND sre.docstatus IN (1, 2)
          AND IFNULL(sre.status, '') != 'Delivered'
        ORDER BY sre.docstatus ASC, sre.modified DESC
        LIMIT 1
        """,
        (sales_order, so_detail, batch_no),
    )
    return rows[0][0] if rows else None


def _total_sre_reserved_qty(sre_rows):
    """Sum of undelivered reserved qty across a list of SREs (used to pick
    the primary warehouse when a single SO line's reservations span more
    than one warehouse)."""
    total = 0
    for sre in sre_rows:
        rows = frappe.get_all(
            "Serial and Batch Entry",
            filters={"parent": sre.name, "parenttype": "Stock Reservation Entry"},
            fields=["qty", "delivered_qty"],
        )
        total += sum(flt(r.qty) - flt(r.delivered_qty) for r in rows)
    return total


def _append_dn_row_for_other_warehouse(doc, source_item, warehouse, sre_rows):
    """
    Add a separate Delivery Note Item row for SO-line reservations that
    sit in a different warehouse than the row's primary bundle, instead
    of dropping them or silently merging them into the wrong warehouse's
    bundle (which previously caused over-counted quantities).
    """
    if len(sre_rows) == 1:
        bundle_name = get_ssb_bundle_for_voucher_from_sre(sre_rows[0])
    else:
        bundle_name = _build_merged_batch_bundle(source_item, sre_rows, warehouse)
    if not bundle_name:
        return

    # Idempotent: validate / re-save must not keep appending twin rows.
    for existing in doc.get("items") or []:
        if (
            existing is not source_item
            and existing.so_detail == source_item.so_detail
            and existing.warehouse == warehouse
            and existing.item_code == source_item.item_code
        ):
            if not existing.serial_and_batch_bundle:
                existing.serial_and_batch_bundle = bundle_name
            if (
                frappe.get_meta("Delivery Note Item").has_field("custom_sre")
                and len(sre_rows) == 1
                and not _custom_sre_name(existing)
            ):
                existing.custom_sre = sre_rows[0].name
            return

    new_row = doc.append("items", {})
    new_row.item_code = source_item.item_code
    new_row.item_name = source_item.item_name
    new_row.against_sales_order = source_item.against_sales_order
    new_row.so_detail = source_item.so_detail
    new_row.rate = source_item.rate
    new_row.uom = source_item.uom
    new_row.conversion_factor = source_item.conversion_factor or 1
    new_row.custom_deliver_as_qty = source_item.custom_deliver_as_qty
    new_row.warehouse = warehouse
    new_row.serial_and_batch_bundle = bundle_name
    if (
        frappe.get_meta("Delivery Note Item").has_field("custom_sre")
        and len(sre_rows) == 1
    ):
        new_row.custom_sre = sre_rows[0].name

    bundle = frappe.get_doc("Serial and Batch Bundle", bundle_name)
    row_qty = sum(abs(flt(e.qty)) for e in bundle.entries if e.batch_no)
    new_row.qty = row_qty
    new_row.stock_qty = row_qty * flt(new_row.conversion_factor)
    new_row.amount = flt(new_row.rate) * row_qty


def _backfill_bundle_dimensions(entry, item_code, so_detail, avail_qty):
    """Resolve missing length / section_weight / pieces on a raw
    Serial and Batch Entry row using the same resolution helpers as the
    single-SRE bundle builder (get_ssb_bundle_for_voucher_from_sre), so
    merged multi-SRE bundles get consistently-computed dimensions
    instead of whatever happened to already be stored on the source
    SRE's batch row.
    """
    length = resolve_entry_length(entry, entry.get("batch_no"), so_detail)
    section_weight = resolve_entry_section_weight(
        entry, item_code, length, entry.get("batch_no")
    )
    pieces = resolve_entry_pieces(entry, avail_qty, length, section_weight)
    entry["length"] = length
    entry["section_weight"] = section_weight
    entry["pieces"] = pieces
    return entry


def _build_merged_batch_bundle(item, sre_rows, warehouse):
    """
    Merge batch entries across multiple SREs — all reserved from the SAME
    warehouse (grouping now happens in populate_missing_batch_bundle
    before this is called) — into a single DN bundle.

    Reads batch rows directly (same query/logic as
    get_ssb_bundle_for_voucher_from_sre) instead of going through core
    ERPNext's get_ssb_bundle_for_voucher, and subtracts delivered_qty
    per entry before merging. Previously this copied each source
    bundle's full reserved qty regardless of prior partial deliveries,
    over-counting quantity in the multi-batch case.

    Uses normal doctype validation (no ignore_validate/ignore_links
    flags) to match how get_ssb_bundle_for_voucher_from_sre creates
    single-SRE bundles.
    """
    merged_entries = []

    for sre in sre_rows:
        sb_entries = frappe.db.sql(
            """
            SELECT
                serial_no,
                batch_no,
                qty,
                delivered_qty,
                pieces,
                length,
                section_weight,
                warehouse
            FROM `tabSerial and Batch Entry`
            WHERE parent = %s
              AND parenttype = 'Stock Reservation Entry'
              AND qty > IFNULL(delivered_qty, 0)
            ORDER BY idx
            """,
            sre.name,
            as_dict=True,
        )

        for row in sb_entries:
            avail_qty = flt(row.qty) - flt(row.delivered_qty)
            if avail_qty <= 0:
                continue
            entry = dict(row)
            _backfill_bundle_dimensions(entry, item.item_code, item.so_detail, avail_qty)
            entry["qty"] = avail_qty
            merged_entries.append(entry)

    if not merged_entries:
        return None

    # Two Stock Transfers can reserve the same batch twice on one SO line.
    # ERPNext Serial and Batch Bundle forbids duplicate batch_no in entries.
    coalesced = {}
    for e in merged_entries:
        key = e.get("serial_no") or e.get("batch_no")
        if not key:
            continue
        if key not in coalesced:
            coalesced[key] = e
            continue
        existing = coalesced[key]
        existing["qty"] = flt(existing.get("qty")) + flt(e.get("qty"))
        existing["pieces"] = flt(existing.get("pieces")) + flt(e.get("pieces"))

    merged_entries = list(coalesced.values())
    if not merged_entries:
        return None

    new_bundle = frappe.new_doc("Serial and Batch Bundle")
    new_bundle.item_code = item.item_code
    new_bundle.warehouse = warehouse
    new_bundle.voucher_type = "Delivery Note"
    new_bundle.type_of_transaction = "Outward"

    for e in merged_entries:
        new_bundle.append(
            "entries",
            {
                "batch_no": e.get("batch_no"),
                "serial_no": e.get("serial_no"),
                "qty": -abs(flt(e.get("qty"))),
                "warehouse": warehouse,
                "pieces": flt(e.get("pieces")),
                "length": flt(e.get("length")),
                "section_weight": flt(e.get("section_weight")),
            },
        )

    new_bundle.total_qty = -sum(abs(flt(e.get("qty"))) for e in merged_entries)
    new_bundle.flags.ignore_permissions = True
    new_bundle.insert(ignore_permissions=True)
    return new_bundle.name


def _resolve_deliver_as_qty(row):
    """
    Deliver as Qty can come from either source doc a DN row descends
    from:
      - Sales Order (existing) — via row.against_sales_order
      - Sales Invoice (new) — via row.against_sales_invoice
    against_sales_order takes precedence if a row somehow has both.
    Rows with neither get 0 — normal delivery, untouched.
    """
    if row.against_sales_order:
        return frappe.db.get_value(
            "Sales Order", row.against_sales_order, "deliver_as_qty"
        )
    if row.against_sales_invoice:
        return frappe.db.get_value(
            "Sales Invoice", row.against_sales_invoice, "deliver_as_qty"
        )
    return 0


def validate(self, method):
    for row in self.items:
        # ERPNext rebuilds the bundle when both batch_no and
        # serial_and_batch_bundle are set on the same row.
        if row.serial_and_batch_bundle and row.batch_no:
            row.batch_no = None

        deliver_as_qty = _resolve_deliver_as_qty(row)
        if deliver_as_qty and not row.invoice_qty:
            frappe.throw(f"Invoice Qty is mandatory for row {row.idx}")
        if deliver_as_qty and not row.custom_deliver_as_qty:
            row.custom_deliver_as_qty = deliver_as_qty

    submitting = getattr(self, "_action", None) == "submit"
    is_return = cint(getattr(self, "is_return", 0))
    if submitting and not is_return:
        _enforce_delivery_tolerance(self)

    # Draft Save still relaxes ERPNext's document check so an outside-tolerance
    # note can be saved. On submit, one outside row must not turn that check
    # off for the other rows. Returns keep the previous save behaviour.
    relax_over_delivery = False
    if _has_deliver_as_qty_over_delivery(self):
        if is_return or not submitting:
            relax_over_delivery = True
        elif _over_delivery_rows_inside_tolerance(self):
            relax_over_delivery = True
    if relax_over_delivery:
        for args in self.status_updater:
            if (
                args.get("target_dt") in ("Sales Order Item", "Sales Invoice Item")
                and args.get("overflow_type") == "delivery"
            ):
                args["validate_qty"] = False
    elif not is_return and _over_delivery_within_order_allowance(self):
        # Team (Observation 6, answer 4.2): delivery may exceed the order by
        # up to 20 % of the WHOLE order, not per line. Only relaxes: an order
        # past its 20 % keeps ERPNext's per-line check (and its role bypass).
        for args in self.status_updater:
            if args.get("target_dt") == "Sales Order Item" and args.get("overflow_type") == "delivery":
                args["validate_qty"] = False

    set_invoice_qty_totals(self)
    stamp_batch_section_weights(self)
    delete_orphan_draft_bundles(self)


def delete_orphan_draft_bundles(doc):
    """Delete draft batch bundles no row of this note uses any more.

    Team feedback 3 (21 Nov 2026): a line removed after Save left its draft
    Serial and Batch Bundle behind; it still showed under the Batch after the
    note was submitted. Candidates are the bundles the rows had before this
    save and the draft bundles booked to this note; a bundle another document
    still points to is left alone.
    """
    current = {r.serial_and_batch_bundle for r in doc.get("items") or [] if r.get("serial_and_batch_bundle")}
    candidates = set()
    before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if before:
        candidates |= {r.serial_and_batch_bundle for r in before.get("items") or [] if r.get("serial_and_batch_bundle")}
    if doc.get("name") and not (hasattr(doc, "is_new") and doc.is_new()):
        candidates |= set(
            frappe.get_all(
                "Serial and Batch Bundle",
                filters={"voucher_type": "Delivery Note", "voucher_no": doc.name, "docstatus": 0},
                pluck="name",
            )
        )
    for name in sorted(candidates - current):
        if cint(frappe.db.get_value("Serial and Batch Bundle", name, "docstatus")) != 0:
            continue
        if not frappe.db.exists("Serial and Batch Bundle", name):
            continue
        used_elsewhere = frappe.db.sql(
            """select 1 from `tabDelivery Note Item`
            where serial_and_batch_bundle = %s and parent != %s limit 1""",
            (name, doc.get("name") or ""),
        )
        if used_elsewhere:
            continue
        frappe.delete_doc("Serial and Batch Bundle", name, force=True, ignore_permissions=True)


def batch_section_weight(batches):
    """Section weight of the batches behind a row, from the Batch master.

    ``batches`` is ``[(batch_no, pieces, length)]``. One section weight when the
    batches agree; otherwise their average weighted by metres (pieces x length),
    so a row of 20 bars at 34.2 and 2 bars at 34.6 shows about 34.24. Batches
    without a section weight are left out. 0 when none has one.
    """
    names = list({b for b, _p, _l in batches if b})
    if not names:
        return 0
    sw = {
        r.name: flt(r.section_weight)
        for r in frappe.get_all("Batch", filters={"name": ["in", names]}, fields=["name", "section_weight"])
        if flt(r.section_weight) > 0
    }
    if not sw:
        return 0
    if len(set(sw.values())) == 1:
        return next(iter(sw.values()))
    metres = weighted = 0.0
    for batch_no, pieces, length in batches:
        if batch_no not in sw:
            continue
        m = abs(flt(pieces)) * flt(length) or 1.0
        metres += m
        weighted += sw[batch_no] * m
    return flt(weighted / metres, 3) if metres else 0


def _row_batches(row):
    """[(batch_no, pieces, length)] behind a Delivery Note row."""
    if row.get("serial_and_batch_bundle"):
        return [
            (e.batch_no, e.get("pieces"), flt(e.get("length")) or flt(row.get("length_size")))
            for e in frappe.get_all(
                "Serial and Batch Entry",
                filters={"parent": row.serial_and_batch_bundle, "parenttype": "Serial and Batch Bundle"},
                fields=["batch_no", "pieces", "length"],
            )
            if e.batch_no
        ]
    if row.get("batch_no"):
        return [(row.batch_no, row.get("pieces"), flt(row.get("length_size")))]
    return []


def stamp_batch_section_weights(doc):
    """Every row shows the section weight of its batch (team feedback 3, 21 Nov 2026).

    The rebuilds on save took the section weight from the reservation rows,
    some of which were worked out from weight / (pieces x length), so it moved
    with the qty (34.200 became 34.615 after save). The field is read-only;
    rows whose batches carry no section weight keep what they had.
    """
    if not frappe.get_meta("Delivery Note Item").has_field("section_weight"):
        return
    for row in doc.get("items") or []:
        sw = batch_section_weight(_row_batches(row))
        if sw:
            row.section_weight = sw
    # SW Qty (display) follows the section weight shown.
    set_dn_sw_qty(doc)


def invoice_basis_qty(row):
    """Qty this row will be billed at: Invoice Qty on Deliver-as-Qty rows, else Qty.

    Mirrors before_submit, which replaces Qty with Invoice Qty only on
    Deliver-as-Qty rows.
    """
    if cint(getattr(row, "custom_deliver_as_qty", 0)) and flt(getattr(row, "invoice_qty", 0)) > 0:
        return flt(row.invoice_qty)
    return flt(getattr(row, "qty", 0))


def set_invoice_qty_totals(doc):
    """Total Invoice Qty and Total (INR) as per Invoice Qty (team, 14 Nov 2026).

    Display only: Total Qty, Total and the taxes are not touched.
    """
    meta = frappe.get_meta("Delivery Note")
    has_qty = meta.has_field("total_invoice_qty")
    has_amount = meta.has_field("total_as_per_invoice_qty")
    if not has_qty and not has_amount:
        return
    total_qty = 0.0
    total_amount = 0.0
    for row in doc.get("items") or []:
        qty = invoice_basis_qty(row)
        total_qty += qty
        total_amount += qty * flt(getattr(row, "base_rate", 0))
    if has_qty:
        doc.total_invoice_qty = flt(total_qty, 3)
    if has_amount:
        doc.total_as_per_invoice_qty = flt(total_amount, 2)


def _over_delivery_within_order_allowance(doc):
    """True when every Sales Order this note delivers stays within its
    order-wide over-delivery allowance after this note.

    The allowance is Stock Settings "Over Reservation Allowance" (20 %) of the
    order's total qty, the same pool the reservation tool lets a fully
    delivered line reserve from. What counts against it is the qty each line
    is delivered beyond its own qty, so an under-delivered line never makes
    room for another. Qty is in the order's UOM, as ERPNext's check uses.
    """
    pct = flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance"))
    if pct <= 0:
        return False

    this_note = {}
    for row in doc.get("items") or []:
        if row.get("against_sales_order") and row.get("so_detail") and flt(row.qty) > 0:
            lines = this_note.setdefault(row.against_sales_order, {})
            lines[row.so_detail] = lines.get(row.so_detail, 0) + flt(row.qty) * (flt(row.conversion_factor) or 1)
    if not this_note:
        return False

    for sales_order, note_lines in this_note.items():
        figures = _order_over_delivery_figures(sales_order, note_lines, pct)
        if figures is None or figures.excess > figures.allowance + 0.0005:
            return False
    return True


def _order_over_delivery_figures(sales_order, extra_stock_qty_by_line=None, pct=None):
    """The order's 20 % over-delivery allowance and what would use it.

    ``allowance`` is Over Reservation Allowance % of the order's total qty;
    ``excess`` is how far the lines would be delivered beyond their own qty
    once ``extra_stock_qty_by_line`` ({line: qty in stock UOM}) is delivered on
    top of what is delivered now. Order UOM, as ERPNext's check uses. None
    when the order has no qty. The Delivery Note check above and the release
    of extra bars after a line is fully delivered use this same figure.
    """
    if pct is None:
        pct = flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance"))
    extra = extra_stock_qty_by_line or {}
    order_lines = frappe.db.sql(
        """select name, qty, delivered_qty, conversion_factor from `tabSales Order Item`
        where parent=%s and docstatus=1""",
        sales_order,
        as_dict=True,
    )
    total = sum(flt(line.qty) for line in order_lines)
    if total <= 0:
        return None
    excess = 0
    for line in order_lines:
        delivered = flt(line.delivered_qty) + flt(extra.get(line.name, 0)) / (flt(line.conversion_factor) or 1)
        excess += max(0, delivered - flt(line.qty))
    return frappe._dict(allowance=total * flt(pct) / 100, excess=excess)


def _has_deliver_as_qty_over_delivery(doc):
    for row in doc.items:
        if not cint(row.custom_deliver_as_qty) or not flt(row.invoice_qty):
            continue
        if flt(row.invoice_qty) > flt(row.qty):
            return True
        if row.so_detail:
            so_qty = flt(frappe.db.get_value("Sales Order Item", row.so_detail, "qty"))
            if flt(row.invoice_qty) > so_qty:
                return True
        if row.si_detail:
            si_qty = flt(frappe.db.get_value("Sales Invoice Item", row.si_detail, "qty"))
            if flt(row.invoice_qty) > si_qty:
                return True
    return False


def get_batch_available_pieces(item_code, warehouse, batch_no):
    """
    Current available pieces for a batch, derived from Piece Stock Ledger
    Entry.

    Piece SLEs are written one row per batch and do carry batch_no, so the
    batch is matched on the row itself. Matching instead through the
    bundle's entries pulled in the SIBLING batches' piece rows as well
    (every row of a multi-batch bundle joins to every batch in it), which
    over-reported a batch's pieces and let piece allocation hand out
    pieces another batch was holding. Legacy rows written before PSLE
    carried batch_no are still matched through a single-batch bundle, the
    same way recalculate_batch_pieces() does it.

    Batch-voucher baselines that duplicate legacy null-batch history are
    ignored here too (see stock_ledger_entry._cancel_duplicate_baselines…).
    """
    from madhav.doc_events.stock_ledger_entry import (
        _cancel_duplicate_baselines_when_legacy_exists,
    )

    _cancel_duplicate_baselines_when_legacy_exists(batch_no)

    result = frappe.db.sql(
        """
        SELECT SUM(psle.actual_qty) as total_pieces
        FROM `tabPiece Stock Ledger Entry` psle
        WHERE psle.item_code = %(item_code)s
          AND psle.warehouse = %(warehouse)s
          AND psle.is_cancelled = 0
          AND (
            psle.batch_no = %(batch_no)s
            OR (
                IFNULL(psle.batch_no, '') = ''
                AND psle.serial_and_batch_bundle IS NOT NULL
                AND EXISTS (
                    SELECT 1 FROM `tabSerial and Batch Entry` sbe
                    WHERE sbe.parent = psle.serial_and_batch_bundle
                      AND sbe.batch_no = %(batch_no)s
                )
                AND (
                    SELECT COUNT(DISTINCT sbe2.batch_no)
                    FROM `tabSerial and Batch Entry` sbe2
                    WHERE sbe2.parent = psle.serial_and_batch_bundle
                      AND IFNULL(sbe2.batch_no, '') != ''
                ) = 1
            )
          )
        """,
        {"item_code": item_code, "warehouse": warehouse, "batch_no": batch_no},
        as_dict=True,
    )
    return flt(result[0].total_pieces) if result and result[0].total_pieces else 0


def get_ssb_bundle_for_voucher_from_sre(sre):
	"""Create a DN Serial/Batch Bundle from SRE with reservation length and integer pieces."""
	sre_row = sre if isinstance(sre, dict) else sre.as_dict()
	sre_name = sre_row.get("name")
	so_detail = sre_row.get("voucher_detail_no")
	item_code = sre_row.get("item_code")

	sb_entries = frappe.db.sql(
		"""
		SELECT
			serial_no,
			batch_no,
			qty,
			delivered_qty,
			pieces,
			length,
			section_weight,
			warehouse
		FROM `tabSerial and Batch Entry`
		WHERE parent = %s
		  AND parenttype = 'Stock Reservation Entry'
		  AND qty > IFNULL(delivered_qty, 0)
		ORDER BY idx
		""",
		sre_name,
		as_dict=True,
	)
	if not sb_entries:
		return None

	bundle = frappe.new_doc("Serial and Batch Bundle")
	bundle.type_of_transaction = "Outward"
	bundle.voucher_type = "Delivery Note"
	bundle.posting_date = nowdate()
	bundle.posting_time = nowtime()

	for field in ("item_code", "warehouse", "has_serial_no", "has_batch_no"):
		setattr(bundle, field, sre_row[field])

	for row in sb_entries:
		avail_qty = flt(row.qty) - flt(row.delivered_qty)
		length = resolve_entry_length(row, row.batch_no, so_detail)
		section_weight = resolve_entry_section_weight(
			row, item_code, length, row.batch_no
		)
		pieces = resolve_entry_pieces(row, avail_qty, length, section_weight)
		pieces = cap_resolved_pieces_for_batch(pieces, row.batch_no)

		bundle.append(
			"entries",
			{
				"serial_no": row.serial_no,
				"batch_no": row.batch_no,
				"qty": avail_qty,
				"pieces": pieces,
				"length": length,
				"section_weight": section_weight,
				"warehouse": row.warehouse or sre_row.get("warehouse"),
			},
		)

	bundle.flags.ignore_permissions = True
	bundle.save(ignore_permissions=True)
	return bundle.name


def _assorted_length_from_sre(sre_name):
	"""Assorted Length (T/L, F/L, R/L) of the batch reserved on this SRE.

	Several batches on one SRE: the one with the most undelivered qty wins.
	Batch.assorted_length is a site-level column, so guard its existence.
	"""
	if not sre_name or not frappe.db.has_column("Batch", "assorted_length"):
		return None
	row = frappe.db.sql(
		"""
		select b.assorted_length
		from `tabSerial and Batch Entry` sbe
		inner join `tabBatch` b on b.name = sbe.batch_no
		where sbe.parent = %s and sbe.parenttype = 'Stock Reservation Entry'
		  and ifnull(b.assorted_length, '') != ''
		order by (sbe.qty - ifnull(sbe.delivered_qty, 0)) desc, sbe.idx asc
		limit 1
		""",
		sre_name,
	)
	return row[0][0] if row else None


def _set_dn_assorted_length_from_sre(dn_item, sre_name, override=False):
	"""Show the reserved batch's Assorted Length on the DN row.

	override=True (Get Items from reserved stock): reserved batch value wins
	over the SO value. override=False (every save): only fills a blank, so a
	manual edit is never overwritten. Display field only - no qty/stock logic
	reads it. Skips values the DN Item Select does not offer (e.g. R/L before
	the ensure_assorted_length_rl_option patch) instead of failing the save.
	"""
	meta = frappe.get_meta("Delivery Note Item")
	df = meta.get_field("assorted_length")
	if not df:
		return
	if not override and dn_item.get("assorted_length"):
		return
	value = _assorted_length_from_sre(sre_name)
	if not value:
		return
	if df.fieldtype == "Select" and value not in (df.options or "").split("\n"):
		return
	dn_item.assorted_length = value


def _fill_dn_assorted_length_from_reservations(self):
	"""Fill blank Assorted Length on draft DN rows from their linked SRE."""
	if cint(self.docstatus) != 0 or cint(self.get("is_return")):
		return
	for row in self.get("items") or []:
		sre_name = _custom_sre_name(row)
		if sre_name:
			_set_dn_assorted_length_from_sre(row, sre_name, override=False)


def _apply_reserved_dims_to_dn_item(dn_item, so_item, sre):
	"""Stamp batch/reservation length and integer pieces on the DN row."""
	from madhav.madhav.utils.stock_piece_utils import int_pieces_from_qty

	reserved_stock_qty = flt(sre.reserved_qty) - flt(sre.delivered_qty)
	so_length = flt(so_item.get("length_size"))
	so_detail = so_item.get("name") or getattr(so_item, "name", None)
	sre_name = sre.name if hasattr(sre, "name") else sre.get("name")

	# SO ordered length is reference only; DN shows actual reserved batch length.
	if so_length and hasattr(dn_item, "length_sizeso"):
		dn_item.length_sizeso = so_length

	reserved_length = resolve_sre_dn_length(sre_name, so_detail)
	if not reserved_length:
		reserved_length = so_length
	if reserved_length and hasattr(dn_item, "length_size"):
		dn_item.length_size = reserved_length
	# Keep average_length in sync — used by Stock Reconciliation / reports.
	# fetch_from batch_no.average_length often fails when batch_no is blank (SABB).
	if reserved_length and hasattr(dn_item, "average_length"):
		dn_item.average_length = reserved_length

	# Prefer undelivered pieces on SRE batch rows (skip fully delivered batches).
	sre_pieces = 0
	sre_rows = []
	if sre_name and frappe.db.has_column("Serial and Batch Entry", "pieces"):
		sre_rows = frappe.db.sql(
			"""
			select batch_no, qty, delivered_qty, pieces, length, section_weight
			from `tabSerial and Batch Entry`
			where parent = %s and parenttype = 'Stock Reservation Entry'
			  and qty > ifnull(delivered_qty, 0)
			""",
			sre_name,
			as_dict=True,
		)
		sre_pieces = sum_undelivered_pieces_from_sre_rows(
			sre_rows, so_detail, so_item.get("item_code")
		)

	section_weight = flt(so_item.get("section_weight"))
	if not section_weight and so_item.item_code:
		section_weight = flt(
			frappe.db.get_value("Item", so_item.item_code, "weight_per_meter") or 0
		)

	if sre_pieces > 0:
		scaled_pieces = sre_pieces
	elif reserved_length and section_weight and reserved_stock_qty > 0:
		# Single ceil from reserved weight using batch length, not SO ordered length
		scaled_pieces = int_pieces_from_qty(
			reserved_stock_qty, reserved_length, section_weight
		)
	else:
		so_pieces = cint(so_item.get("pieces"))
		so_stock_qty = flt(so_item.stock_qty) or (
			flt(so_item.qty) * flt(so_item.conversion_factor or 1)
		)
		if so_pieces and so_stock_qty > 0 and reserved_stock_qty > 0:
			# Already-integer SO pieces: round proportionally (no second ceil)
			scaled_pieces = max(
				0, int(round(so_pieces * reserved_stock_qty / so_stock_qty))
			)
		else:
			scaled_pieces = so_pieces

	# Existing SREs may still hold a ceiled extra bar (22 vs Batch 21).
	# Cap the DN piece stamp only — reserved qty on the row is unchanged.
	scaled_pieces = cap_pieces_using_sre_batches(scaled_pieces, sre_rows)

	if hasattr(dn_item, "lengthpieces_so") and scaled_pieces:
		dn_item.lengthpieces_so = scaled_pieces
	if hasattr(dn_item, "pieces") and scaled_pieces:
		dn_item.pieces = scaled_pieces

	if hasattr(dn_item, "section_weight"):
		if section_weight:
			dn_item.section_weight = section_weight
		elif reserved_length and scaled_pieces and reserved_stock_qty:
			dn_item.section_weight = (reserved_stock_qty * 1000) / (
				scaled_pieces * reserved_length
			)


def _dn_qty_from_pcs_length_sw(item):
	"""Qty = (Pcs × Length × Section Weight) / 1000.

	Length prefers the Sales Order reference (length_sizeso), then the live
	row length. Returns 0 when any input is missing so callers can fall back.
	"""
	pieces = flt(getattr(item, "pieces", 0))
	length = (
		flt(getattr(item, "length_sizeso", 0) or 0)
		or flt(getattr(item, "average_length", 0) or 0)
		or flt(getattr(item, "length_size", 0) or 0)
	)
	section_weight = flt(getattr(item, "section_weight", 0))
	if pieces <= 0 or length <= 0 or section_weight <= 0:
		return 0
	return flt((pieces * length * section_weight) / 1000, 4)


def _dn_sw_qty(item):
	"""SW Qty = Pcs × row Length Size × Section Weight / 1000 (display only)."""
	pieces = flt(getattr(item, "pieces", 0))
	length = flt(getattr(item, "length_size", 0) or 0)
	section_weight = flt(getattr(item, "section_weight", 0))
	if pieces <= 0 or length <= 0 or section_weight <= 0:
		return 0
	return flt((pieces * length * section_weight) / 1000, 3)


def set_dn_sw_qty(doc, method=None):
	"""Fill Delivery Note Item.sw_qty from the row's Pcs, Length and SW.

	Display only: Qty, stock, Invoice Qty tolerance and reconciliation keep
	using Qty (reserved weight). Mirrored live in public/js/delivery_note.js.
	"""
	if not frappe.get_meta("Delivery Note Item").has_field("sw_qty"):
		return
	for item in doc.get("items") or []:
		item.sw_qty = _dn_sw_qty(item)


def apply_dn_qty_from_pcs_formula(doc, method=None):
	"""NOT CALLED since Nov 2026 - kept so the Oct 2026 flow can be restored.

	Stamped DN row Qty from Pcs × Length × SW (client Oct 2026). The client
	then asked for the previous flow back (Qty = reserved weight) with the
	formula shown separately in SW Qty (set_dn_sw_qty). To go back to the
	Oct 2026 flow, call this again in before_insert / before_validate.
	"""
	if cint(getattr(doc, "is_return", 0)):
		return
	for item in doc.items or []:
		qty = _dn_qty_from_pcs_length_sw(item)
		if qty <= 0:
			continue
		item.qty = qty
		item.stock_qty = qty * flt(item.conversion_factor or 1)


def change_qty_serial_and_batch(self):
    if cint(getattr(self, "is_return", 0)):
        return
    for item in self.items:
        if not item.against_sales_order:
            continue

        if not item.serial_and_batch_bundle:
            continue

        bundle = frappe.get_doc(
            "Serial and Batch Bundle",
            item.serial_and_batch_bundle,
        )
        bundle.reload()
        # Rows fetched per length: Pieces or Qty lowered before the first
        # save → oldest batch first (round 4). Other rows: as before.
        if getattr(item, RESERVED_POOL_FIELD, None) and rebuild_row_bundle_fifo(self, item, bundle):
            continue
        _resize_bundle_to_row_qty(self, item, bundle)


BUNDLE_QTY_TOLERANCE = 0.0005


def bundle_needs_resize(bundle_total_qty, row_qty, conversion_factor=1):
    """True when a draft bundle's total no longer matches the row's stock qty."""
    target = flt(row_qty) * flt(conversion_factor or 1)
    return abs(abs(flt(bundle_total_qty)) - target) > BUNDLE_QTY_TOLERANCE


def scaled_entry_qtys(entry_qtys, target_qty):
    """Entry qtys scaled to ``target_qty`` in proportion (as the resize does)."""
    total = sum(abs(flt(q)) for q in entry_qtys)
    if not total:
        return [0.0 for _q in entry_qtys]
    return [flt(target_qty) * abs(flt(q)) / total for q in entry_qtys]


def _line_reserved_batch_qty(so_detail, warehouse, batch_no):
    """Undelivered qty of ``batch_no`` reserved for this Sales Order line here."""
    if not so_detail or not batch_no:
        return 0
    return flt(
        frappe.db.sql(
            """
            SELECT SUM(sbe.qty - IFNULL(sbe.delivered_qty, 0))
            FROM `tabStock Reservation Entry` sre
            INNER JOIN `tabSerial and Batch Entry` sbe
                ON sbe.parent = sre.name AND sbe.parenttype = 'Stock Reservation Entry'
            WHERE sre.docstatus = 1
              AND sre.voucher_type = 'Sales Order'
              AND sre.voucher_detail_no = %(so_detail)s
              AND sre.warehouse = %(warehouse)s
              AND sre.status IN ('Reserved', 'Partially Reserved', 'Partially Delivered')
              AND sbe.batch_no = %(batch_no)s
            """,
            {"so_detail": so_detail, "warehouse": warehouse, "batch_no": batch_no},
        )[0][0]
        or 0
    )


def _row_batch_cap(item, warehouse, batch_no):
    """Most of a batch this row may take: its own reservation plus free stock."""
    from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
        get_batch_available_qty,
    )

    return flt(
        _line_reserved_batch_qty(item.so_detail, warehouse, batch_no)
        + flt(get_batch_available_qty(item.item_code, warehouse, batch_no)),
        3,
    )


def _other_rows_batch_use(doc, item):
    """{(warehouse, batch): qty} drawn by the note's OTHER rows' bundles."""
    used = {}
    for row in doc.get("items") or []:
        if row is item or getattr(row, "name", None) == getattr(item, "name", None):
            continue
        if not getattr(row, "serial_and_batch_bundle", None):
            if getattr(row, "batch_no", None):
                key = (row.warehouse, row.batch_no)
                used[key] = used.get(key, 0) + abs(flt(row.qty))
            continue
        for e in frappe.get_all(
            "Serial and Batch Entry",
            filters={"parent": row.serial_and_batch_bundle, "parenttype": "Serial and Batch Bundle"},
            fields=["batch_no", "qty", "warehouse"],
        ):
            if e.batch_no:
                key = (e.warehouse or row.warehouse, e.batch_no)
                used[key] = used.get(key, 0) + abs(flt(e.qty))
    return used


def _validate_bundle_increase(item, bundle, target_qty, doc=None):
    """A larger Qty must still fit each batch already on the bundle, after
    what the note's other rows take from the same batch."""
    entries = [e for e in bundle.entries if e.batch_no]
    current = sum(abs(flt(e.qty)) for e in entries)
    if flt(target_qty) <= current + BUNDLE_QTY_TOLERANCE:
        return
    desired = scaled_entry_qtys([e.qty for e in entries], target_qty)
    other_use = _other_rows_batch_use(doc, item) if doc is not None else {}
    for entry, want in zip(entries, desired):
        warehouse = entry.warehouse or item.warehouse
        cap = flt(
            _row_batch_cap(item, warehouse, entry.batch_no)
            - flt(other_use.get((warehouse, entry.batch_no))),
            3,
        )
        if flt(want, 3) > cap + BUNDLE_QTY_TOLERANCE:
            frappe.throw(
                _(
                    "Row #{0}: Qty {1} needs {2} of batch {3}, but only {4} is available to this row "
                    "(its Sales Order reservation plus free stock in {5}). Lower the Qty, or open the "
                    "Serial and Batch Bundle and add another batch."
                ).format(
                    item.idx,
                    flt(target_qty, 3),
                    flt(want, 3),
                    frappe.bold(entry.batch_no),
                    cap,
                    warehouse,
                ),
                title=_("Not enough batch stock"),
            )


def sync_draft_bundles_to_row_qty(doc):
    """Saved draft Delivery Note: changing a row's Qty resizes its draft bundle.

    ERPNext otherwise refuses the save ("Total quantity ... in the Serial and
    Batch Bundle does not match") until the bundle is edited by hand. Only
    rows whose Qty no longer matches their own draft bundle are touched, so
    unchanged rows keep their bundle exactly as it is. Pieces follow the new
    weight from length × section weight unless the user also typed a new
    piece count on this save; Length is refreshed from the entries.
    """
    if doc.is_new() or cint(doc.docstatus) != 0 or cint(getattr(doc, "is_return", 0)):
        return
    for item in doc.get("items") or []:
        if not item.against_sales_order or not item.serial_and_batch_bundle:
            continue
        info = frappe.db.get_value(
            "Serial and Batch Bundle",
            item.serial_and_batch_bundle,
            ["docstatus", "total_qty", "voucher_no", "voucher_detail_no"],
            as_dict=True,
        )
        if not info or cint(info.docstatus) != 0:
            continue
        # Never resize a bundle that belongs to another document or row.
        if info.voucher_no and info.voucher_no != doc.name:
            continue
        if info.voucher_detail_no and item.name and info.voucher_detail_no != item.name:
            continue
        if flt(item.qty) <= 0:
            continue

        # The resize writes Qty into the bundle; a row in another UOM keeps
        # ERPNext's own message (bundle must match Stock Qty).
        if abs(flt(item.conversion_factor or 1) - 1) > 1e-9:
            continue

        # Reserved rows: a changed Pieces or Qty re-takes the batches oldest
        # first (round 4; replaces the proportional resize for them).
        bundle = frappe.get_doc("Serial and Batch Bundle", item.serial_and_batch_bundle)
        if rebuild_row_bundle_fifo(doc, item, bundle):
            continue

        if not bundle_needs_resize(info.total_qty, item.qty, item.conversion_factor):
            continue
        _validate_bundle_increase(item, bundle, flt(item.qty), doc)
        bundle_pieces = sum(cint(flt(e.pieces)) for e in bundle.entries if e.batch_no)
        # Pieces untouched since the bundle was made follow the new weight;
        # a count the user typed on this save wins (capped to stock).
        entered = 0 if cint(flt(item.pieces)) == bundle_pieces else None
        _resize_bundle_to_row_qty(doc, item, bundle, entered_pieces=entered)


def _resize_bundle_to_row_qty(self, item, bundle, entered_pieces=None):
    """Resize one row's Serial and Batch Bundle to the row Qty.

    ``entered_pieces`` None uses the row's Pieces as the entered count
    (insert behaviour); 0 derives pieces from each entry's dimensions.
    """
    # IMPORTANT: Use item.qty here, NOT invoice_qty.
    target_qty = flt(item.qty)

    batch_entries = [e for e in bundle.entries if e.batch_no]
    if not batch_entries:
        return

    total_original_qty = sum(abs(flt(e.qty)) for e in batch_entries)
    if not total_original_qty:
        return

    # Plain batch items (no length/section_weight) must not go through the
    # steel piece conversion — that path forces qty to 0 when dims are missing.
    # Also do NOT cap by Batch.batch_qty: that field is not available stock and
    # incorrectly shrinks deliver-as-qty / SR-adjusted bundles on cancel/submit.
    has_piece_dims = any(
        flt(e.length) and flt(e.section_weight) for e in batch_entries
    )
    if not has_piece_dims:
        desired_qty = []
        for entry in batch_entries:
            original = abs(flt(entry.qty))
            ratio = (original / total_original_qty) if total_original_qty else 0
            desired_qty.append(target_qty * ratio)
        allocated_total_qty = sum(desired_qty)
        for i, entry in enumerate(batch_entries):
            entry.qty = -desired_qty[i]
            if hasattr(entry, "pieces"):
                entry.pieces = 0
        item.qty = allocated_total_qty
        item.stock_qty = allocated_total_qty
        item.amount = flt(item.rate) * allocated_total_qty
        item.base_amount = item.amount * flt(self.conversion_rate or 1)
        if hasattr(item, "pieces"):
            item.pieces = 0
        bundle.total_qty = -allocated_total_qty
        bundle.flags.ignore_validate = True
        bundle.flags.ignore_links = True
        bundle.save(ignore_permissions=True)
        bundle.reload()
        return

    # ── Step 1 (steel): Proportional QTY from reserved/fetched weight ──
    # Do NOT cap by Batch.batch_qty — that field is receipt size, not
    # available stock, and was shrinking reserved qty on DN save
    # (e.g. 0.445 → 0.443).
    desired_qty = []
    for entry in batch_entries:
        original = abs(flt(entry.qty))
        ratio = original / total_original_qty
        desired_qty.append(target_qty * ratio)

    # Absorb floating remainder on the first entry
    leftover_qty = target_qty - sum(desired_qty)
    if abs(leftover_qty) > 0.0000001 and desired_qty:
        desired_qty[0] += leftover_qty

    # ── Step 2: Integer pieces for display / piece ledger (do NOT rewrite weight) ──
    entered_total = (
        cint(flt(getattr(item, "pieces", 0)))
        if entered_pieces is None
        else cint(entered_pieces)
    )
    bundle_pieces = sum(cint(flt(entry.pieces)) for entry in batch_entries)
    piece_weight = (total_original_qty / bundle_pieces) if bundle_pieces else 0
    for i, entry in enumerate(batch_entries):
        entry_length = resolve_entry_length(
            entry, entry.batch_no, item.so_detail
        )
        entry_section_weight = resolve_entry_section_weight(
            entry, item.item_code, entry_length, entry.batch_no
        )
        if entry_length and not flt(entry.length):
            entry.length = entry_length
        if entry_section_weight and not flt(entry.section_weight):
            entry.section_weight = entry_section_weight

    if entered_total > 0:
        # The count on the Delivery Note row wins. It is never increased,
        # and a partial the user already typed is not scaled again.
        kept = dn_pieces_for_invoice_change(
            entered_total,
            bundle_pieces,
            total_original_qty,
            target_qty,
            piece_weight=piece_weight,
            tolerance_percent=_delivery_tolerance_percent(),
        )
        desired_pieces = distribute_integer_pieces(kept, desired_qty)
    else:
        desired_pieces = []
        for i, entry in enumerate(batch_entries):
            entry_length = resolve_entry_length(
                entry, entry.batch_no, item.so_detail
            )
            entry_section_weight = resolve_entry_section_weight(
                entry, item.item_code, entry_length, entry.batch_no
            )
            # Missing dimensions must not turn a blank count into a
            # ceiling of 0 that later looks like a real piece change.
            if not entry_length or not entry_section_weight:
                desired_pieces.append(0)
                continue
            desired_pieces.append(
                int_pieces_from_qty(
                    desired_qty[i], entry_length, entry_section_weight
                )
            )

    target_total_pieces = sum(desired_pieces)

    # ── Step 3: Cap integer pieces against batch availability, spill leftover ──
    available_pieces_cache = {
        entry.batch_no: int(round(get_batch_available_pieces(
            item.item_code, entry.warehouse or item.warehouse, entry.batch_no
        )))
        for entry in batch_entries
    }

    for i, entry in enumerate(batch_entries):
        available = available_pieces_cache.get(entry.batch_no, 0)
        if available and desired_pieces[i] > available:
            desired_pieces[i] = available

    actual_total_pieces = sum(desired_pieces)
    leftover_pieces = target_total_pieces - actual_total_pieces

    for i, entry in enumerate(batch_entries):
        if leftover_pieces <= 0:
            break
        available = available_pieces_cache.get(entry.batch_no, 0)
        if not available:
            continue
        room = available - desired_pieces[i]
        if room > 0:
            take = min(room, leftover_pieces)
            desired_pieces[i] += int(take)
            leftover_pieces -= int(take)

    if leftover_pieces > 0:
        frappe.msgprint(
            f"Not enough available pieces for {item.item_code} in "
            f"{item.warehouse}: short by {leftover_pieces} pieces.",
            indicator="orange",
            alert=True,
        )

    # ── Step 4: Keep reserved weight; only stamp integer pieces ──
    total_allocated_pieces = 0
    last_section_weight = 0
    for i, entry in enumerate(batch_entries):
        pieces = int(desired_pieces[i])
        entry.qty = -desired_qty[i]
        entry.pieces = pieces
        total_allocated_pieces += pieces
        last_section_weight = flt(entry.section_weight)

    allocated_total_qty = sum(desired_qty)

    item.qty = allocated_total_qty
    item.stock_qty = allocated_total_qty * flt(item.conversion_factor or 1)
    item.amount = flt(item.rate) * allocated_total_qty
    item.base_amount = item.amount * flt(self.conversion_rate or 1)
    item.pieces = int(total_allocated_pieces)
    if last_section_weight:
        item.section_weight = last_section_weight
    sync_dn_item_length_from_entries(item, batch_entries, item.so_detail)
    bundle.total_qty = -allocated_total_qty
    bundle.flags.ignore_validate = True
    bundle.flags.ignore_links = True
    bundle.save(ignore_permissions=True)
    bundle.reload()

    frappe.logger().info(
        f"Updated Bundle {bundle.name}: Total Qty={bundle.total_qty}, "
        f"Total Pieces={total_allocated_pieces}, "
        f"Entries={[{'batch': d.batch_no, 'qty': d.qty, 'pieces': d.pieces} for d in bundle.entries]}"
    )

def get_batch_qty_from_sle(item_code, warehouse, batch_no):
    """Real physical stock for a batch, from Stock Ledger Entry via the
    Serial and Batch Entry join (batch_no is not reliably populated
    directly on the SLE itself).

    The quantity has to come from the matched Serial and Batch Entry, not
    from sle.actual_qty: one SLE covers the WHOLE bundle, so on a
    multi-batch bundle (a Purchase Receipt of several batches, a merged
    delivery) charging every batch the bundle total reports each batch as
    holding the other batches' stock too. That over-reported availability
    is what let a Delivery Note post more than a batch physically held
    and drive it negative. Direction still comes from the SLE, so bundles
    whose entries were stored unsigned stay correct.
    """
    result = frappe.db.sql(
        """
        SELECT SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)) as qty
        FROM `tabStock Ledger Entry` sle
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sle.serial_and_batch_bundle
        WHERE sle.item_code = %s
          AND sle.warehouse = %s
          AND sbe.batch_no = %s
          AND sle.is_cancelled = 0
        """,
        (item_code, warehouse, batch_no),
        as_dict=True,
    )
    return flt(result[0].qty) if result and result[0].qty else 0


def _has_live_batch_ledger(item_code, warehouse, batch_no):
    """Whether a batch/warehouse lookup is resolvable in the stock ledger.

    Zero is a valid, conclusive stock value.  It must not be replaced with a
    stale bundle or reservation snapshot; only a genuinely unresolved lookup
    may use that compatibility fallback.
    """
    return bool(frappe.db.sql(
        """
        SELECT 1
        FROM `tabStock Ledger Entry` sle
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sle.serial_and_batch_bundle
        WHERE sle.item_code = %s AND sle.warehouse = %s AND sbe.batch_no = %s
        LIMIT 1
        """,
        (item_code, warehouse, batch_no),
    ))


def _batches_touched_by_delivery_note(doc):
    """Batches this DN moved — including after cancel clears row SABB/batch_no.

    On cancel, ERPNext blanks Delivery Note Item.batch_no and
    serial_and_batch_bundle, so reading only the item table misses every
    batch (For Mill EXTRA included). Piece Stock Ledger rows for this
    voucher still carry batch_no and are the reliable source.
    """
    batches = set()
    for row in doc.items:
        batches.update(_dn_row_batch_nos(row))

    if not doc.name:
        return {b for b in batches if b}

    from_psle = frappe.db.sql(
        """
        SELECT DISTINCT batch_no
        FROM `tabPiece Stock Ledger Entry`
        WHERE voucher_type = %s AND voucher_no = %s
          AND IFNULL(batch_no, '') != ''
        """,
        (doc.doctype, doc.name),
    )
    batches.update(r[0] for r in from_psle if r and r[0])

    # Legacy null-batch manufacture PSLEs are not tagged; recover those
    # batches from Serial and Batch Entry on any SLE/PSLE bundle for this DN.
    # Resolve bundle names first — a correlated IN (SELECT … FROM SLE)
    # against tabSerial and Batch Entry full-scans and can lock the DN
    # submit/cancel transaction for minutes.
    bundle_rows = frappe.db.sql(
        """
        SELECT serial_and_batch_bundle
        FROM `tabStock Ledger Entry`
        WHERE voucher_type = %s AND voucher_no = %s
          AND IFNULL(serial_and_batch_bundle, '') != ''
        UNION
        SELECT serial_and_batch_bundle
        FROM `tabPiece Stock Ledger Entry`
        WHERE voucher_type = %s AND voucher_no = %s
          AND IFNULL(serial_and_batch_bundle, '') != ''
        """,
        (doc.doctype, doc.name, doc.doctype, doc.name),
    )
    bundle_names = list({r[0] for r in bundle_rows if r and r[0]})
    if bundle_names:
        from_bundle = frappe.db.sql(
            """
            SELECT DISTINCT batch_no
            FROM `tabSerial and Batch Entry`
            WHERE parent IN %(parents)s
              AND IFNULL(batch_no, '') != ''
            """,
            {"parents": bundle_names},
        )
        batches.update(r[0] for r in from_bundle if r and r[0])

    return {b for b in batches if b}


def sync_batch_master_qty_from_delivery(doc):
    """Mirror live ledger quantity to Batch.batch_qty for batches this DN moved.

    This is display/master synchronization only.  Reservation and allocation
    logic deliberately reads the live warehouse ledger instead of this field.
    Calling it after both submit and cancel makes each DN independent and
    naturally idempotent.

    Also recompute Batch.pieces from the Piece Stock Ledger so a DN against
    legacy null-batch manufacture stock (common in For Mill EXTRA) cannot
    leave qty at 0 while pieces stay inflated from a duplicate baseline.
    On cancel this must still find batches after item SABB/batch_no are cleared.
    """
    has_batch_qty = frappe.db.has_column("Batch", "batch_qty")
    has_pieces = frappe.db.has_column("Batch", "pieces")
    if not has_batch_qty and not has_pieces:
        return

    batches = list(_batches_touched_by_delivery_note(doc))
    if not batches:
        return

    if has_batch_qty:
        # One grouped scan instead of N identical per-batch SUM queries.
        # Per-batch qty from the matched entry, not the bundle-wide
        # sle.actual_qty — see get_batch_qty_from_sle().
        rows = frappe.db.sql(
            """
            SELECT sbe.batch_no,
                   COALESCE(SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)), 0) AS qty
            FROM `tabStock Ledger Entry` sle
            INNER JOIN `tabSerial and Batch Entry` sbe
                ON sbe.parent = sle.serial_and_batch_bundle
            WHERE sbe.batch_no IN %(batches)s AND sle.is_cancelled = 0
            GROUP BY sbe.batch_no
            """,
            {"batches": batches},
            as_dict=True,
        )
        qty_map = {r.batch_no: flt(r.qty) for r in rows}
        for batch_no in batches:
            frappe.db.set_value(
                "Batch",
                batch_no,
                "batch_qty",
                qty_map.get(batch_no, 0.0),
                update_modified=False,
            )

    if has_pieces:
        from madhav.doc_events.stock_ledger_entry import recalculate_batch_pieces

        for batch_no in batches:
            recalculate_batch_pieces(batch_no)


def get_available_qty_for_item(row, already_claimed=None, note_lines=None):
    """"Available" must always be live physical stock when it can be
    resolved, never averaged/maxed against a bundle's reservation-time
    snapshot. A max() with the snapshot fixes a stale-too-small
    reservation causing a false shortfall, but just as easily hides a
    genuine shortfall when the snapshot is stale-too-large (e.g. other
    deliveries drew the batch down since this row was reserved). Live
    stock is the only figure that can't go stale either direction.

    ``already_claimed``: optional ``{(item_code, warehouse, batch_no): qty}``
    for qty already assigned to earlier rows on the same Delivery Note.
    Without this, two DaQ rows that share one batch each see the full
    live balance and both expand to invoice_qty (e.g. 0.39+0.39 from a
    0.765 batch → negative stock).
    """
    warehouse = row.warehouse
    if not warehouse and row.serial_and_batch_bundle:
        warehouse = frappe.db.get_value(
            "Serial and Batch Bundle", row.serial_and_batch_bundle, "warehouse"
        )

    batch_entries = []
    if row.serial_and_batch_bundle:
        batch_entries = frappe.get_all(
            "Serial and Batch Entry",
            filters={
                "parent": row.serial_and_batch_bundle,
                "parenttype": "Serial and Batch Bundle",
            },
            fields=["batch_no"],
        )

    batch_nos = {row.batch_no} if row.batch_no else set()
    batch_nos.update(e.batch_no for e in batch_entries if e.batch_no)

    if batch_nos and warehouse:
        live_total = 0.0
        has_live = False
        reserved_for_others = _reserved_for_other_lines(row, warehouse, batch_nos, note_lines)
        for b in batch_nos:
            if _has_live_batch_ledger(row.item_code, warehouse, b):
                has_live = True
            live = get_batch_qty_from_sle(row.item_code, warehouse, b)
            used = flt((already_claimed or {}).get((row.item_code, warehouse, b), 0))
            live_total += max(0.0, flt(live) - flt(reserved_for_others.get(b)) - used)
        if has_live:
            return live_total

    if row.serial_and_batch_bundle:
        sbb = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
        bundle_qty = sum(abs(flt(e.qty)) for e in sbb.entries if e.batch_no)
        if bundle_qty:
            return bundle_qty

    if row.against_sales_order and row.so_detail:
        reserved = _undelivered_qty_on_matching_sres(row, warehouse, batch_nos)
        if reserved is not None:
            return reserved

    return 0


def _row_own_so_line(row):
    """Sales Order line a Delivery Note row delivers (also through its Sales Invoice line)."""
    so_detail = getattr(row, "so_detail", None)
    if so_detail:
        return so_detail
    si_detail = row.get("si_detail") if hasattr(row, "get") else getattr(row, "si_detail", None)
    if si_detail:
        return frappe.db.get_value("Sales Invoice Item", si_detail, "so_detail")
    return None


def _reserved_for_other_lines(row, warehouse, batch_nos, note_lines=None):
    """{batch_no: open qty reserved for OTHER Sales Order lines} in this warehouse.

    Team feedback 4 (26 Nov 2026), DCA/26-27/1583: Invoice Qty 0.520 on a
    0.510 reservation. The batch held 3.425, so the extra 0.010 counted as
    available and was taken from another order's reservation (ERPNext then
    refused, or the other order was left short). Stock reserved for another
    line is not this row's to deliver; above this row's own reservation plus
    the free stock, Invoice Qty is a shortfall that the Stock Reconciliation
    tops up.

    ``note_lines``: every Sales Order line on the same Delivery Note. Their
    reservations are delivered by this note (its rows' claims count them),
    so they are not "other orders" here.
    """
    batch_nos = [b for b in batch_nos or [] if b]
    if not warehouse or not batch_nos:
        return {}
    skip = {l for l in (note_lines or ()) if l}
    own = _row_own_so_line(row)
    if own:
        skip.add(own)
    rows = frappe.db.sql(
        """
        SELECT sbe.batch_no, sre.voucher_detail_no,
            SUM(GREATEST(sbe.qty - IFNULL(sbe.delivered_qty, 0), 0)) AS qty
        FROM `tabStock Reservation Entry` sre
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sre.name AND sbe.parenttype = 'Stock Reservation Entry'
        WHERE sre.docstatus = 1
          AND sre.status IN ('Reserved', 'Partially Reserved', 'Partially Delivered')
          AND sre.warehouse = %(warehouse)s
          AND sbe.batch_no IN %(batch_nos)s
        GROUP BY sbe.batch_no, sre.voucher_detail_no
        """,
        {"warehouse": warehouse, "batch_nos": tuple(batch_nos)},
        as_dict=True,
    )
    out = {}
    for r in rows or []:
        if r.voucher_detail_no in skip:
            continue
        out[r.batch_no] = out.get(r.batch_no, 0) + flt(r.qty)
    return out


def _undelivered_qty_on_matching_sres(row, warehouse, batch_nos):
    """Undelivered qty on this row's own active reservations.

    Cancelled reservations are excluded. When the row already sits on one
    of the reserved warehouses, a sibling reservation in another warehouse
    is not this row's qty. A batch on the row only matches reservations
    that contain that batch, including batches inside the bundle.
    """
    sre_rows = frappe.get_all(
        "Stock Reservation Entry",
        filters={
            "voucher_type": "Sales Order",
            "voucher_no": row.against_sales_order,
            "voucher_detail_no": row.so_detail,
            "docstatus": 1,
        },
        fields=[
            "name",
            "reserved_qty",
            "delivered_qty",
            "warehouse",
            "reservation_based_on",
        ],
    )
    if not sre_rows:
        return None

    reserved_warehouses = {sre.warehouse for sre in sre_rows if sre.warehouse}
    if warehouse and warehouse in reserved_warehouses:
        sre_rows = [sre for sre in sre_rows if sre.warehouse == warehouse]

    matched = []
    for sre in sre_rows:
        if batch_nos and sre.reservation_based_on == "Serial and Batch":
            sre_batches = set(
                frappe.get_all(
                    "Serial and Batch Entry",
                    filters={
                        "parent": sre.name,
                        "parenttype": "Stock Reservation Entry",
                    },
                    pluck="batch_no",
                )
            )
            if not (sre_batches & set(batch_nos)):
                continue
        elif batch_nos:
            continue
        matched.append(sre)

    if not matched:
        return 0
    return sum(max(flt(sre.reserved_qty) - flt(sre.delivered_qty), 0) for sre in matched)


def _delivery_tolerance_percent():
    """3% unless Stock Settings carries madhav_invoice_qty_tolerance."""
    try:
        if frappe.get_meta("Stock Settings").has_field("madhav_invoice_qty_tolerance"):
            value = frappe.db.get_single_value(
                "Stock Settings", "madhav_invoice_qty_tolerance"
            )
            if value not in (None, ""):
                return flt(value)
    except Exception:
        pass
    return DEFAULT_INVOICE_QTY_TOLERANCE_PERCENT


# Assorted lengths whose weight is not held to the Invoice Qty tolerance (team
# feedback 7, DC 2, 3 Dec 2026). T/L and F/L batches carry a book length (an
# F/L batch says 11 m) while the bars go out at their real length (12 m), so
# the invoice weight is often ~9 % over. R/L keeps the check until the team
# says otherwise.
NO_TOLERANCE_ASSORTED_LENGTHS = ("T/L", "F/L")


def _row_assorted_length(row):
    """Assorted Length behind a Delivery Note row: the row, else its batch, else the order line."""
    value = (row.get("assorted_length") or "").strip()
    if value:
        return value
    if frappe.db.has_column("Batch", "assorted_length"):
        batches = [b for b, _, _ in _row_batches(row) if b]
        if batches:
            for b in frappe.get_all(
                "Batch", filters={"name": ["in", batches]}, pluck="assorted_length"
            ):
                if (b or "").strip():
                    return b.strip()
    so_detail = getattr(row, "so_detail", None)
    if so_detail and frappe.db.has_column("Sales Order Item", "assorted_length"):
        value = frappe.db.get_value("Sales Order Item", so_detail, "assorted_length")
        if (value or "").strip():
            return value.strip()
    return ""


def _skips_invoice_qty_tolerance(row):
    """T/L and F/L rows: Invoice Qty may differ from Qty by any percent.

    A few old order lines say "FL" / "TL"; they count the same.
    """
    value = _row_assorted_length(row).replace("/", "").replace(" ", "").upper()
    return value in {v.replace("/", "") for v in NO_TOLERANCE_ASSORTED_LENGTHS}


def _enforce_delivery_tolerance(doc):
    """Stop Submit when Invoice Qty is outside the configured percent of Qty.

    The check runs per row and does not cancel reservations or post stock.
    Rows without Invoice Qty are skipped. Draft Save does not call this.
    T/L and F/L rows are skipped too (team feedback 7, DC 2): the weight
    difference is topped up by the shortfall Stock Reconciliation as before.
    """
    precision = cint(frappe.get_precision("Delivery Note Item", "qty") or 3)
    limit = _delivery_tolerance_percent()
    for row in doc.items or []:
        if not cint(getattr(row, "custom_deliver_as_qty", 0)):
            continue
        if _skips_invoice_qty_tolerance(row):
            continue
        result = invoice_qty_tolerance_result(
            getattr(row, "qty", 0),
            getattr(row, "invoice_qty", None),
            limit,
            precision,
            getattr(row, "conversion_factor", 1),
        )
        if result.get("skip"):
            continue
        if result.get("zero_qty"):
            frappe.throw(
                _(
                    "Row #{0}: Qty is zero and Invoice Qty is {1}. "
                    "Enter Qty before submit."
                ).format(row.idx, flt(row.invoice_qty)),
                title=_("Invoice Qty Tolerance"),
            )
        if not result.get("within"):
            frappe.throw(
                _(
                    "Row #{0}: Invoice Qty {1} differs from Qty {2} by {3}%, "
                    "which is above the {4}% tolerance."
                ).format(
                    row.idx,
                    flt(row.invoice_qty),
                    flt(row.qty),
                    flt(result.get("percent"), 2),
                    flt(limit),
                ),
                title=_("Invoice Qty Tolerance"),
            )


def _over_delivery_rows_inside_tolerance(doc):
    precision = cint(frappe.get_precision("Delivery Note Item", "qty") or 3)
    limit = _delivery_tolerance_percent()
    for row in doc.items or []:
        if not cint(getattr(row, "custom_deliver_as_qty", 0)) or not flt(row.invoice_qty):
            continue
        over = flt(row.invoice_qty) > flt(row.qty)
        if not over and row.so_detail:
            so_qty = flt(frappe.db.get_value("Sales Order Item", row.so_detail, "qty"))
            over = flt(row.invoice_qty) > so_qty
        if not over and row.si_detail:
            si_qty = flt(frappe.db.get_value("Sales Invoice Item", row.si_detail, "qty"))
            over = flt(row.invoice_qty) > si_qty
        if not over:
            continue
        # A T/L or F/L row has no Invoice Qty limit, so it must not switch off
        # the relaxation for the other rows of the note (team feedback 7, DC 2).
        if _skips_invoice_qty_tolerance(row):
            continue
        result = invoice_qty_tolerance_result(
            row.qty, row.invoice_qty, limit, precision, getattr(row, "conversion_factor", 1)
        )
        if result.get("zero_qty") or not result.get("within"):
            return False
    return True


def _block_blank_pieces_without_dimensions(doc):
    """Keep entered pieces. Block Submit only when pieces are blank and a dimension is missing.

    Not for Round / Flat trading items sold by weight only (team, 21 Dec 2026):
    they go out in tonnes with a bundle count, with no length and no pieces.
    """
    from madhav.madhav.utils import weight_only

    for row in doc.items or []:
        if not cint(getattr(row, "custom_deliver_as_qty", 0)):
            continue
        if cint(flt(getattr(row, "pieces", 0))):
            continue
        if not row.batch_no and not row.serial_and_batch_bundle:
            continue
        if weight_only.is_weight_only(row.item_code):
            continue
        length = flt(getattr(row, "length_size", 0)) or flt(getattr(row, "average_length", 0))
        section_weight = flt(getattr(row, "section_weight", 0))
        if length and section_weight:
            continue
        if not length and not section_weight:
            missing = _("length and section weight")
        elif not length:
            missing = _("length")
        else:
            missing = _("section weight")
        frappe.throw(
            _(
                "Row #{0}: Item {1} is missing {2}, so pieces cannot be calculated. "
                "Enter the pieces or the missing dimension before submit."
            ).format(row.idx, row.item_code, missing),
            title=_("Missing Dimensions"),
        )


def _dn_row_batch_qty_claims(row):
    """batch_no -> abs qty this DN row currently claims from each batch."""
    claims = {}
    warehouse = row.warehouse
    if row.serial_and_batch_bundle:
        if not warehouse:
            warehouse = frappe.db.get_value(
                "Serial and Batch Bundle", row.serial_and_batch_bundle, "warehouse"
            )
        for e in frappe.get_all(
            "Serial and Batch Entry",
            filters={
                "parent": row.serial_and_batch_bundle,
                "parenttype": "Serial and Batch Bundle",
            },
            fields=["batch_no", "qty"],
        ):
            if e.batch_no:
                claims[e.batch_no] = claims.get(e.batch_no, 0) + abs(flt(e.qty))
    elif row.batch_no:
        claims[row.batch_no] = abs(flt(row.stock_qty) or flt(row.qty))
    return claims, warehouse


def _register_dn_row_batch_claims(claimed, row):
    """Add this row's current batch claims into the shared DN budget."""
    claims, warehouse = _dn_row_batch_qty_claims(row)
    if not warehouse or not row.item_code:
        return
    for batch_no, qty in claims.items():
        key = (row.item_code, warehouse, batch_no)
        claimed[key] = claimed.get(key, 0) + flt(qty)



def _absorb_allocation_remainder(desired, target_qty):
    """Push the floating-point remainder left over by proportional
    splitting onto the largest entry, so sum(desired) lands exactly on
    target_qty."""
    if not desired:
        return
    remainder = target_qty - sum(desired)
    if abs(remainder) < 1e-9:
        return
    largest = max(range(len(desired)), key=lambda i: desired[i])
    desired[largest] += remainder


def _stock_qty_precision():
    return cint(frappe.get_precision("Delivery Note Item", "qty") or 3)


def _round_allocation_to_stock_precision(desired, caps):
    """Each batch's share at the stock precision (3 decimals), same total.

    Team feedback 12, MAD-206: 10.315 t billed over MUBT-13512 (0.595) and
    MUBT-13573 (9.725) gave MUBT-13573 9.720288 t. Its last bars left 0.004712
    t, and the leftover removal (a Stock Reconciliation, which ERPNext works
    out at 3 decimals) took 0.005 t: the batch went to -0.000288 and Submit
    failed. At 3 decimals the shares are 0.595 and 9.720, and 0.005 is left.

    The total is rounded once and the rounding difference moves one unit at
    a time to the biggest shares; a share never goes above its cap (what the
    batch can give) or below 0.
    """
    if not desired:
        return desired
    precision = _stock_qty_precision()
    unit = 10 ** -precision
    total = flt(sum(desired), precision)
    rounded = []
    for i, d in enumerate(desired):
        value = flt(d, precision)
        cap = flt(caps[i]) if i < len(caps) else value
        if value > cap + 1e-9:
            # A cap off the 3-decimal grid (0.004712 left in a batch): round
            # down so the batch is never asked for more than it holds.
            value = flt(int(cap / unit + 1e-9) * unit, precision)
        rounded.append(max(0.0, value))
    order = sorted(range(len(rounded)), key=lambda i: -flt(desired[i]))
    steps = int(round((total - sum(rounded)) / unit))
    while steps:
        step = unit if steps > 0 else -unit
        moved = False
        for i in order:
            value = flt(rounded[i] + step, precision)
            cap = flt(caps[i]) if i < len(caps) else value
            if value < 0 or value > cap + 1e-9:
                continue
            rounded[i] = value
            steps += -1 if steps > 0 else 1
            moved = True
            if not steps:
                break
        if not moved:
            break
    return rounded


def _live_batch_caps(item, batch_entries, originals, already_claimed=None):
    """What each batch of the bundle can give: its live ledger balance less
    what earlier rows of the same note already claimed."""
    warehouse = item.warehouse or frappe.db.get_value(
        "Serial and Batch Bundle", item.serial_and_batch_bundle, "warehouse"
    )

    caps = []
    for i, entry in enumerate(batch_entries):
        live = (
            get_batch_qty_from_sle(item.item_code, warehouse, entry.batch_no)
            if warehouse and entry.batch_no
            else 0
        )
        # A resolved live ledger quantity (including zero) is authoritative.
        # Preserve the existing bundle only when this legacy batch lookup is
        # genuinely unresolved; treating zero as its old allocation allowed a
        # second DN to over-allocate an empty batch.
        if warehouse and entry.batch_no and _has_live_batch_ledger(
            item.item_code, warehouse, entry.batch_no
        ):
            used = flt(
                (already_claimed or {}).get(
                    (item.item_code, warehouse, entry.batch_no), 0
                )
            )
            caps.append(max(0, flt(live) - used))
        else:
            caps.append(originals[i])
    return caps


def _expand_entries_within_live_stock(item, batch_entries, originals, target_qty, already_claimed=None, caps=None):
    """Grow each bundle entry toward its proportional share of target_qty
    without ever handing a batch more than it physically holds.

    Availability comes from the same live Stock Ledger source as
    get_available_qty_for_item. Batch.batch_qty is deliberately not used:
    it is a master-data field that drifts out of step with the ledger, so
    allocating against it lets one batch be given stock another batch
    actually holds.

    A batch whose live qty cannot be resolved is floored at what it
    already holds rather than treated as empty — an unresolved lookup is
    not evidence of an empty batch.

    ``already_claimed`` subtracts qty already taken by earlier rows on the
    same Delivery Note (same item/warehouse/batch), so a batch split
    across two DaQ rows cannot be expanded twice to the full live balance.
    """
    if caps is None:
        caps = _live_batch_caps(item, batch_entries, originals, already_claimed=already_claimed)

    total_original = sum(originals)
    desired = [
        min(target_qty * (originals[i] / total_original), caps[i])
        for i in range(len(originals))
    ]

    # Re-offer whatever the capped batches could not take to the batches
    # that still have live stock to spare.
    leftover = target_qty - sum(desired)
    for i in range(len(desired)):
        if leftover <= 0.0001:
            break
        room = caps[i] - desired[i]
        if room <= 0:
            continue
        take = min(room, leftover)
        desired[i] += take
        leftover -= take

    return desired


def _fit_pieces_to_batch_stock(item, batch_entries, piece_alloc, weights):
    """Keep each batch's share of the row's pieces within the bars it has.

    A share above a batch's bars moves to the next batch with bars to spare
    (entries are oldest first), so the row total stays the same. Only when no
    batch has room does a share stay too big; the piece check after it then
    stops the note instead of leaving a negative bar balance.
    """
    if not cint(frappe.get_cached_value("Item", item.item_code, "required_stock_in_pieces")):
        return piece_alloc
    alloc = [cint(p) for p in piece_alloc]
    room = {}
    for entry in batch_entries:
        warehouse = getattr(entry, "warehouse", None) or item.warehouse
        key = (entry.batch_no, warehouse)
        if key not in room:
            room[key] = max(0, cint(_batch_available_pieces_for_row(
                frappe._dict(item_code=item.item_code, warehouse=warehouse), entry.batch_no
            )))
    keys = [(e.batch_no, getattr(e, "warehouse", None) or item.warehouse) for e in batch_entries]
    over = 0
    for i, key in enumerate(keys):
        take = min(alloc[i], room[key])
        over += alloc[i] - take
        alloc[i] = take
        room[key] -= take
    for i, key in enumerate(keys):
        if over <= 0:
            break
        if flt(weights[i]) <= 0:
            continue
        extra = min(over, room[key])
        alloc[i] += extra
        room[key] -= extra
        over -= extra
    if over > 0 and alloc:
        alloc[-1] += over
    return alloc


def update_bundle_to_invoice_qty(item, invoice_qty, qty, deliver_as_qty, already_claimed=None):
    if not deliver_as_qty:
        return
    if not item.serial_and_batch_bundle:
        return

    bundle = frappe.get_doc("Serial and Batch Bundle", item.serial_and_batch_bundle)
    bundle.reload()

    batch_entries = [e for e in bundle.entries if e.batch_no]
    if not batch_entries:
        return

    total_original_qty = sum(abs(flt(e.qty)) for e in batch_entries)
    if not total_original_qty:
        return

    target_qty = flt(invoice_qty)

    # No change needed
    if abs(target_qty - total_original_qty) < 0.0001:
        return total_original_qty

    originals = [abs(flt(e.qty)) for e in batch_entries]

    if target_qty < total_original_qty:
        # Shrinking only ever releases stock, so availability never limits
        # it — scale every entry by the same factor.
        desired = [target_qty * (o / total_original_qty) for o in originals]
        _absorb_allocation_remainder(desired, target_qty)
        caps = list(originals)
    else:
        caps = _live_batch_caps(item, batch_entries, originals, already_claimed=already_claimed)
        desired = _expand_entries_within_live_stock(
            item, batch_entries, originals, target_qty, already_claimed=already_claimed, caps=caps
        )

    desired = _round_allocation_to_stock_precision(desired, caps)

    # The bundle may not have been able to absorb the full invoice qty (a
    # batch ran out of live stock). Deliver what was actually allocated so
    # the row qty, the bundle total and the entries all agree.
    target_qty = flt(sum(desired), _stock_qty_precision())

    # ── Apply qty change; KEEP physical pieces from the DN row ──
    from madhav.madhav.utils.stock_piece_utils import (
        distribute_integer_pieces,
        int_pieces_from_qty,
        preserve_entry_pieces,
        stored_entry_pieces,
    )

    entered_pieces = cint(flt(getattr(item, "pieces", 0)))
    original_bundle_pieces = sum(
        cint(flt(getattr(entry, "pieces", 0))) for entry in batch_entries
    )
    # Use this row's own piece weight. The lightest batch in a mixed bundle
    # must not make a small gap look like a whole piece and rescale every batch.
    piece_weight = (
        total_original_qty / original_bundle_pieces if original_bundle_pieces else 0
    )
    if entered_pieces > 0:
        item_pieces = dn_pieces_for_invoice_change(
            entered_pieces,
            original_bundle_pieces,
            total_original_qty,
            target_qty,
            piece_weight=piece_weight,
            tolerance_percent=_delivery_tolerance_percent(),
        )
    else:
        item_pieces = 0

    if item_pieces > 0 and target_qty > 0:
        stored = [stored_entry_pieces(entry) for entry in batch_entries]
        if item_pieces == sum(stored) and all(
            (stored[i] > 0) == (desired[i] > 0) for i in range(len(batch_entries))
        ):
            # Team feedback 11, 2.2: the same bars at the billed weight. Each
            # batch keeps its own count; sharing the row's pieces out by weight
            # gave MUBT-14991 99 of its 98 bars (balance -1).
            piece_alloc = stored
        else:
            piece_alloc = _fit_pieces_to_batch_stock(
                item, batch_entries, distribute_integer_pieces(item_pieces, desired), desired
            )
    else:
        piece_alloc = []
        for i, entry in enumerate(batch_entries):
            entry_length = resolve_entry_length(
                entry, entry.batch_no, item.so_detail
            )
            entry_section_weight = resolve_entry_section_weight(
                entry, item.item_code, entry_length, entry.batch_no
            )
            pieces = stored_entry_pieces(entry)
            if pieces <= 0 and desired[i] > 0:
                pieces = int_pieces_from_qty(
                    desired[i], entry_length, entry_section_weight
                )
            piece_alloc.append(pieces)

    total_pieces = 0
    for i, entry in enumerate(batch_entries):
        entry_length = resolve_entry_length(
            entry, entry.batch_no, item.so_detail
        )
        entry_section_weight = resolve_entry_section_weight(
            entry, item.item_code, entry_length, entry.batch_no
        )
        if entry_length and not flt(entry.length):
            entry.length = entry_length
        if entry_section_weight and not flt(entry.section_weight):
            entry.section_weight = entry_section_weight

        pieces = piece_alloc[i] if i < len(piece_alloc) else 0
        if desired[i] > 0 and pieces <= 0 and entered_pieces <= 0:
            # Blank pieces can be filled once from weight. An entered count
            # is never replaced by that ceiling.
            pieces = preserve_entry_pieces(entry, item_pieces, desired[i] / target_qty)
            if pieces <= 0:
                pieces = int_pieces_from_qty(
                    desired[i], entry_length, entry_section_weight
                )

        entry.qty = -desired[i]
        entry.pieces = pieces
        total_pieces += pieces

    if hasattr(item, "pieces"):
        item.pieces = item_pieces if item_pieces > 0 else int(total_pieces)

    sync_dn_item_length_from_entries(item, batch_entries, item.so_detail)

    bundle.total_qty = -target_qty
    bundle.flags.ignore_validate = True
    bundle.flags.ignore_links = True
    bundle.save(ignore_permissions=True)

    return target_qty


def _sync_row_qty_to_bundle(row, already_claimed=None):
    """Re-run the bundle allocation and pull the DN row's qty down to what
    the bundle could actually allocate.

    The row qty, the bundle total and the sum of the bundle entries must
    never disagree: a row claiming 9.99 backed by entries totalling 9.0
    posts a stock ledger the batches cannot cover.
    """
    allocated = update_bundle_to_invoice_qty(
        row,
        flt(row.invoice_qty),
        flt(row.qty),
        flt(row.custom_deliver_as_qty),
        already_claimed=already_claimed,
    )
    qty = flt(row.invoice_qty) if allocated is None else flt(allocated)
    row.qty = qty
    row.stock_qty = qty * flt(row.conversion_factor or 1)


def _batch_info_unresolved(row):
    """True when a batch-tracked row carries no usable batch information.

    This is deliberately distinct from "the batch is empty": collapsing
    the two makes an unmade batch selection look like a full-quantity
    shortfall, which then triggers a Stock Reconciliation for stock that
    was never actually missing.
    """
    if row.batch_no or row.serial_and_batch_bundle:
        return False
    if not row.item_code:
        return False
    return bool(frappe.get_cached_value("Item", row.item_code, "has_batch_no"))


def _apply_direct_batch_delivery_dimensions(row):
    """Set fixed batch dimensions and partial pieces on a no-bundle row."""
    if not row.batch_no:
        return
    batch = frappe.db.get_value(
        "Batch", row.batch_no, ["average_length", "section_weight"], as_dict=True
    ) or frappe._dict()
    length = flt(batch.average_length) or flt(row.get("length_size")) or flt(row.get("average_length"))
    section_weight = flt(batch.section_weight) or flt(row.get("section_weight"))
    if length and hasattr(row, "length_size"):
        row.length_size = length
    if length and hasattr(row, "average_length"):
        row.average_length = length
    if section_weight and hasattr(row, "section_weight"):
        row.section_weight = section_weight
    if length and section_weight and hasattr(row, "pieces"):
        # Entered pieces are the physical count. Do not ceil them from a
        # slightly different quantity (32 PC must not become 33). Derive
        # from weight only when the row has no pieces yet.
        from madhav.madhav.utils.stock_piece_utils import pieces_for_direct_batch_delivery

        pieces = pieces_for_direct_batch_delivery(
            getattr(row, "pieces", 0), row.qty, length, section_weight
        )
        # A delivery can never take more pieces than the batch has. A row
        # topped up by a reconciliation (6.000 Kg -> 6.010 Kg on 1.5 Kg
        # pieces) must not ask for 5 pieces from a batch holding 4, or the
        # piece ledger goes negative. Availability comes from the piece
        # ledger, with the Batch master only as a fallback.
        available = get_batch_available_pieces(
            row.item_code, row.warehouse, row.batch_no
        )
        if not available:
            available = flt(frappe.db.get_value("Batch", row.batch_no, "pieces") or 0)
        if available and pieces > available:
            pieces = cint(available)
        row.pieces = pieces


from frappe.utils import get_datetime, add_to_date, nowtime


def before_submit(self, method):
    from madhav.doc_events.section_weight_billing import (
        bill_section_weight,
        top_up_section_weight_rows,
    )

    if cint(getattr(self, "is_return", 0)):
        return

    # Stop before any reservation cancel, piece change, or reconciliation.
    _enforce_delivery_tolerance(self)
    _block_blank_pieces_without_dimensions(self)

    # Cap before validate: Deliver-as-Qty invoice pieces often exceed the
    # physical batch; qty can be reconciled, pieces cannot.
    _cap_dn_row_pieces_to_available(self)
    _validate_piece_availability(self)

    # Shared budget per (item, warehouse, batch) across DN rows so a batch
    # split onto two Deliver-as-Qty lines cannot both expand to the full
    # live balance (0.39+0.39 from a 0.765 batch → negative stock).
    claimed = {}
    note_lines = {_row_own_so_line(r) for r in self.items} - {None}

    for i in self.items:
        if not i.custom_deliver_as_qty:
            i.difference_qty = 0
            # Team feedback 12 (MAD-188): own production billed at section weight.
            bill_section_weight(self, i, already_claimed=claimed)
            _register_dn_row_batch_claims(claimed, i)
            continue

        if _batch_info_unresolved(i):
            frappe.throw(
                _(
                    "Row #{0}: select a Batch or Serial and Batch Bundle for {1}. "
                    "Deliver as Qty cannot determine the available stock without one, "
                    "and must not assume the batch is empty."
                ).format(i.idx, i.item_code)
            )

        available_qty = get_available_qty_for_item(i, already_claimed=claimed, note_lines=note_lines)

        # Round to stock qty precision first so a 1.189 vs 1.190 gap that
        # collapses at 2 decimals (both 1.19) is not treated as a shortfall,
        # and cancel/reconcile are not started for pure rounding dust.
        qty_precision = cint(frappe.get_precision("Delivery Note Item", "qty") or 3)
        inv_rounded = flt(i.invoice_qty, qty_precision)
        avail_rounded = flt(available_qty, qty_precision)
        if inv_rounded > avail_rounded:
            i.difference_qty = flt(inv_rounded - avail_rounded, qty_precision)
        else:
            i.difference_qty = 0

        no_shortfall = flt(i.difference_qty) <= 0 and flt(i.invoice_qty) > 0 and i.custom_deliver_as_qty

        if no_shortfall and i.serial_and_batch_bundle:
            _sync_row_qty_to_bundle(i, already_claimed=claimed)
        elif i.batch_no and (no_shortfall or flt(i.difference_qty) > 0):
            # SI / direct-batch rows: core builds the bundle on submit from
            # batch_no. Always re-apply dimensions so pieces stay capped to
            # live stock even when qty will be topped up by reconciliation.
            if no_shortfall:
                i.qty = flt(i.invoice_qty)
                i.stock_qty = flt(i.invoice_qty) * flt(i.conversion_factor or 1)
            if hasattr(i, "use_serial_batch_fields"):
                i.use_serial_batch_fields = 1
            _apply_direct_batch_delivery_dimensions(i)

        _register_dn_row_batch_claims(claimed, i)

    # Team feedback 11, 2.2: the billed weight above can share the bars out
    # again; check them once more so no batch is left below 0 bars.
    _validate_piece_availability(self)

    cancel_stock_reservations_from_so(self)
    create_stock_reconciliation(self)
    top_up_section_weight_rows(self)
    self.calculate_taxes_and_totals()

CANCELLED_SRE_COMMENT_PREFIX = "MADHAV_DN_CANCELLED_SRE::"


def _row_sales_order(row):
    """Sales Order behind a DN row.

    against_sales_order can be blank on rows that still carry so_detail
    (mapped or imported documents). Resolving through the Sales Order Item
    keeps those rows inside the cancellation flow instead of leaving their
    reservations and quantities untouched.
    """
    if row.against_sales_order:
        return row.against_sales_order
    if row.so_detail:
        return frappe.db.get_value("Sales Order Item", row.so_detail, "parent")
    return None


def _link_so_from_sales_invoice(row):
    """Fill against_sales_order / so_detail from the Sales Invoice line.

    Delivery Notes made from a Sales Invoice sometimes lose the Sales Order
    link. Reservation release keys off that link, so a missing so_detail
    left the batch reserved and the shortfall reconciliation threw
    "please un-reserve to submit".
    """
    if getattr(row, "so_detail", None) and getattr(row, "against_sales_order", None):
        return
    si_detail = row.get("si_detail") if hasattr(row, "get") else getattr(row, "si_detail", None)
    if si_detail:
        linked = frappe.db.get_value(
            "Sales Invoice Item",
            si_detail,
            ["sales_order", "so_detail"],
            as_dict=True,
        ) or frappe._dict()
        if linked.so_detail and not getattr(row, "so_detail", None):
            row.so_detail = linked.so_detail
        if linked.sales_order and not getattr(row, "against_sales_order", None):
            row.against_sales_order = linked.sales_order
    if getattr(row, "so_detail", None) and not getattr(row, "against_sales_order", None):
        row.against_sales_order = frappe.db.get_value(
            "Sales Order Item", row.so_detail, "parent"
        )


def _clear_custom_sre_link(doc, sre_name):
    """Drop the link once the SRE is cancelled.

    Delivery Note Item.custom_sre is a Link. Leaving it pointed at a
    cancelled reservation makes the DN re-validate inside reconciliation
    throw "Cannot link cancelled document".
    """
    for row in doc.get("items") or []:
        if _custom_sre_name(row) == sre_name:
            row.custom_sre = None


def _release_undelivered_reservation(sre, batch_nos):
    """Drop undelivered qty on the batches a reconciliation has to post.

    Used when the SRE was already partly delivered by an earlier Delivery
    Note. Cancelling the whole entry would wipe that delivery. Returns the
    qty released.
    """
    batch_nos = set(batch_nos or [])
    released = 0.0
    entries = list(sre.get("sb_entries") or [])
    if sre.reservation_based_on == "Serial and Batch" and entries:
        for entry in entries:
            if batch_nos and entry.batch_no not in batch_nos:
                continue
            open_qty = flt(entry.qty) - flt(entry.get("delivered_qty"))
            if open_qty <= 0.001:
                continue
            entry.qty = flt(entry.get("delivered_qty"))
            entry.db_set("qty", entry.qty, update_modified=False)
            released += open_qty
        if released <= 0.001:
            return 0.0
        new_reserved = sum(flt(entry.qty) for entry in entries)
    else:
        new_reserved = flt(sre.delivered_qty)
        released = flt(sre.reserved_qty) - new_reserved
        if released <= 0.001:
            return 0.0
    new_reserved = max(new_reserved, flt(sre.delivered_qty))
    sre.reserved_qty = new_reserved
    sre.db_set("reserved_qty", new_reserved, update_modified=False)
    _refresh_sre_totals(sre.name)
    return released


def _release_sre_open_qty(doc, sre, batch_nos):
    """Free the open qty that would block a shortfall Stock Reconciliation.

    Returns "cancelled", "trimmed", or None.
    """
    if sre.docstatus != 1:
        return None
    if flt(sre.reserved_qty) - flt(sre.delivered_qty) <= 0.001:
        return None
    if flt(sre.delivered_qty) <= 0.001:
        sre.flags.ignore_permissions = True
        sre.cancel()
        _clear_custom_sre_link(doc, sre.name)
        return "cancelled"
    if _release_undelivered_reservation(sre, batch_nos):
        return "trimmed"
    return None


def _sres_used_by_dn_row(row, sales_order, docstatus=1):
    """The Stock Reservation Entries this DN row actually draws on.

    One Sales Order line can be reserved across several entries (e.g. two
    Stock Transfers of 4.1 — same batch or different batches). Only the
    entries needed for THIS row's qty/batch must be touched. Matching every
    SRE on the SO line would let one Delivery Note cancel/deliver a sibling
    reservation the user left unused on the DN.

    custom_sre is preferred, not exclusive. Returning only that link left
    the batch's real reservation active, and Stock Reconciliation then
    refused the Deliver-as-Qty shortfall ("please un-reserve to submit").
    """
    explicit_sre = row.get("custom_sre") if hasattr(row, "get") else None
    explicit_active = bool(
        explicit_sre
        and frappe.db.exists(
            "Stock Reservation Entry", {"name": explicit_sre, "docstatus": docstatus}
        )
    )

    sre_rows = frappe.get_all(
        "Stock Reservation Entry",
        filters={
            "voucher_type": "Sales Order",
            "voucher_no": sales_order,
            "voucher_detail_no": row.so_detail,
            "docstatus": docstatus,
        },
        fields=["name", "reservation_based_on", "reserved_qty", "delivered_qty"],
        order_by="creation asc",
    )

    if explicit_active:
        if explicit_sre not in {sre.name for sre in sre_rows}:
            extra = frappe.db.get_value(
                "Stock Reservation Entry",
                explicit_sre,
                ["name", "reservation_based_on", "reserved_qty", "delivered_qty"],
                as_dict=True,
            )
            if extra:
                sre_rows.insert(0, extra)
        else:
            sre_rows.sort(key=lambda sre: 0 if sre.name == explicit_sre else 1)

    row_qty = flt(row.stock_qty)
    if row_qty <= 0:
        row_qty = flt(row.qty) * (flt(row.conversion_factor) or 1)

    row_batches = _dn_row_batch_nos(row)
    used = []
    remaining = row_qty if row_qty > 0 else None

    for sre in sre_rows:
        if remaining is not None and remaining <= 0:
            break

        if row_batches and sre.reservation_based_on == "Serial and Batch":
            sre_batches = set(
                frappe.get_all(
                    "Serial and Batch Entry",
                    filters={
                        "parent": sre.name,
                        "parenttype": "Stock Reservation Entry",
                    },
                    pluck="batch_no",
                )
            )
            if not (sre_batches & row_batches):
                continue
        elif row_batches and sre.reservation_based_on != "Serial and Batch":
            # Qty-based SRE with no batch to match — only use when this DN
            # row itself has no batch either (handled above when row_batches
            # empty). Skip when the DN row is batch-specific.
            continue

        active = flt(sre.reserved_qty) - flt(sre.delivered_qty)
        if docstatus == 2:
            # Cancelled SREs: include for restore snapshots by creation order
            # up to the DN row qty when known.
            active = flt(sre.reserved_qty) or active
        if active <= 0 and docstatus == 1:
            continue

        used.append(sre.name)
        if remaining is not None:
            remaining -= max(active, 0)

    # No batch on DN row: fall back to SO-line SREs in creation order, still
    # capped by the row qty so one DN line cannot claim every reservation.
    if not used and not row_batches:
        remaining = row_qty if row_qty > 0 else None
        for sre in sre_rows:
            if remaining is not None and remaining <= 0:
                break
            active = flt(sre.reserved_qty) - flt(sre.delivered_qty)
            if docstatus == 1 and active <= 0:
                continue
            used.append(sre.name)
            if remaining is not None:
                remaining -= max(active if docstatus == 1 else flt(sre.reserved_qty), 0)

    return used


def cancel_stock_reservations_from_so(doc):
    """
    Snapshot active SO reservations linked to this DN, then cancel only those
    needed for Deliver-as-Qty overage (difference_qty > 0) on THAT DN row.
    Never cancel sibling SREs that share a batch but were not used by the row.
    """
    snapshots = []
    seen_sre = set()
    cancel_errors = []

    for row in doc.items:
        _link_so_from_sales_invoice(row)
        sales_order = _row_sales_order(row)
        if not sales_order or not row.so_detail:
            continue

        row_needs_cancel = flt(row.difference_qty) > 0

        for sre_name in _sres_used_by_dn_row(row, sales_order):
            if sre_name in seen_sre:
                continue
            seen_sre.add(sre_name)
            try:
                sre = frappe.get_doc("Stock Reservation Entry", sre_name)
                if sre.docstatus != 1:
                    continue
                snap = _snapshot_sre(sre)
                snapshots.append(snap)

                # Only the row that is short and needs a reconciliation
                # may release stock. A partly delivered SRE is trimmed down
                # to what an earlier Delivery Note already took — cancelling
                # it would wipe that delivery. A sibling row's overage must
                # not release an SRE this row does not use.
                if row_needs_cancel:
                    outcome = _release_sre_open_qty(doc, sre, _dn_row_batch_nos(row))
                    if outcome == "trimmed":
                        snap["trimmed"] = 1
            except Exception:
                frappe.log_error(
                    title="SRE Snapshot/Cancel Error",
                    message=f"{sre_name}\n{frappe.get_traceback()}",
                )
                cancel_errors.append(sre_name)

    if snapshots and doc.name:
        _store_cancelled_sre_snapshot(doc.name, snapshots)

    if cancel_errors:
        frappe.throw(
            _(
                "Failed to snapshot/cancel Stock Reservation Entry(ies) for Delivery Note {0}:<br>{1}"
            ).format(frappe.bold(doc.name), "<br>".join(frappe.bold(e) for e in cancel_errors)),
            title=_("Stock Reservation Error"),
        )


def _snapshot_sre(sre):
	"""Capture fields needed to recreate a Stock Reservation Entry."""
	snap = {
		"name": sre.name,
		"item_code": sre.item_code,
		"warehouse": sre.warehouse,
		"company": sre.company,
		"stock_uom": sre.stock_uom,
		"voucher_type": sre.voucher_type,
		"voucher_no": sre.voucher_no,
		"voucher_detail_no": sre.voucher_detail_no,
		"voucher_qty": flt(sre.voucher_qty),
		"reserved_qty": flt(sre.reserved_qty),
		"delivered_qty": flt(sre.delivered_qty),
		"available_qty": flt(sre.available_qty),
		"reservation_based_on": sre.reservation_based_on,
		"has_batch_no": cint(sre.has_batch_no),
		"has_serial_no": cint(sre.has_serial_no),
		"from_voucher_type": sre.from_voucher_type,
		"from_voucher_no": sre.from_voucher_no,
		"from_voucher_detail_no": sre.from_voucher_detail_no,
		"sb_entries": [
			{
				"batch_no": e.batch_no,
				"serial_no": e.serial_no,
				"qty": flt(e.qty),
				"delivered_qty": flt(e.get("delivered_qty")),
				"warehouse": e.warehouse,
				"pieces": flt(e.get("pieces")),
				"length": flt(e.get("length")),
				"section_weight": flt(e.get("section_weight")),
			}
			for e in (sre.get("sb_entries") or [])
		],
	}
	if frappe.get_meta("Stock Reservation Entry").has_field("custom_is_tolerance"):
		snap["custom_is_tolerance"] = cint(sre.get("custom_is_tolerance"))
	return snap


def _store_cancelled_sre_snapshot(delivery_note, snapshots):
    """Persist SRE snapshots on the DN for restore-on-cancel."""
    existing = frappe.get_all(
        "Comment",
        filters={
            "reference_doctype": "Delivery Note",
            "reference_name": delivery_note,
            "comment_type": "Info",
        },
        fields=["name", "content"],
    )
    for row in existing:
        content = row.content or ""
        if content.startswith(CANCELLED_SRE_COMMENT_PREFIX) or content.startswith(
            "MADHAV_DN_CANCELLED_SRE::"
        ):
            frappe.delete_doc("Comment", row.name, ignore_permissions=True, force=True)

    frappe.get_doc(
        {
            "doctype": "Comment",
            "comment_type": "Info",
            "reference_doctype": "Delivery Note",
            "reference_name": delivery_note,
            "content": CANCELLED_SRE_COMMENT_PREFIX + json.dumps(snapshots),
        }
    ).insert(ignore_permissions=True)


def _load_cancelled_sre_snapshot(delivery_note):
	"""Load SRE snapshot stored on the DN."""
	prefixes = (CANCELLED_SRE_COMMENT_PREFIX, "MADHAV_DN_CANCELLED_SRE::")
	comments = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Delivery Note",
			"reference_name": delivery_note,
			"comment_type": "Info",
		},
		fields=["name", "content"],
		order_by="creation desc",
		limit=20,
	)
	for comment in comments:
		content = comment.content or ""
		for prefix in prefixes:
			if not content.startswith(prefix):
				continue
			payload = content[len(prefix) :]
			try:
				snapshots = json.loads(payload)
			except Exception:
				frappe.log_error(
					title="DN Cancel - Invalid SRE Snapshot",
					message=f"{delivery_note}\n{content}",
				)
				frappe.throw(
					_(
						"Could not read stock reservation snapshot for Delivery Note {0}. "
						"Cancellation aborted so reservations are not left inconsistent."
					).format(frappe.bold(delivery_note)),
					title=_("Invalid Reservation Snapshot"),
				)
			if not isinstance(snapshots, list):
				frappe.throw(
					_(
						"Stock reservation snapshot for Delivery Note {0} is invalid "
						"(expected a list of reservations)."
					).format(frappe.bold(delivery_note)),
					title=_("Invalid Reservation Snapshot"),
				)
			return snapshots, comment.name
	return [], None


def on_cancel(doc, method=None):
	"""Release stock adjustments, restore reserved qty, re-sync SO on DN cancel."""
	if getattr(doc, "is_return", 0):
		return

	release_stock_used_by_delivery_note(doc)
	restored_leftovers = restore_released_so_reservations(doc)
	# The submit log already reversed exactly what this note delivered
	# (selling_controller.update_stock_reservation_entries). Undoing again by
	# batch took back another note's delivery of the same batch (round 4 fix).
	if not doc.flags.get("madhav_sre_undelivered_from_log"):
		reverse_sre_delivery_for_dn(doc)
	restore_stock_reservations_after_cancel(doc)
	update_sales_order_quantities_on_cancel(doc)
	sync_batch_master_qty_from_delivery(doc)
	keep_released_weight_taken_by_later_plans(doc, restored_leftovers)


def release_stock_used_by_delivery_note(doc):
	"""Cancel Stock Reconciliations created for this DN (keep cancelled docs for audit)."""
	cancel_stock_reconciliations_for_delivery_note(doc.name, delete=False)


def reverse_sre_delivery_for_dn(doc):
	"""Reduce SRE delivered_qty only by what this DN still accounts for.

	Deliberately not gated on Stock Settings.enable_stock_reservation: that
	setting governs whether new reservations get created, not whether the
	ones already on the Sales Order stay accurate. Skipping this when the
	setting is off left entries stuck in Delivered status after a cancel,
	and "Get Items From" ignores Delivered entries, so the line never came
	back even though its Sales Order qty had been restored.
	"""
	dn_qty_by_detail = {}
	for item in doc.items:
		sales_order = _row_sales_order(item)
		if not sales_order or not item.so_detail:
			continue
		dn_qty_by_detail.setdefault(
			item.so_detail,
			frappe._dict(
				sales_order=sales_order,
				qty=0,
				dn_items=[],
				sre_names=set(),
			),
		)
		dn_qty_by_detail[item.so_detail].qty += flt(item.stock_qty)
		dn_qty_by_detail[item.so_detail].dn_items.append(item)
		dn_qty_by_detail[item.so_detail].sre_names.update(
			_sres_used_by_dn_row(item, sales_order)
		)

	for so_detail, info in dn_qty_by_detail.items():
		if not info.sre_names:
			continue
		other_delivered = _delivered_qty_excluding_dn(so_detail, doc.name)
		sre_names = frappe.get_all(
			"Stock Reservation Entry",
			filters={
				"docstatus": 1,
				"voucher_type": "Sales Order",
				"voucher_no": info.sales_order,
				"voucher_detail_no": so_detail,
				"status": ["in", ["Partially Delivered", "Delivered"]],
				"name": ["in", sorted(info.sre_names)],
			},
			pluck="name",
			order_by="creation desc",
		)
		if not sre_names:
			continue

		sres = [frappe.get_doc("Stock Reservation Entry", n) for n in sre_names]

		batch_qty = {}
		for item in info.dn_items:
			for batch_no, qty in _dn_item_batch_qty_map(item).items():
				batch_qty[batch_no] = batch_qty.get(batch_no, 0) + qty

		if batch_qty:
			qty_to_undeliver = min(
				flt(info.qty), _reversible_delivered_qty(sres, batch_qty)
			)
		else:
			current_delivered = sum(flt(s.delivered_qty) for s in sres)
			qty_to_undeliver = min(
				max(current_delivered - other_delivered, 0), flt(info.qty)
			)

		if qty_to_undeliver <= 0:
			continue

		for sre in sres:
			if qty_to_undeliver <= 0:
				break
			can = min(flt(sre.delivered_qty), qty_to_undeliver)
			if can <= 0:
				continue
			undelivered = _undeliver_sre_qty(sre, can, batch_qty)
			if undelivered <= 0:
				continue
			sre.db_set("delivered_qty", flt(sre.delivered_qty) - undelivered, update_modified=False)
			sre.reload()
			sre.update_status()
			sre.update_reserved_stock_in_bin()
			qty_to_undeliver -= undelivered


def _dn_item_batch_qty_map(item):
	batch_qty = {}
	if not item.serial_and_batch_bundle:
		if item.batch_no:
			batch_qty[item.batch_no] = abs(flt(item.stock_qty))
		return batch_qty
	entries = frappe.get_all(
		"Serial and Batch Entry",
		filters={
			"parent": item.serial_and_batch_bundle,
			"parenttype": "Serial and Batch Bundle",
		},
		fields=["batch_no", "qty"],
	)
	for entry in entries:
		if entry.batch_no:
			batch_qty[entry.batch_no] = batch_qty.get(entry.batch_no, 0) + abs(flt(entry.qty))
	return batch_qty


def _reversible_delivered_qty(sres, batch_qty):
	remaining_cap = dict(batch_qty)
	reversible = 0.0
	for sre in sres:
		if sre.reservation_based_on != "Serial and Batch":
			reversible += flt(sre.delivered_qty)
			continue
		for entry in sre.get("sb_entries") or []:
			cap = remaining_cap.get(entry.batch_no, 0)
			if cap <= 0:
				continue
			take = min(flt(entry.delivered_qty), cap)
			if take <= 0:
				continue
			reversible += take
			remaining_cap[entry.batch_no] = cap - take
	return reversible


def _undeliver_sre_qty(sre, qty, batch_qty=None):
	"""Reduce sb_entry delivered_qty then return how much header delivered can fall."""
	if qty <= 0:
		return 0

	if sre.reservation_based_on != "Serial and Batch" or not sre.get("sb_entries"):
		return qty

	remaining = qty
	batch_qty = dict(batch_qty or {})

	def _undo_from_entries(prefer_batches):
		nonlocal remaining
		for entry in sre.sb_entries:
			if remaining <= 0:
				break
			if prefer_batches and entry.batch_no not in batch_qty:
				continue
			limit = batch_qty.get(entry.batch_no, remaining) if prefer_batches else remaining
			undo = min(flt(entry.delivered_qty), remaining, limit)
			if undo <= 0:
				continue
			entry.db_set("delivered_qty", flt(entry.delivered_qty) - undo, update_modified=False)
			remaining -= undo
			if prefer_batches and entry.batch_no in batch_qty:
				batch_qty[entry.batch_no] = max(batch_qty[entry.batch_no] - undo, 0)

	if batch_qty:
		_undo_from_entries(prefer_batches=True)
	else:
		_undo_from_entries(prefer_batches=False)

	return qty - remaining


def update_sales_order_quantities_on_cancel(doc):
	"""Re-sync SO delivered_qty / per_delivered after DN cancel cleanup."""
	affected_by_so = {}
	for row in doc.items:
		sales_order = _row_sales_order(row)
		if not sales_order or not row.so_detail:
			continue
		affected_by_so.setdefault(sales_order, []).append(row.so_detail)

	if not affected_by_so:
		return

	doc.update_prevdoc_status()

	for so_name, affected in affected_by_so.items():
		so = frappe.get_doc("Sales Order", so_name)
		so.update_reserved_qty(affected)


def _distribute_delivered_across_snapshots(snapshots, exclude_dn):
	"""Assign delivered_qty per restored SRE without double-counting SO deliveries."""
	from collections import defaultdict

	prepared = [dict(s) for s in snapshots]
	by_detail = defaultdict(list)
	for snap in prepared:
		by_detail[snap.get("voucher_detail_no")].append(snap)

	for so_detail, group in by_detail.items():
		if not so_detail:
			continue
		for snap in group:
			own = flt(snap.get("delivered_qty"))
			reserved = flt(snap.get("reserved_qty"))
			snap["delivered_qty"] = min(own, reserved)
			for entry in snap.get("sb_entries") or []:
				entry["delivered_qty"] = min(
					flt(entry.get("delivered_qty")),
					flt(entry.get("qty")),
				)

	return prepared


def _fallback_snapshots_from_cancelled_sres(doc):
	"""Rebuild restore snapshots from the cancelled Stock Reservation
	Entries themselves.

	Used when the snapshot comment is gone — deleted, or never written
	because the Delivery Note was submitted before snapshots existed. A
	cancelled entry still holds every field needed to recreate it, so a
	missing comment must not mean a permanently lost reservation.

	Over-restoring is not a risk here: each snapshot is still capped by
	_snapshot_allowed_qty (the same SO allowance + free stock rule the
	reservation was created under), so qty already covered by an active
	reservation is not reserved twice.
	"""
	snapshots = []
	seen_sre = set()

	for row in doc.items:
		sales_order = _row_sales_order(row)
		if not sales_order or not row.so_detail:
			continue

		for sre_name in _sres_used_by_dn_row(row, sales_order, docstatus=2):
			if sre_name in seen_sre:
				continue
			seen_sre.add(sre_name)
			try:
				snapshots.append(
					_snapshot_sre(frappe.get_doc("Stock Reservation Entry", sre_name))
				)
			except Exception:
				frappe.log_error(
					title="DN Cancel - Cancelled SRE Fallback Read Error",
					message=f"{doc.name} / {sre_name}\n{frappe.get_traceback()}",
				)

	return snapshots


def _restore_trimmed_reservation(snapshot):
	"""Put back qty that submit trimmed off a partly delivered reservation."""
	sre_name = snapshot.get("name")
	if not sre_name:
		return
	if cint(frappe.db.get_value("Stock Reservation Entry", sre_name, "docstatus")) != 1:
		return
	sre = frappe.get_doc("Stock Reservation Entry", sre_name)
	by_batch = {
		entry.get("batch_no"): entry
		for entry in (snapshot.get("sb_entries") or [])
		if entry.get("batch_no")
	}
	for entry in sre.get("sb_entries") or []:
		snap_entry = by_batch.get(entry.batch_no)
		if not snap_entry:
			continue
		target_qty = flt(snap_entry.get("qty"))
		if flt(entry.qty) + 0.001 < target_qty:
			entry.db_set("qty", target_qty, update_modified=False)
	sre.db_set(
		"reserved_qty", flt(snapshot.get("reserved_qty")), update_modified=False
	)
	_refresh_sre_totals(sre_name)


def restore_stock_reservations_after_cancel(doc):
	"""Restore Stock Reservation Entries from the submit-time snapshot.

	Not gated on Stock Settings.enable_stock_reservation — see
	reverse_sre_delivery_for_dn for why existing reservations are kept
	consistent regardless of that setting.
	"""
	snapshots, comment_name = _load_cancelled_sre_snapshot(doc.name)
	if not snapshots:
		snapshots = _fallback_snapshots_from_cancelled_sres(doc)
	if not snapshots:
		return

	prepared = _distribute_delivered_across_snapshots(snapshots, doc.name)
	# Primary FG/WO reservations first; BWRT tolerance last so voucher
	# headroom is not eaten before the main warehouse reservation restores.
	prepared = _sort_snapshots_for_restore(prepared)

	errors = []
	# Reservations that could not come back in full - shown to the user after
	# cancel instead of silently shrinking (they can re-reserve from BWRT).
	short = []
	for snapshot in prepared:
		try:
			if _snapshot_sre_still_active(snapshot):
				if cint(snapshot.get("trimmed")):
					_restore_trimmed_reservation(snapshot)
				continue
			restored = flt(
				_recreate_stock_reservation_from_snapshot(snapshot, exclude_dn=doc.name)
			)
			if restored + 0.001 < flt(snapshot.get("reserved_qty")):
				short.append((snapshot, restored))
		except Exception as e:
			# Same item reserved from multiple SEs / warehouses can leave the
			# SO line at or over capacity after reverse_sre_delivery. Blocking
			# cancel for that is worse than skipping the leftover (usually
			# BWRT) row — user can re-reserve from BWRT / Stock Transfer.
			# Expected capacity skips must not write Error Log (slow + noisy).
			if _is_reservation_capacity_error(e):
				short.append((snapshot, 0))
				continue
			frappe.log_error(
				title="DN Cancel - SRE Restore Error",
				message=f"{doc.name}\n{frappe.as_json(snapshot)}\n{frappe.get_traceback()}",
			)
			errors.append(
				f"{snapshot.get('item_code') or ''} / "
				f"{snapshot.get('voucher_no') or ''} / "
				f"reserved {flt(snapshot.get('reserved_qty'))}"
			)

	if errors:
		frappe.throw(
			_(
				"Failed to restore stock reservation(s) while cancelling Delivery Note {0}:<br>{1}"
			).format(frappe.bold(doc.name), "<br>".join(frappe.bold(e) for e in errors)),
			title=_("Stock Reservation Restore Failed"),
		)

	# Only drop the snapshot after a full successful restore (retry-safe).
	if comment_name:
		frappe.delete_doc("Comment", comment_name, ignore_permissions=True, force=True)

	if short:
		_notify_partial_reservation_restore(doc.name, short)


def _notify_partial_reservation_restore(delivery_note, short):
	"""Tell the user which reservations came back short on DN cancel."""
	rows = []
	for snapshot, restored in short:
		batches = ", ".join(
			e.get("batch_no") for e in (snapshot.get("sb_entries") or []) if e.get("batch_no")
		)
		rows.append(
			"<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
				frappe.utils.escape_html(snapshot.get("voucher_no") or ""),
				frappe.utils.escape_html(snapshot.get("item_code") or ""),
				frappe.utils.escape_html(batches or "-"),
				flt(snapshot.get("reserved_qty"), 3),
				flt(restored, 3),
			)
		)
	frappe.msgprint(
		_(
			"Delivery Note {0} is cancelled, but these reservations could not be "
			"restored in full because the stock or the Sales Order allowance was "
			"used by another entry after this Delivery Note was submitted. "
			"Reserve the balance again from Batch Wise Reservation Tool."
		).format(frappe.bold(delivery_note))
		+ "<br><br><table class='table table-bordered'><tr><th>{}</th><th>{}</th>"
		"<th>{}</th><th>{}</th><th>{}</th></tr>{}</table>".format(
			_("Sales Order"), _("Item"), _("Batch"), _("Reserved Before"), _("Restored"),
			"".join(rows),
		),
		title=_("Reservation Partly Restored"),
		indicator="orange",
	)


def _sort_snapshots_for_restore(snapshots):
	"""Restore non-tolerance SREs before Batch Wise Reservation Tool rows."""

	def _key(snap):
		from madhav.madhav.utils.production_demand import is_free_stock_source

		is_bwrt = 1 if is_free_stock_source(snap.get("from_voucher_type")) else 0
		return (is_bwrt, snap.get("name") or "")

	return sorted(snapshots or [], key=_key)


def _is_reservation_capacity_error(exc):
	"""True when recreate failed only because the SO line has no headroom."""
	msg = str(exc) if exc is not None else ""
	return (
		"Cannot reserve more than Allowed Qty" in msg
		or "already reserved/delivered against Sales Order" in msg
	)


def _snapshot_sre_still_active(snapshot):
	"""True when the snapshotted SRE was never cancelled and is still submitted."""
	sre_name = snapshot.get("name")
	if not sre_name or not frappe.db.exists("Stock Reservation Entry", sre_name):
		return False
	return cint(frappe.db.get_value("Stock Reservation Entry", sre_name, "docstatus")) == 1


def _delivered_qty_excluding_dn(so_detail, exclude_dn):
	"""Stock qty still delivered against SO item from other submitted DNs."""
	if not so_detail:
		return 0
	return flt(
		frappe.db.sql(
			"""
			select coalesce(sum(dni.stock_qty), 0)
			from `tabDelivery Note Item` dni
			join `tabDelivery Note` dn on dn.name = dni.parent
			where dni.so_detail = %s
			  and dn.docstatus = 1
			  and ifnull(dn.is_return, 0) = 0
			  and dn.name != %s
			""",
			(so_detail, exclude_dn or ""),
		)[0][0]
	)


def _get_active_reserved_qty(sales_order, so_detail, warehouse=None):
	"""Net reserved qty still available to deliver (reserved - delivered)."""
	filters = {
		"voucher_type": "Sales Order",
		"voucher_no": sales_order,
		"voucher_detail_no": so_detail,
		"docstatus": 1,
		"status": ["in", ["Reserved", "Partially Reserved", "Partially Delivered"]],
	}
	if warehouse:
		filters["warehouse"] = warehouse

	rows = frappe.get_all(
		"Stock Reservation Entry",
		filters=filters,
		fields=["reserved_qty", "delivered_qty"],
	)
	return sum(flt(r.reserved_qty) - flt(r.delivered_qty) for r in rows)


def _get_active_reserved_stock_qty(sales_order, so_detail, warehouse=None):
	"""Gross reserved qty on active SREs (do not subtract delivered)."""
	filters = {
		"voucher_type": "Sales Order",
		"voucher_no": sales_order,
		"voucher_detail_no": so_detail,
		"docstatus": 1,
		"status": ["in", ["Reserved", "Partially Reserved", "Partially Delivered", "Delivered"]],
	}
	if warehouse:
		filters["warehouse"] = warehouse

	rows = frappe.get_all(
		"Stock Reservation Entry",
		filters=filters,
		fields=["reserved_qty"],
	)
	return sum(flt(r.reserved_qty) for r in rows)


def _voucher_reservation_headroom(sales_order, so_detail, voucher_qty, exclude_dn=None):
	"""How much more can be reserved on this SO line (all warehouses).

	Matches ERPNext ``validate_with_allowed_qty`` voucher math:
	voucher_qty - other delivered - already reserved.
	"""
	voucher_qty = flt(voucher_qty)
	if voucher_qty <= 0 or not so_detail:
		return 0

	over_reservation_allowance = flt(
		frappe.db.get_single_value("Stock Settings", "over_reservation_allowance") or 0
	)
	max_voucher_qty = voucher_qty * (1 + over_reservation_allowance / 100)

	# Prefer live SO delivered excluding this DN (cancel mid-flight).
	other_delivered = _delivered_qty_excluding_dn(so_detail, exclude_dn)
	# Undelivered reservation only, matching core's
	# get_sre_reserved_qty_for_voucher_detail_no. Counting the gross
	# reserved qty subtracts another Delivery Note's delivery twice — once
	# as other_delivered and again inside that entry's reserved_qty — which
	# on a 10-qty line delivered 4 + 6 left only 2 of the 6 restorable.
	active_reserved = _get_active_reserved_qty(sales_order, so_detail, warehouse=None)
	return max(max_voucher_qty - other_delivered - active_reserved, 0)


def _snapshot_qty_within_allowed_qty(
	item_code,
	warehouse,
	sales_order,
	so_detail,
	reserved_qty,
	from_voucher_type,
	is_tolerance,
):
	"""True when ``reserved_qty`` would pass Madhav Allowed Qty validation."""
	reserved_qty = flt(reserved_qty)
	if reserved_qty <= 0 or not item_code or not warehouse:
		return False
	allowed_qty = _snapshot_allowed_qty(
		item_code, warehouse, sales_order, so_detail, from_voucher_type, is_tolerance
	)
	return reserved_qty <= allowed_qty + 1e-9


def _snapshot_allowed_qty(
	item_code,
	warehouse,
	sales_order,
	so_detail,
	from_voucher_type,
	is_tolerance,
):
	"""Max qty a restored SRE may take - the SAME rule the reservation was
	created under (override StockReservationEntry.validate_with_allowed_qty):

	- BWRT tolerance: free warehouse stock only.
	- FWO / Stock Transfer: SO-wide Total SO Qty + allowance %.
	- BWRT base / other: shared-pool SO line allowance (get_so_line_allowance).

	Always capped by free warehouse stock. On a DN cancel nothing else changed,
	so this equals the snapshot qty; it is only lower when stock or SO
	allowance was used by something else between DN submit and cancel.
	"""
	if not item_code or not warehouse:
		return 0

	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	available_qty = flt(get_available_qty_to_reserve(item_code, warehouse))
	if from_voucher_type == "Batch Wise Reservation Tool" and cint(is_tolerance):
		allowed_qty = available_qty
	else:
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			get_auto_reserve_available_qty,
			get_so_line_allowance,
		)

		if from_voucher_type in ("Finish Work Order", "Stock Transfer"):
			so_available_qty = get_auto_reserve_available_qty(
				sales_order, exclude_sre=None
			)
		else:
			so_available_qty = get_so_line_allowance(
				sales_order,
				so_detail,
				is_tolerance=cint(is_tolerance),
				exclude_sre=None,
			)
		allowed_qty = min(available_qty, flt(so_available_qty))

	return max(flt(allowed_qty), 0)


def _recreate_stock_reservation_from_snapshot(snapshot, exclude_dn=None):
	"""Recreate one cancelled SRE from its DN-submit snapshot.

	Returns the qty actually restored (0 when nothing could be restored).
	"""
	reserved_qty = flt(snapshot.get("reserved_qty"))
	if reserved_qty <= 0:
		return 0

	sales_order = snapshot.get("voucher_no")
	so_detail = snapshot.get("voucher_detail_no")
	warehouse = snapshot.get("warehouse")
	delivered_qty = flt(snapshot.get("delivered_qty"))
	voucher_qty = flt(snapshot.get("voucher_qty") or reserved_qty)

	if so_detail and frappe.db.exists("Sales Order Item", so_detail):
		soi = frappe.db.get_value(
			"Sales Order Item",
			so_detail,
			["qty", "stock_qty", "conversion_factor"],
			as_dict=True,
		)
		if soi:
			voucher_qty = flt(soi.stock_qty) or (
				flt(soi.qty) * flt(soi.conversion_factor or 1)
			)

	# Restore exactly what was reserved before the DN (client rule), capped
	# only by the SAME allowance the reservation was created under (shared SO
	# pool for BWRT, SO-wide % for FWO / Stock Transfer) and free stock.
	# The old per-line cap (_voucher_reservation_headroom: line qty x 1.2)
	# was stricter than BWRT's shared pool, so a BWRT reservation above its
	# own line qty came back cut down (2.55 -> 0.7716) or not at all (1.18).
	# BWRT rows are still restored last (_sort_snapshots_for_restore) so
	# primary FG/FWO reservations reclaim the pool first.
	from_voucher_type = snapshot.get("from_voucher_type")
	is_tolerance = cint(snapshot.get("custom_is_tolerance"))
	allowed_qty = flt(
		_snapshot_allowed_qty(
			snapshot.get("item_code"),
			warehouse,
			sales_order,
			so_detail,
			from_voucher_type,
			is_tolerance,
		),
		3,
	)
	if allowed_qty <= 0:
		return 0
	if reserved_qty > allowed_qty:
		reserved_qty = allowed_qty

	delivered_qty = min(delivered_qty, reserved_qty)

	sre = frappe.new_doc("Stock Reservation Entry")
	sre.item_code = snapshot.get("item_code")
	sre.warehouse = warehouse
	sre.company = snapshot.get("company")
	sre.stock_uom = snapshot.get("stock_uom")
	sre.voucher_type = snapshot.get("voucher_type") or "Sales Order"
	sre.voucher_no = sales_order
	sre.voucher_detail_no = so_detail
	sre.voucher_qty = voucher_qty
	sre.reserved_qty = reserved_qty
	sre.available_qty = flt(snapshot.get("available_qty") or reserved_qty)
	sre.available_qty_to_reserve = reserved_qty
	from_voucher_no = snapshot.get("from_voucher_no")
	from_voucher_detail_no = snapshot.get("from_voucher_detail_no")
	if from_voucher_type and from_voucher_no:
		if cint(frappe.db.get_value(from_voucher_type, from_voucher_no, "docstatus")) == 2:
			from_voucher_type = from_voucher_no = from_voucher_detail_no = None
	sre.from_voucher_type = from_voucher_type
	sre.from_voucher_no = from_voucher_no
	sre.from_voucher_detail_no = from_voucher_detail_no
	if frappe.get_meta("Stock Reservation Entry").has_field("custom_is_tolerance"):
		sre.custom_is_tolerance = is_tolerance

	reservation_based_on = snapshot.get("reservation_based_on") or "Qty"
	sb_entries = snapshot.get("sb_entries") or []

	if reservation_based_on == "Serial and Batch" and sb_entries:
		sre.has_batch_no = 1
		sre.has_serial_no = cint(snapshot.get("has_serial_no"))
		sre.reservation_based_on = "Serial and Batch"
		sre.use_serial_batch_fields = 1

		total_sb_qty = sum(
			flt(e.get("qty")) for e in sb_entries if e.get("batch_no") or e.get("serial_no")
		)
		scale = (
			(reserved_qty / total_sb_qty)
			if total_sb_qty > 0 and abs(total_sb_qty - reserved_qty) > 0.0001
			else 1.0
		)

		# Free stock still left per (warehouse, batch) while building entries.
		batch_free_left = {}
		# Preserve snapshot length/pieces on restore — these reflect the
		# reservation state at DN submit/cancel, not a fresh batch pick.
		for entry in sb_entries:
			if not entry.get("batch_no") and not entry.get("serial_no"):
				continue
			entry_qty = flt(entry.get("qty")) * scale
			if entry_qty <= 0:
				continue
			entry_scale = scale
			entry_delivered = min(flt(entry.get("delivered_qty")) * scale, entry_qty)
			# Never hold more of a batch open than is physically free in its
			# warehouse now (another SO may have taken it after DN submit).
			# Only the open part (qty - delivered) needs free stock; several
			# rows of the same batch share one free figure.
			if entry.get("batch_no"):
				from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
					get_batch_available_qty,
				)

				batch_key = (entry.get("warehouse") or warehouse, entry.get("batch_no"))
				if batch_key not in batch_free_left:
					batch_free_left[batch_key] = flt(
						get_batch_available_qty(
							snapshot.get("item_code"), batch_key[0], batch_key[1]
						)
					)
				open_qty = entry_qty - entry_delivered
				free = max(batch_free_left[batch_key], 0)
				if open_qty > free + 1e-9:
					orig_qty = flt(entry.get("qty"))
					entry_qty = entry_delivered + free
					entry_scale = (entry_qty / orig_qty) if orig_qty > 0 else 0
					if entry_qty <= 0:
						continue
					open_qty = free
				batch_free_left[batch_key] -= open_qty
			# Scale pieces with qty when a cap reduced this batch's restore.
			entry_pieces = flt(entry.get("pieces"))
			if abs(entry_scale - 1.0) > 1e-9 and entry_pieces:
				entry_pieces = max(0, int(round(entry_pieces * entry_scale)))
			sre.append(
				"sb_entries",
				{
					"batch_no": entry.get("batch_no"),
					"serial_no": entry.get("serial_no"),
					"qty": entry_qty,
					"delivered_qty": entry_delivered,
					"warehouse": entry.get("warehouse") or warehouse,
					"pieces": entry_pieces,
					"length": flt(entry.get("length")),
					"section_weight": flt(entry.get("section_weight")),
				},
			)

		if not sre.sb_entries:
			return 0

		reserved_qty = sum(flt(e.qty) for e in sre.sb_entries)
		sre.reserved_qty = reserved_qty
		sre.available_qty_to_reserve = reserved_qty
		delivered_qty = min(delivered_qty, reserved_qty)

		sre.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	else:
		sre.reservation_based_on = "Qty"
		sre.has_batch_no = 0
		sre.has_serial_no = 0

	sre.flags.ignore_permissions = True
	try:
		sre.insert()
		sre.submit()
	except Exception:
		# insert-then-submit can leave a Draft SRE when Allowed Qty fails;
		# drop it so cancel's capacity-skip path matches a clean no-op.
		if sre.get("name") and cint(
			frappe.db.get_value("Stock Reservation Entry", sre.name, "docstatus")
		) == 0:
			frappe.delete_doc(
				"Stock Reservation Entry",
				sre.name,
				ignore_permissions=True,
				force=True,
			)
		raise

	if delivered_qty > 0:
		sre.db_set("delivered_qty", delivered_qty, update_modified=False)
		if sre.reservation_based_on == "Serial and Batch":
			for entry in sre.sb_entries:
				if flt(entry.delivered_qty) > 0:
					frappe.db.set_value(
						"Serial and Batch Entry",
						entry.name,
						"delivered_qty",
						flt(entry.delivered_qty),
						update_modified=False,
					)
		sre.reload()
		sre.update_status()
		sre.update_reserved_qty_in_voucher()
		sre.update_reserved_stock_in_bin()

	return flt(sre.reserved_qty)


def cancel_stock_reconciliations_for_delivery_note(delivery_note, delete=False):
    """Cancel Stock Reconciliations created for a DN."""
    sr_names = frappe.get_all(
        "Stock Reconciliation Item",
        filters={"delivery_note_ref": delivery_note},
        pluck="parent",
    )

    errors = []
    for sr_name in set(sr_names):
        try:
            sr = frappe.get_doc("Stock Reconciliation", sr_name)
            if sr.docstatus == 1:
                sr.flags.ignore_permissions = True
                # This SR only topped up stock for this DN; the DN cancel has
                # put the delivered stock back. Let the reserved-stock check
                # block only a real shortage (override StockReconciliation).
                sr.flags.madhav_dn_cancel = True
                sr.cancel()

            if delete and frappe.db.exists("Stock Reconciliation", sr_name):
                if cint(frappe.db.get_value("Stock Reconciliation", sr_name, "docstatus")) == 2:
                    frappe.delete_doc(
                        "Stock Reconciliation",
                        sr_name,
                        ignore_permissions=True,
                        force=True,
                    )
        except Exception:
            frappe.log_error(
                title="DN Cancel - Stock Reconciliation Release Error",
                message=f"{sr_name}\n{frappe.get_traceback()}",
            )
            errors.append(sr_name)

    if errors and not delete:
        frappe.throw(
            _(
                "Failed to cancel Stock Reconciliation(s) linked to Delivery Note {0}:<br>{1}"
            ).format(frappe.bold(delivery_note), "<br>".join(frappe.bold(e) for e in errors)),
            title=_("Stock Reconciliation Cancel Failed"),
        )


@frappe.whitelist()
def create_sr_from_dn(delivery_note):
    doc = frappe.get_doc("Delivery Note", delivery_note)
    create_stock_reconciliation(doc)
    return "done"


def _open_reservations_for_batches(keys, sales_orders=None):
    """Active per-batch open qty for the item/warehouse/batch triples in keys."""
    if not keys:
        return []
    params = {
        "item_codes": list({key[0] for key in keys}),
        "warehouses": list({key[1] for key in keys}),
        "batch_nos": list({key[2] for key in keys}),
    }
    sales_order_filter = ""
    if sales_orders:
        sales_order_filter = "AND sre.voucher_no IN %(sales_orders)s"
        params["sales_orders"] = list(sales_orders)
    rows = frappe.db.sql(
        f"""
        SELECT
            sre.name,
            sre.item_code,
            sre.warehouse,
            sre.voucher_no,
            sbe.batch_no
        FROM `tabStock Reservation Entry` sre
        INNER JOIN `tabSerial and Batch Entry` sbe
            ON sbe.parent = sre.name
           AND sbe.parenttype = 'Stock Reservation Entry'
        WHERE sre.docstatus = 1
          AND sre.voucher_type = 'Sales Order'
          AND IFNULL(sre.status, '') NOT IN ('Delivered', 'Cancelled')
          AND sre.item_code IN %(item_codes)s
          AND sre.warehouse IN %(warehouses)s
          AND sbe.batch_no IN %(batch_nos)s
          AND (IFNULL(sbe.qty, 0) - IFNULL(sbe.delivered_qty, 0)) > 0.001
          {sales_order_filter}
        """,
        params,
        as_dict=True,
    )
    return [
        row for row in rows
        if (row.item_code, row.warehouse, row.batch_no) in keys
    ]


def _release_shortfall_batch_reservations(doc, rows):
    """Release reservations that would block this DN's shortfall reconciliation.

    The check is per batch, so any open qty on that item/warehouse/batch
    still throws even after the row's own custom_sre was cancelled. Only
    reservations on this Delivery Note's Sales Orders are released. When
    the DN has no Sales Order link and exactly one Sales Order holds the
    batch, that reservation is the stock being shipped and is released too.
    """
    for row in doc.items or []:
        _link_so_from_sales_invoice(row)

    keys = set()
    for row in rows or []:
        warehouse = row.warehouse
        if not warehouse and getattr(row, "serial_and_batch_bundle", None):
            warehouse = frappe.db.get_value(
                "Serial and Batch Bundle", row.serial_and_batch_bundle, "warehouse"
            )
        for batch_no in _dn_row_batch_nos(row):
            if row.item_code and warehouse and batch_no:
                keys.add((row.item_code, warehouse, batch_no))
    if not keys:
        return

    sales_orders = {
        so for so in (_row_sales_order(row) for row in (doc.items or [])) if so
    }
    if sales_orders:
        open_rows = _open_reservations_for_batches(keys, sales_orders)
    else:
        open_rows = _open_reservations_for_batches(keys)
        owners = {row.voucher_no for row in open_rows if row.voucher_no}
        if len(owners) != 1:
            return

    if not open_rows:
        return

    by_sre = {}
    for row in open_rows:
        by_sre.setdefault(row.name, set()).add(row.batch_no)

    existing = []
    if doc.name:
        existing, _comment_name = _load_cancelled_sre_snapshot(doc.name)
    existing_by_name = {snap.get("name"): snap for snap in existing}
    changed = False
    errors = []

    for sre_name, batch_nos in by_sre.items():
        try:
            sre = frappe.get_doc("Stock Reservation Entry", sre_name)
            if sre.docstatus != 1:
                continue
            snap = existing_by_name.get(sre_name)
            if snap is None:
                snap = _snapshot_sre(sre)
                existing.append(snap)
                existing_by_name[sre_name] = snap
            outcome = _release_sre_open_qty(doc, sre, batch_nos)
            if outcome == "trimmed":
                snap["trimmed"] = 1
                changed = True
            elif outcome == "cancelled":
                changed = True
        except Exception:
            frappe.log_error(
                title="DN Shortfall - SRE Release Error",
                message=f"{doc.name} / {sre_name}\n{frappe.get_traceback()}",
            )
            errors.append(sre_name)

    if changed and doc.name:
        _store_cancelled_sre_snapshot(doc.name, existing)

    if errors:
        frappe.throw(
            _(
                "Failed to un-reserve stock for Delivery Note {0} before reconciliation:<br>{1}"
            ).format(
                frappe.bold(doc.name),
                "<br>".join(frappe.bold(name) for name in errors),
            ),
            title=_("Stock Reservation Error"),
        )


def create_stock_reconciliation(self):
    import frappe
    from frappe.utils import flt, nowtime, get_datetime, add_to_date

    items_with_invoice_qty = [row for row in self.items if flt(row.difference_qty) > 0 and row.custom_deliver_as_qty]
    if not items_with_invoice_qty:
        return

    for row in items_with_invoice_qty:
        if _batch_info_unresolved(row):
            frappe.throw(
                _(
                    "Row #{0}: cannot reconcile {1} without a Batch or Serial and "
                    "Batch Bundle. Select the batch being delivered — a shortfall "
                    "measured against an unresolved batch is not a real shortfall."
                ).format(row.idx, row.item_code)
            )

    cancel_stock_reconciliations_for_delivery_note(self.name, delete=False)

    sr = frappe.new_doc("Stock Reconciliation")
    sr.purpose = "Stock Reconciliation"
    if sr.meta.has_field("cost_center") and self.meta.has_field("cost_center"):
        sr.cost_center = self.get("cost_center")
    if sr.meta.has_field("branch") and self.meta.has_field("branch"):
        sr.branch = self.get("branch")

    db_posting = frappe.db.get_value(
        "Delivery Note", self.name, ["posting_date", "posting_time"], as_dict=True
    )

    dn_posting_date = db_posting.posting_date if db_posting else self.posting_date
    dn_posting_time = (
        db_posting.posting_time if db_posting else (self.posting_time or nowtime())
    )

    dt = get_datetime(f"{dn_posting_date} {dn_posting_time}")
    before_dt = add_to_date(dt, seconds=-10)

    sr.set_posting_time = 1
    sr.posting_date = before_dt.date()
    sr.posting_time = before_dt.strftime('%H:%M:%S')
    sr.company = self.company

    if self.set_warehouse:
        sr.set_warehouse = self.set_warehouse

    for row in items_with_invoice_qty:
        total_qty = flt(row.qty) + flt(row.difference_qty)

        valuation_rate = 0
        if total_qty and flt(row.amount):
            valuation_rate = flt(row.amount) / total_qty
        if not valuation_rate:
            valuation_rate = (
                flt(row.incoming_rate)
                or flt(row.rate)
                or flt(frappe.get_cached_value("Item", row.item_code, "valuation_rate"))
                or 1
            )

        if row.serial_and_batch_bundle:
            sbb = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)

            batch_entries = [e for e in sbb.entries if e.batch_no]
            batch_count = len(batch_entries)

            if batch_count > 0:
                total_bundle_qty = sum(abs(flt(e.qty)) for e in batch_entries)

                for entry in batch_entries:
                    batch_qty = abs(flt(entry.qty))

                    ratio = (
                        batch_qty / total_bundle_qty
                        if total_bundle_qty
                        else 1.0 / batch_count
                    )

                    entry_invoice_qty = flt(row.invoice_qty) * ratio
                    # The shortfall is this row's real shortfall, shared out by
                    # the same ratio - NOT (invoice qty - bundle entry qty).
                    # change_qty_serial_and_batch() has already scaled the
                    # bundle entries up to the invoice qty at before_insert, so
                    # that subtraction was always 0 and every bundle-backed
                    # reconciliation asked for no change at all.  Madhav's
                    # Stock Reconciliation validate() then sets
                    # qty = current_qty + difference_qty, which put the row back
                    # to the quantity the batch already held: ERPNext dropped it
                    # as unchanged and the Delivery Note's shortfall was never
                    # reconciled, leaving qty and pieces stranded on the batch.
                    entry_diff_qty = flt(row.difference_qty) * ratio
                    entry_dn_qty = batch_qty

                    # Prefer bundle/Batch length — DN.average_length is often 0
                    # (batch_no blank when using Serial and Batch Bundle).
                    entry_length = (
                        flt(getattr(entry, "length", 0))
                        or flt(row.get("length_size"))
                        or flt(row.get("average_length"))
                        or flt(row.get("length"))
                        or flt(
                            frappe.db.get_value(
                                "Batch", entry.batch_no, "average_length"
                            )
                            or 0
                        )
                    )
                    entry_section_weight = (
                        flt(getattr(entry, "section_weight", 0))
                        or flt(row.get("section_weight"))
                        or flt(
                            frappe.db.get_value(
                                "Batch", entry.batch_no, "section_weight"
                            )
                            or 0
                        )
                    )
                    entry_pieces = (
                        flt(getattr(entry, "pieces", 0))
                        or (flt(row.get("pieces")) * ratio if row.get("pieces") else 0)
                    )

                    sr.append(
                        "items",
                        {
                            "item_code": row.item_code,
                            "warehouse": row.warehouse or self.set_warehouse,
                            "use_serial_batch_fields": 1,
                            "batch_no": entry.batch_no,
                            "qty": entry_invoice_qty,
                            "difference_qty": entry_diff_qty,
                            "reconcile_all_serial_batch": 0,
                            "delivery_note_qty": entry_dn_qty,
                            "valuation_rate": valuation_rate,
                            "current_rate": flt(row.incoming_rate),
                            "pieces": entry_pieces,
                            "length": entry_length,
                            "average_length": entry_length,
                            "section_weight": entry_section_weight,
                            "delivery_note_ref": self.name,
                            "serial_and_batch_bundle": None,
                        },
                    )
                continue

        # Same dimension fallback the bundle branch above uses.  A Delivery
        # Note Item has NO "average_length" field - its Length Size lives in
        # "length_size" (fetched from Batch.average_length), and "length" is
        # a separate Int that is usually blank - so reading average_length /
        # length here always produced 0.  The site Server Script "Update
        # Batch details" then copied that 0 onto Batch.average_length, which
        # is what cleared the batch Length on every SI-originated (no
        # bundle) Deliver-as-Qty delivery.  Resolving the real value means
        # the reconciliation can no longer carry a zero to copy across.
        batch_dims = frappe._dict()
        if row.batch_no:
            batch_dims = frappe.db.get_value(
                "Batch", row.batch_no, ["average_length", "section_weight"], as_dict=True
            ) or frappe._dict()

        row_length = (
            flt(row.get("length_size"))
            or flt(row.get("average_length"))
            or flt(row.get("length"))
            or flt(batch_dims.get("average_length"))
        )
        row_section_weight = (
            flt(row.get("section_weight"))
            or flt(batch_dims.get("section_weight"))
        )

        sr.append(
            "items",
            {
                "item_code": row.item_code,
                "warehouse": row.warehouse or self.set_warehouse,
                "batch_no": row.batch_no or None,
                "use_serial_batch_fields": 1 if row.batch_no else 0,
                "qty": row.invoice_qty,
                "difference_qty": flt(row.difference_qty),
                "reconcile_all_serial_batch": 0,
                "delivery_note_qty": flt(row.qty),
                "amount": flt(row.amount),
                "valuation_rate": valuation_rate,
                "current_rate": flt(row.incoming_rate),
                "pieces": flt(row.get("pieces")),
                "length": row_length,
                "average_length": row_length,
                "section_weight": row_section_weight,
                "delivery_note_ref": self.name,
                "serial_and_batch_bundle": None,
            },
        )

    sr.flags.ignore_permissions = True
    sr.insert(ignore_permissions=True)

    for sr_item in sr.items:
        if (
            flt(sr_item.qty)
            and flt(sr_item.current_qty)
            and flt(sr_item.current_valuation_rate)
        ):
            new_rate = flt(
                flt(sr_item.current_qty)
                * flt(sr_item.current_valuation_rate)
                / flt(sr_item.qty)
            )
            if new_rate:
                sr_item.valuation_rate = new_rate
                sr_item.amount = flt(sr_item.qty) * flt(sr_item.valuation_rate)
        if flt(sr_item.qty) and not flt(sr_item.valuation_rate):
            sr_item.valuation_rate = (
                flt(sr_item.current_valuation_rate)
                or flt(sr_item.current_rate)
                or flt(frappe.db.get_value("Item", sr_item.item_code, "valuation_rate"))
                or flt(
                    frappe.db.get_value(
                        "Bin",
                        {"item_code": sr_item.item_code, "warehouse": sr_item.warehouse},
                        "valuation_rate",
                    )
                )
                or 1
            )
            sr_item.amount = flt(sr_item.qty) * flt(sr_item.valuation_rate)

    sr.save(ignore_permissions=True)

    for sr_item in sr.items:
        if flt(sr_item.qty) and not flt(sr_item.valuation_rate):
            sr_item.valuation_rate = (
                flt(frappe.db.get_value("Item", sr_item.item_code, "valuation_rate")) or 1
            )
            sr_item.amount = flt(sr_item.qty) * flt(sr_item.valuation_rate)
            sr_item.db_set("valuation_rate", sr_item.valuation_rate, update_modified=False)
            sr_item.db_set("amount", sr_item.amount, update_modified=False)

    # Deliver-as-Qty tops the batch up by the invoice shortfall. The
    # reservation for that same batch (the 6.09 the DN is shipping) blocks
    # Stock Reconciliation unless it is released first.
    _release_shortfall_batch_reservations(self, sr.items)

    sr.submit()

    # Snapshot each affected batch's pieces BEFORE applying this SR's
    # updates, so pieces can be correctly decremented by what was taken
    # rather than overwritten with the taken amount as if it were the
    # batch's new total.
    batch_nos_in_sr = list({sr_item.batch_no for sr_item in sr.items if sr_item.batch_no})
    original_batch_pieces = {}
    if batch_nos_in_sr and frappe.db.has_column("Batch", "pieces"):
        for b in frappe.db.get_all(
            "Batch", filters={"name": ["in", batch_nos_in_sr]}, fields=["name", "pieces"]
        ):
            original_batch_pieces[b.name] = flt(b.pieces)

    for sr_item in sr.items:
        if not sr_item.batch_no:
            continue
        batch_update = {}
        piece_tracked = frappe.db.get_value(
            "Item", sr_item.item_code, "required_stock_in_pieces"
        )
        if (
            not piece_tracked
            and frappe.db.has_column("Batch", "pieces")
            and sr_item.get("pieces")
        ):
            # Only this branch ever writes Batch.pieces directly, and only
            # for items where required_stock_in_pieces is OFF. For
            # piece-tracked items, the generic Piece Stock Ledger
            # mechanism (recalculate_batch_pieces, fired by the Stock
            # Reconciliation's / DN's own SLEs) is the sole, exclusive
            # authority — this guard guarantees the two mechanisms can
            # never both write the same batch's pieces, instead of
            # relying on write-ordering (and the SR-skip in
            # adjust_piece_qty_sign / create_piece_stock_ledger_entry) to
            # sort it out.
            starting_pieces = original_batch_pieces.get(sr_item.batch_no, 0)
            batch_update["pieces"] = max(starting_pieces - flt(sr_item.pieces), 0)
        # Piece-tracked items get pieces only from the Delivery Note piece
        # ledger. This reconciliation tops up weight and must not add bars.
        # pieces_for_weight_reconciliation() is 0 for any qty gap, including
        # one that is a whole piece of weight (10.250 → 10.340). The note
        # already keeps the entered count and caps it to the batch, so a
        # full delivery leaves Batch.pieces at 0.
        if batch_update:
            frappe.db.set_value(
                "Batch", sr_item.batch_no, batch_update, update_modified=False
            )

    # After SR tops up stock, re-sync shortfall rows without re-taking qty
    # already claimed by sibling rows that had no shortfall (same batch).
    claimed_after_sr = {}
    for dn_row in self.items:
        if flt(dn_row.difference_qty) <= 0:
            _register_dn_row_batch_claims(claimed_after_sr, dn_row)

    for dn_row in self.items:
        if flt(dn_row.difference_qty) <= 0:
            continue

        if dn_row.serial_and_batch_bundle:
            _sync_row_qty_to_bundle(dn_row, already_claimed=claimed_after_sr)
            _register_dn_row_batch_claims(claimed_after_sr, dn_row)
            continue

        if dn_row.batch_no and hasattr(dn_row, "use_serial_batch_fields"):
            dn_row.use_serial_batch_fields = 1

        dn_row.qty = flt(dn_row.invoice_qty)
        dn_row.stock_qty = flt(dn_row.invoice_qty) * flt(dn_row.conversion_factor or 1)
        _apply_direct_batch_delivery_dimensions(dn_row)
        _register_dn_row_batch_claims(claimed_after_sr, dn_row)

    for row in self.items:
        row.amount = 0
        row.base_amount = 0
        row.net_amount = 0
        row.base_net_amount = 0

    self.set_missing_values()

    if hasattr(self, "apply_pricing_rule"):
        self.apply_pricing_rule()

    for row in self.items:
        row.amount = flt(row.qty) * flt(row.rate)
        row.base_amount = flt(row.amount) * flt(self.conversion_rate or 1)

    self.calculate_taxes_and_totals()

    self.run_method("validate")

    if hasattr(self, "validate_stock"):
        self.validate_stock()

    if hasattr(self, "validate_with_previous_doc"):
        self.validate_with_previous_doc()

    if hasattr(self, "recalculate_rate_and_amount"):
        self.recalculate_rate_and_amount()

    frappe.msgprint(
        f"Stock Reconciliation <b>{sr.name}</b> created and submitted for Delivery Note <b>{self.name}</b>.",
        alert=True,
    )

import frappe
import json
from frappe.utils import flt
from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
    get_sre_details_for_voucher,
)
from erpnext.stock.doctype.packed_item.packed_item import make_packing_list
from frappe.model.mapper import get_mapped_doc


def _under_inspection(sre):
    from madhav.madhav.utils.qc_line import is_qc_warehouse, line_quality_required

    return is_qc_warehouse(sre.get("warehouse")) and bool(
        line_quality_required(sre.get("voucher_detail_no"), sre.get("voucher_no"))
    )


@frappe.whitelist()
def make_delivery_note_custom(source_name, target_doc=None, kwargs=None):

    if not kwargs:
        kwargs = frappe.flags.args or {}

    if isinstance(kwargs, str):
        try:
            kwargs = json.loads(kwargs)
        except Exception:
            kwargs = {}

    if isinstance(kwargs, list):
        temp = {}
        for k in kwargs:
            if isinstance(k, dict):
                temp.update(k)
        kwargs = temp

    if not isinstance(kwargs, dict):
        kwargs = {}

    kwargs = frappe._dict(kwargs)

    selected_sre = kwargs.get("selected_sre", [])
    for_reserved_stock = kwargs.get("for_reserved_stock")

    so = frappe.get_doc("Sales Order", source_name)

    def set_missing_values(source, target):
        target.run_method("set_missing_values")
        target.run_method("calculate_taxes_and_totals")
        target.run_method("set_use_serial_batch_fields")
        make_packing_list(target)

    def update_item(source, target, source_parent):
        target.qty = flt(source.qty) - flt(source.delivered_qty)
        target.amount = target.qty * flt(source.rate)
        target.base_amount = target.qty * flt(source.base_rate)
        target.deliver_as_qty = source_parent.deliver_as_qty

    target_doc = get_mapped_doc(
        "Sales Order",
        so.name,
        {
            "Sales Order": {
                "doctype": "Delivery Note",
                "validation": {"docstatus": ["=", 1]},
            },
            "Sales Order Item": {
                "doctype": "Delivery Note Item",
                "field_map": {
                    "name": "so_detail",
                    "parent": "against_sales_order",
                    "rate": "rate",
                },
                "postprocess": update_item,
            },
            # Same as ERPNext's Create → Delivery Note: bring the Sales
            # Order's taxes and charges (freight, loading, GST) along.
            "Sales Taxes and Charges": {
                "doctype": "Sales Taxes and Charges",
                "reset_value": True,
            },
        },
        target_doc,
    )

    target_doc.items = []

    if for_reserved_stock:
        sre_list = get_sre_details_for_voucher("Sales Order", source_name)
        # Team feedback 7, Q5: stock of a QC line still in Quality Inspection
        # is not accepted yet; validate would refuse the note with it.
        sre_list = [sre for sre in sre_list or [] if not _under_inspection(sre)]

        so_items = {d.name: d for d in so.items}

        # Batch reservations: one row per Sales Order line + warehouse +
        # length, batches oldest first behind it (team, Nov 2026). Rows keep
        # the Sales Order line order.
        batch_sres_by_line = {}
        for sre in sre_list:
            if selected_sre and sre.voucher_detail_no not in selected_sre:
                continue
            if sre.reservation_based_on != "Serial and Batch":
                continue
            if flt(sre.reserved_qty) - flt(sre.delivered_qty) <= 0:
                continue
            batch_sres_by_line.setdefault(sre.voucher_detail_no, []).append(sre.name)

        for so_item in so.items:
            sre_names = batch_sres_by_line.get(so_item.name)
            if not sre_names:
                continue
            groups = _so_line_length_groups(so.name, so_item.name, sre_names=sre_names)
            for dn_item in _dn_items_for_length_groups(so, so_item, groups):
                target_doc.append("items", dn_item)

        for sre in sre_list:

            if selected_sre and sre.voucher_detail_no not in selected_sre:
                continue

            # Batch reservations were added above, grouped by length.
            if sre.reservation_based_on == "Serial and Batch":
                continue

            so_item = so_items.get(sre.voucher_detail_no)
            if not so_item:
                continue

            available_reserved = flt(sre.reserved_qty) - flt(sre.delivered_qty)
            if available_reserved <= 0:
                continue

            dn_item = get_mapped_doc(
                "Sales Order Item",
                so_item.name,
                {
                    "Sales Order Item": {
                        "doctype": "Delivery Note Item",
                        "field_map": {
                            "name": "so_detail",
                            "parent": "against_sales_order",
                            "rate": "rate",
                        },
                    }
                },
                ignore_permissions=True,
            )

            # qty from undelivered reserved stock for this SRE (previous flow,
            # restored Nov 2026). Pcs × Length × SW goes to SW Qty only.
            dn_item.qty = available_reserved / flt(dn_item.conversion_factor or 1)
            dn_item.warehouse = sre.warehouse
            dn_item.custom_deliver_as_qty = so.deliver_as_qty
            _fill_dn_item_branch(dn_item, so, so_item)
            _apply_reserved_dims_to_dn_item(dn_item, so_item, sre)
            _set_dn_assorted_length_from_sre(dn_item, sre.name, override=True)
            if frappe.get_meta("Delivery Note Item").has_field("sw_qty"):
                dn_item.sw_qty = _dn_sw_qty(dn_item)
            if sre.reservation_based_on == "Serial and Batch":
                dn_item.serial_and_batch_bundle = get_ssb_bundle_for_voucher_from_sre(sre)
                if dn_item.serial_and_batch_bundle:
                    # Do not stamp batch_no when a bundle is present — ERPNext
                    # treats batch_no + serial_and_batch_bundle as conflicting
                    # and may rebuild the bundle on submit.
                    if hasattr(dn_item, "batch_no"):
                        dn_item.batch_no = None
                    bundle_entries = frappe.get_all(
                        "Serial and Batch Entry",
                        filters={
                            "parent": dn_item.serial_and_batch_bundle,
                            "parenttype": "Serial and Batch Bundle",
                        },
                        fields=["batch_no", "qty", "length"],
                    )
                    sync_dn_item_length_from_entries(
                        dn_item, bundle_entries, dn_item.so_detail
                    )

            if frappe.get_meta("Delivery Note Item").has_field("custom_sre"):
                dn_item.custom_sre = sre.name

            target_doc.append("items", dn_item)

    set_missing_values(so, target_doc)

    # set_missing_values can restamp SO nominal warehouse on every row.
    # Re-pin from custom_sre so FG + For Mill EXTRA rows stay distinct.
    _restore_dn_warehouses_from_custom_sre(target_doc)

    # Remap idx 1..n — mapped SO Item idx is reused across SRE splits.
    for i, row in enumerate(target_doc.get("items") or [], start=1):
        row.idx = i

    return target_doc


def _restore_dn_warehouses_from_custom_sre(dn_doc):
    """After mapping / set_missing_values, warehouse must match custom_sre."""
    meta_has_sre = frappe.get_meta("Delivery Note Item").has_field("custom_sre")
    if not meta_has_sre:
        return
    for item in dn_doc.get("items") or []:
        sre_name = item.get("custom_sre") if hasattr(item, "get") else getattr(item, "custom_sre", None)
        if not sre_name:
            continue
        wh = frappe.db.get_value("Stock Reservation Entry", sre_name, "warehouse")
        if wh and item.warehouse != wh:
            item.warehouse = wh

@frappe.whitelist()
def make_delivery_note_from_si(source_name, target_doc=None):
    si = frappe.get_doc("Sales Invoice", source_name)

    def set_missing_values(source, target):
        target.run_method("set_missing_values")
        target.run_method("calculate_taxes_and_totals")
        target.run_method("set_use_serial_batch_fields")
        make_packing_list(target)

    def update_item(source, target, source_parent):
        target.qty = flt(source.qty)
        target.invoice_qty = flt(source.qty)
        target.amount = target.qty * flt(source.rate)
        target.custom_deliver_as_qty = cint(source_parent.deliver_as_qty)
        # Deliberately leave batch_no / warehouse blank here.
        # populate_missing_batch_bundle_from_si (existing logic) fills
        # these in on save once si_detail/against_sales_invoice are set.
        target.batch_no = None
        target.warehouse = None

        # Preserve SO linkage when this SI line itself originated from a
        # Sales Order (core ERPNext stamps sales_order/so_detail on the
        # Sales Invoice Item in that case) — without this, DN cancel and
        # SO status/reservation sync (cancel_stock_reservations_from_so,
        # update_sales_order_quantities_on_cancel) silently no-op since
        # they key entirely off against_sales_order/so_detail.
        if source.get("sales_order") and source.get("so_detail"):
            target.against_sales_order = source.sales_order
            target.so_detail = source.so_detail

    target_doc = get_mapped_doc(
        "Sales Invoice",
        si.name,
        {
            "Sales Invoice": {
                "doctype": "Delivery Note",
                "validation": {"docstatus": ["=", 1]},
            },
            "Sales Invoice Item": {
                "doctype": "Delivery Note Item",
                "field_map": {
                    "name": "si_detail",
                    "parent": "against_sales_invoice",
                    "rate": "rate",
                },
                "postprocess": update_item,
            },
        },
        target_doc,
        set_missing_values,
    )

    return target_doc
    
import frappe
import json
from frappe.utils import flt, cstr


@frappe.whitelist()
def get_sales_order_items_for_selector(filters=None):

    if isinstance(filters, str):
        filters = json.loads(filters)

    filters = filters or {}

    so_filters = [["docstatus", "=", 1]]

    for key, val in filters.items():
        if key in ("dynamic_filters", "project", "po_no"):
            continue

        if val:
            if isinstance(val, list) and len(val) == 2:
                so_filters.append([key, val[0], val[1]])
            else:
                so_filters.append([key, "=", val])

    if filters.get("project"):
        so_filters.append(["project", "=", filters.get("project")])

    if filters.get("po_no"):
        so_filters.append(["po_no", "like", f"%{filters['po_no']}%"])

    dynamic_filters = filters.get("dynamic_filters")

    if dynamic_filters:
        if isinstance(dynamic_filters, str):
            dynamic_filters = json.loads(dynamic_filters)

        for df in dynamic_filters:
            if len(df) >= 4:
                fieldname = df[1]
                operator = df[2]
                value = df[3]

                if operator == "Between" and isinstance(value, str) and " to " in value:
                    value = value.split(" to ")

                so_filters.append([fieldname, operator, value])

    sales_orders = frappe.get_all(
        "Sales Order",
        fields=["name", "customer", "transaction_date", "currency", "company", "po_no"],
        filters=so_filters,
        order_by="transaction_date desc",
    )

    if not sales_orders:
        return []

    so_names = [d.name for d in sales_orders]
    so_map = {d.name: d for d in sales_orders}

    optional_soi_cols = []
    for col in ("pieces", "length_size", "assorted_length", "description"):
        if frappe.db.has_column("Sales Order Item", col):
            optional_soi_cols.append(f"soi.{col}")
        else:
            optional_soi_cols.append(f"NULL AS {col}")

    section_weight_sel = (
        "item.weight_per_meter AS section_weight"
        if frappe.db.has_column("Item", "weight_per_meter")
        else "0 AS section_weight"
    )

    items = frappe.db.sql(
        f"""
        SELECT
            soi.name,
            soi.parent,
            soi.item_code,
            soi.item_name,
            soi.qty,
            soi.delivered_qty,
            soi.rate,
            soi.amount,
            soi.uom,
            {", ".join(optional_soi_cols)},
            {section_weight_sel}
        FROM `tabSales Order Item` soi
        LEFT JOIN `tabItem` item
            ON item.name = soi.item_code
        WHERE soi.parent IN %(so_names)s
        ORDER BY soi.parent ASC, soi.idx ASC
        """,
        {"so_names": so_names},
        as_dict=True,
    )

    reservation_rows = frappe.db.sql(
        """
        SELECT
            sre.voucher_detail_no,
            SUM(sre.reserved_qty - sre.delivered_qty) AS reserved_qty
        FROM `tabStock Reservation Entry` sre
        WHERE sre.docstatus = 1
        AND sre.voucher_type = 'Sales Order'
        AND sre.status IN ('Reserved', 'Partially Reserved','Partially Delivered')
        AND (%(company)s IS NULL OR sre.company = %(company)s)
        GROUP BY sre.voucher_detail_no
        """,
        {"company": filters.get("company")},
        as_dict=True,
    )

    reservation_map = {
        r.voucher_detail_no: flt(r.reserved_qty) for r in reservation_rows
    }

    rows = []

    for row in items:

        # A line is offered when it has reserved stock left to deliver, also
        # when it is already fully delivered: team answer 4.2 lets the
        # Batch-wise Reservation Tool reserve the order's 20 % on such lines,
        # and this picker is how the team delivers a reservation. The same
        # holds for a fully delivered order, To Bill or Completed (team
        # feedback 7, BWRT 4); the form no longer sends a per_delivered limit.
        pending_qty = max(flt(row.qty) - flt(row.delivered_qty), 0)

        so = so_map.get(row.parent) or {}

        reserved_qty = flt(reservation_map.get(row.name, 0))
        if reserved_qty <= 0:
            continue

        rows.append(
            {
                "name": row.name,
                "parent": row.parent,
                "customer": so.get("customer"),
                "transaction_date": so.get("transaction_date"),
                "company": so.get("company"),
                "item_code": row.item_code,
                "item_name": row.item_name,
                "qty": flt(row.qty),
                "pending_qty": pending_qty,
                "reserved_qty": reserved_qty,
                "uom": row.uom,
                "pieces": row.pieces,
                "length": row.length_size,
                "section_weight": flt(row.section_weight),
                "po_no": so.get("po_no"),
                "assorted_length": row.assorted_length,
                "description": row.description,
            }
        )

    return rows


RELEASED_SRE_COMMENT_PREFIX = "MADHAV_DN_RELEASED_SRE::"
# A cancelled note's release record is kept under this prefix (2 Dec 2026), so
# the Leftover Weight Audit still shows the release and its restore. It was
# deleted before, which erased the release from the audit.
RESTORED_SRE_COMMENT_PREFIX = "MADHAV_DN_RESTORED_SRE::"


def _release_leftover_on_sre(sre_name, keep=None):
    """Trim one Partially Delivered SRE down to what was delivered.

    ``keep`` ({batch entry name: (qty, pieces)}) leaves those entries at the
    given qty and bar count instead (whole extra bars the order's 20 % can
    still take, team feedback 7 Q7); pieces None leaves the count as it is.

    Returns the pre-trim values so the change can be reversed exactly, or None
    when nothing is left over (or nothing was released)."""
    keep = keep or {}
    sre = frappe.db.get_value(
        "Stock Reservation Entry", sre_name, ["reserved_qty", "delivered_qty"], as_dict=True
    )
    if not sre or flt(sre.reserved_qty) - flt(sre.delivered_qty) <= 1e-9:
        return None

    entries = []
    released_total = 0.0
    for e in frappe.get_all(
        "Serial and Batch Entry",
        filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
        fields=["name", "qty", "delivered_qty", "batch_no", "pieces"],
    ):
        if flt(e.qty) <= flt(e.delivered_qty):
            continue
        new_qty, new_pieces = keep.get(e.name, (flt(e.delivered_qty), None))
        new_qty = max(flt(e.delivered_qty), min(flt(new_qty), flt(e.qty)))
        if flt(e.qty) - new_qty <= 1e-9:
            continue
        # batch and released weight are kept so the Leftover Weight Audit
        # does not depend on the reservation's state later.
        rec = {
            "name": e.name, "qty": flt(e.qty), "batch_no": e.batch_no,
            "released": flt(e.qty) - new_qty,
        }
        frappe.db.set_value(
            "Serial and Batch Entry", e.name, "qty", new_qty,
            update_modified=False,
        )
        if new_pieces is not None and cint(new_pieces) != cint(flt(e.pieces)):
            rec["pieces"] = flt(e.pieces)
            frappe.db.set_value(
                "Serial and Batch Entry", e.name, "pieces", cint(new_pieces),
                update_modified=False,
            )
        released_total += flt(e.qty) - new_qty
        entries.append(rec)

    if not entries:
        return None
    frappe.db.set_value(
        "Stock Reservation Entry", sre_name, "reserved_qty",
        max(flt(sre.delivered_qty), flt(sre.reserved_qty) - released_total),
        update_modified=False,
    )
    _refresh_sre_totals(sre_name)
    return {"sre": sre_name, "reserved_qty": flt(sre.reserved_qty), "entries": entries}


def _refresh_sre_totals(sre_name):
    sre = frappe.get_doc("Stock Reservation Entry", sre_name)
    sre.update_status()
    sre.update_reserved_stock_in_bin()
    sre.update_reserved_qty_in_voucher()


def _stuck_sres_for_so_line(so_detail):
    """Partially Delivered SREs on a Sales Order line that is already fully
    delivered - their remainder can no longer be delivered through the SO."""
    soi = frappe.db.get_value(
        "Sales Order Item", so_detail,
        ["parent", "stock_qty", "delivered_qty", "conversion_factor"], as_dict=True,
    )
    if not soi or frappe.db.get_value("Sales Order", soi.parent, "docstatus") != 1:
        return []
    delivered_stock = flt(soi.delivered_qty) * (flt(soi.conversion_factor) or 1)
    if delivered_stock + 1e-6 < flt(soi.stock_qty):
        return []
    return frappe.get_all(
        "Stock Reservation Entry",
        filters={
            "voucher_type": "Sales Order",
            "voucher_no": soi.parent,
            "voucher_detail_no": so_detail,
            "docstatus": 1,
            "status": "Partially Delivered",
        },
        pluck="name",
    )


def _sres_with_all_bars_delivered(so_detail):
    """Partially Delivered SREs of a line whose reserved bars have all been delivered.

    Team feedback 4 (26 Nov 2026), SO MU-SO26-00626 / DCA/26-27/1592: a
    Deliver-as-Qty note took all 3 bars of MAT-SRE-2026-04081 at 0.98 of its
    1.000 t. The 0.02 t stayed reserved with no bar behind it: the Production
    Plan then offered 7.990 t / 18.94 pcs and the reservation tool showed the
    3 delivered bars as reserved. A batch's bars are all delivered when the
    line's submitted notes (less returns) took at least as many bars of that
    batch as the line's reservations held; the weight left is not stock any
    note of this line can still take.
    """
    sres = frappe.db.sql(
        """
        select sre.name, sre.warehouse, sbe.batch_no, sbe.qty, ifnull(sbe.delivered_qty, 0) as delivered_qty,
            ifnull(sbe.pieces, 0) as pieces, sre.status
        from `tabStock Reservation Entry` sre
        inner join `tabSerial and Batch Entry` sbe
            on sbe.parent = sre.name and sbe.parenttype = 'Stock Reservation Entry'
        where sre.voucher_type = 'Sales Order' and sre.voucher_detail_no = %s
            and sre.docstatus = 1 and sre.reservation_based_on = 'Serial and Batch'
            and sre.status not in ('Cancelled')
        """,
        so_detail,
        as_dict=True,
    )
    if not any(r.status == "Partially Delivered" for r in sres):
        return []

    reserved_bars = {}
    for r in sres:
        key = (r.warehouse, r.batch_no)
        reserved_bars[key] = reserved_bars.get(key, 0) + cint(flt(r.pieces))

    delivered_bars = _delivered_bars_on_line(so_detail)

    out = []
    by_sre = {}
    for r in sres:
        if r.status != "Partially Delivered" or flt(r.qty) - flt(r.delivered_qty) <= 1e-9:
            continue
        key = (r.warehouse, r.batch_no)
        done = reserved_bars.get(key, 0) > 0 and delivered_bars.get(key, 0) >= reserved_bars[key]
        by_sre[r.name] = by_sre.get(r.name, True) and done
    for name, done in by_sre.items():
        if done:
            out.append(name)
    return out


def _delivered_bars_on_line(so_detail):
    """{(warehouse, batch_no): bars} the line's submitted notes took, less returns."""
    delivered_bars = {}
    for d in frappe.db.sql(
        """
        select ifnull(sbe.warehouse, dni.warehouse) as warehouse, sbe.batch_no,
            sum(case when dn.is_return = 1 then -abs(ifnull(sbe.pieces, 0)) else abs(ifnull(sbe.pieces, 0)) end) as pieces
        from `tabDelivery Note Item` dni
        inner join `tabDelivery Note` dn on dn.name = dni.parent
        inner join `tabSerial and Batch Entry` sbe
            on sbe.parent = dni.serial_and_batch_bundle and sbe.parenttype = 'Serial and Batch Bundle'
        where dni.so_detail = %s and dn.docstatus = 1
        group by ifnull(sbe.warehouse, dni.warehouse), sbe.batch_no
        """,
        so_detail,
        as_dict=True,
    ):
        delivered_bars[(d.warehouse, d.batch_no)] = cint(flt(d.pieces))
    return delivered_bars


def _whole_bars_left(so_detail, sre_names):
    """Undelivered whole bars on these SREs of one order line.

    Returns [{sre, entry, so_detail, delivered_qty, pieces, left_qty, left_bars}]
    for every open batch entry that still holds bars: the line's
    reservations of a batch held more bars than its notes (less returns)
    took. The weight per bar is the entry's undelivered weight over its
    undelivered bars. Entries with weight but no bar left are not listed.
    """
    if not sre_names:
        return []
    rows = frappe.db.sql(
        """
        select sre.name as sre, sre.warehouse, sre.creation, sbe.name as entry, sbe.idx, sbe.batch_no,
            sbe.qty, ifnull(sbe.delivered_qty, 0) as delivered_qty, ifnull(sbe.pieces, 0) as pieces
        from `tabStock Reservation Entry` sre
        inner join `tabSerial and Batch Entry` sbe
            on sbe.parent = sre.name and sbe.parenttype = 'Stock Reservation Entry'
        where sre.voucher_type = 'Sales Order' and sre.voucher_detail_no = %(line)s
            and sre.docstatus = 1 and sre.reservation_based_on = 'Serial and Batch'
            and sre.status not in ('Cancelled')
        order by sre.creation, sre.name, sbe.idx
        """,
        {"line": so_detail},
        as_dict=True,
    )
    reserved_bars = {}
    for r in rows:
        key = (r.warehouse, r.batch_no)
        reserved_bars[key] = reserved_bars.get(key, 0) + cint(flt(r.pieces))
    delivered_bars = _delivered_bars_on_line(so_detail)
    bars_left = {
        key: max(0, n - delivered_bars.get(key, 0)) for key, n in reserved_bars.items()
    }

    out = []
    for r in rows:
        left_qty = flt(r.qty) - flt(r.delivered_qty)
        if r.sre not in sre_names or left_qty <= 1e-9:
            continue
        key = (r.warehouse, r.batch_no)
        left_bars = min(cint(flt(r.pieces)), bars_left.get(key, 0))
        if left_bars <= 0:
            continue
        bars_left[key] -= left_bars
        out.append(frappe._dict(
            sre=r.sre, entry=r.entry, so_detail=so_detail, delivered_qty=flt(r.delivered_qty),
            pieces=cint(flt(r.pieces)), left_qty=left_qty, left_bars=left_bars,
        ))
    return out


def _open_reserved_by_line(sales_order):
    """{order line: reserved qty not yet delivered} over the order's open reservations (stock UOM)."""
    return {
        line: flt(qty)
        for line, qty in frappe.db.sql(
            """
            select voucher_detail_no, sum(reserved_qty - ifnull(delivered_qty, 0))
            from `tabStock Reservation Entry`
            where voucher_type = 'Sales Order' and voucher_no = %s and docstatus = 1
                and status not in ('Delivered', 'Cancelled')
            group by voucher_detail_no
            """,
            sales_order,
        )
    }


def plan_kept_extra_bars(sales_order, candidates, released_weight_by_line=None):
    """Which whole extra bars stay reserved to the order (team feedback 7, Q7).

    Team, 3 Dec 2026: an extra bar the mill made for an order stays reserved
    to it while the order's 20 % can still take it. "Can take" is the
    Delivery Note's own order-wide check (``_order_over_delivery_figures``):
    if every bar still reserved to the order were delivered, the order's
    lines would not go beyond their qty by more than its allowance.

    ``candidates`` are ``_whole_bars_left`` rows on fully delivered lines,
    oldest reservation first, so a bar kept earlier keeps its place.
    ``released_weight_by_line`` is weight the caller releases anyway (no
    bars behind it). Returns {entry name: bars kept}; 0 means release.
    """
    from math import floor

    if not candidates:
        return {}
    pct = flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance"))
    if pct <= 0:
        return {c.entry: 0 for c in candidates}

    extra = _open_reserved_by_line(sales_order)
    for line, qty in (released_weight_by_line or {}).items():
        extra[line] = flt(extra.get(line)) - flt(qty)
    for c in candidates:
        extra[c.so_detail] = flt(extra.get(c.so_detail)) - flt(c.left_qty)
    figures = _order_over_delivery_figures(sales_order, extra, pct)
    if figures is None:
        return {c.entry: 0 for c in candidates}

    conversion = dict(frappe.db.sql(
        "select name, conversion_factor from `tabSales Order Item` where parent=%s", sales_order
    ))
    room = flt(figures.allowance) - flt(figures.excess) + 0.0005
    plan = {}
    for c in candidates:
        per_bar = flt(c.left_qty) / c.left_bars / (flt(conversion.get(c.so_detail)) or 1)
        kept = 0
        if per_bar > 0 and room > 0:
            kept = min(c.left_bars, int(floor(room / per_bar + 1e-9)))
        room -= kept * per_bar
        plan[c.entry] = kept
    return plan


def _fully_delivered_lines_with_open_bars(sales_order, exclude_lines):
    """Other lines of the order, fully delivered, whose Partially Delivered
    reservations still hold whole bars: {line: [sre names]}."""
    out = {}
    for line, sre_name in frappe.db.sql(
        """
        select voucher_detail_no, name from `tabStock Reservation Entry`
        where voucher_type = 'Sales Order' and voucher_no = %s and docstatus = 1
            and status = 'Partially Delivered'
        order by creation, name
        """,
        sales_order,
    ):
        if line in exclude_lines:
            continue
        out.setdefault(line, []).append(sre_name)
    result = {}
    for line, names in out.items():
        stuck = set(_stuck_sres_for_so_line(line))
        names = [n for n in names if n in stuck]
        if names:
            result[line] = names
    return result


def release_fully_delivered_so_reservations(doc):
    """Free over-production reservation left on a fully delivered SO line.

    FWO / Stock Transfer reserve the ACTUAL produced qty (e.g. 5.4 against an
    SO line of 5). Once a Delivery Note delivers the SO line in full, the
    remaining 0.4 stays "Partially Delivered" on the SRE: core
    make_delivery_note only maps undelivered SO qty, so no later Delivery Note
    can pick it up, and closing the Sales Order does not release a partially
    delivered SRE either. The batch stock stayed locked as reserved for good.

    Team feedback 7 (Q7, 3 Dec 2026): whole extra bars stay reserved to the
    order while the order's 20 % can still take them (a later note can
    deliver them within the 20 %, answer 4.2); only bars it cannot take are
    released, and weight with no bar behind it is released as before. Each
    note looks again at the bars kept on the order's other fully delivered
    lines, so a bar is released once later deliveries have used the 20 %.

    Only lines that are fully delivered are touched, and what was released is
    recorded on this Delivery Note so cancelling it restores the reservation
    exactly.
    """
    if getattr(doc, "is_return", 0):
        return

    note_lines = {r.so_detail for r in doc.items if r.so_detail}
    work = []  # (so_detail, sre_name, own line of the note)
    for so_detail in note_lines:
        stuck = list(_stuck_sres_for_so_line(so_detail))
        names = stuck + [n for n in _sres_with_all_bars_delivered(so_detail) if n not in stuck]
        for sre_name in names:
            work.append((so_detail, sre_name, True))

    # Whole bars left on the note's fully delivered lines, and on the order's
    # other fully delivered lines (bars kept by an earlier note).
    keep = {}  # sre -> {entry: (qty, pieces)}
    orders = {}
    for so_detail in note_lines:
        so = frappe.db.get_value("Sales Order Item", so_detail, "parent")
        if so:
            orders.setdefault(so, set()).add(so_detail)
    for so, lines in orders.items():
        candidates = []
        released_weight = {}
        for so_detail in lines:
            stuck = set(_stuck_sres_for_so_line(so_detail))
            bars = _whole_bars_left(so_detail, stuck)
            candidates += bars
            with_bars = {b.entry for b in bars}
            for sre_name in [n for d, n, _own in work if d == so_detail]:
                for e in frappe.get_all(
                    "Serial and Batch Entry",
                    filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
                    fields=["name", "qty", "delivered_qty"],
                ):
                    if e.name not in with_bars and flt(e.qty) > flt(e.delivered_qty):
                        released_weight[so_detail] = (
                            flt(released_weight.get(so_detail)) + flt(e.qty) - flt(e.delivered_qty)
                        )
        for line, names in _fully_delivered_lines_with_open_bars(so, lines).items():
            bars = _whole_bars_left(line, set(names))
            candidates += bars
            for sre_name in {b.sre for b in bars}:
                work.append((line, sre_name, False))
        if not candidates:
            continue
        candidates.sort(key=lambda c: (
            frappe.db.get_value("Stock Reservation Entry", c.sre, "creation"), c.sre, c.entry))
        plan = plan_kept_extra_bars(so, candidates, released_weight)
        for c in candidates:
            kept = cint(plan.get(c.entry))
            if kept <= 0:
                continue
            per_bar = flt(c.left_qty) / c.left_bars
            if kept >= c.left_bars:
                keep.setdefault(c.sre, {})[c.entry] = (flt(c.delivered_qty) + flt(c.left_qty), None)
            else:
                keep.setdefault(c.sre, {})[c.entry] = (
                    flt(c.delivered_qty + kept * per_bar, 6), c.pieces - (c.left_bars - kept)
                )
        # Other lines: only their whole bars are looked at; weight with no
        # bar behind it stays as it is there.
        for line, sre_name, own in work:
            if own or line not in {c.so_detail for c in candidates}:
                continue
            bar_entries = {c.entry for c in candidates if c.sre == sre_name}
            for e in frappe.get_all(
                "Serial and Batch Entry",
                filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
                fields=["name", "qty"],
            ):
                if e.name not in bar_entries:
                    keep.setdefault(sre_name, {})[e.name] = (flt(e.qty), None)

    released = []
    planned_by_line = {}
    seen = set()
    for so_detail, sre_name, _own in work:
        if sre_name in seen:
            continue
        seen.add(sre_name)
        rec = (
            _release_leftover_on_sre(sre_name, keep=keep[sre_name])
            if keep.get(sre_name) else _release_leftover_on_sre(sre_name)
        )
        if rec:
            if so_detail not in planned_by_line:
                planned_by_line[so_detail] = _line_planned_qty(so_detail)
            # The line's plan at release: on cancel, a plan made later may
            # have taken this weight (team feedback 5).
            rec.update({"so_detail": so_detail, "planned": planned_by_line[so_detail]})
            released.append(rec)

    if released:
        frappe.get_doc({
            "doctype": "Comment",
            "comment_type": "Info",
            "reference_doctype": "Delivery Note",
            "reference_name": doc.name,
            "content": RELEASED_SRE_COMMENT_PREFIX + json.dumps(released),
        }).insert(ignore_permissions=True)
        from madhav.madhav.utils.reservation_release_log import ALL_BARS_DELIVERED, log_releases

        log_releases(released, "Delivery Note", doc.name, ALL_BARS_DELIVERED)


def restore_released_so_reservations(doc):
    """Undo release_fully_delivered_so_reservations for a cancelled DN.

    Returns what was put back per SRE batch entry, for
    ``keep_released_weight_taken_by_later_plans`` once the cancel is done.
    """
    restored = []
    comments = frappe.get_all(
        "Comment",
        filters={
            "reference_doctype": "Delivery Note",
            "reference_name": doc.name,
            "content": ["like", RELEASED_SRE_COMMENT_PREFIX + "%"],
        },
        fields=["name", "content"],
    )
    for c in comments:
        try:
            records = json.loads(c.content[len(RELEASED_SRE_COMMENT_PREFIX):])
        except Exception:
            continue
        for rec in records:
            if not frappe.db.exists("Stock Reservation Entry", {"name": rec["sre"], "docstatus": 1}):
                continue
            entries = []
            for e in rec.get("entries") or []:
                current = frappe.db.get_value("Serial and Batch Entry", e["name"], ["qty", "batch_no"], as_dict=True)
                if current is None:
                    continue
                # Records written before 2 Dec 2026 lack these two.
                e.setdefault("batch_no", current.batch_no)
                e.setdefault("released", flt(e["qty"]) - flt(current.qty))
                current = current.qty
                frappe.db.set_value(
                    "Serial and Batch Entry", e["name"], "qty", flt(e["qty"]),
                    update_modified=False,
                )
                if e.get("pieces") is not None:
                    # Some bars were kept reserved, so the bar count was lowered.
                    frappe.db.set_value(
                        "Serial and Batch Entry", e["name"], "pieces", flt(e["pieces"]),
                        update_modified=False,
                    )
                if flt(e["qty"]) - flt(current) > 1e-9:
                    entries.append({"name": e["name"], "qty": flt(e["qty"]) - flt(current)})
            frappe.db.set_value(
                "Stock Reservation Entry", rec["sre"], "reserved_qty", flt(rec["reserved_qty"]),
                update_modified=False,
            )
            _refresh_sre_totals(rec["sre"])
            if rec.get("so_detail") and rec.get("planned") is not None and entries:
                restored.append({
                    "sre": rec["sre"], "so_detail": rec["so_detail"],
                    "planned": flt(rec["planned"]), "entries": entries,
                })
        frappe.db.set_value(
            "Comment", c.name, "content", RESTORED_SRE_COMMENT_PREFIX + json.dumps(records),
        )
    if comments:
        from madhav.madhav.utils.reservation_release_log import mark_restored

        mark_restored("Delivery Note", doc.name)
    return restored


def _line_planned_qty(so_detail):
    from madhav.madhav.override.production_plan import line_plan_figures

    return line_plan_figures(so_detail).planned


def keep_released_weight_taken_by_later_plans(doc, restored):
    """Do not put back released leftover weight that a later plan has taken.

    Team feedback 5 (30 Nov 2026), SO MU-SO26-00626: a note released the
    0.01 t its bars did not weigh, a Production Plan then planned 8.01 t
    (including that 0.01), and cancelling the note put the full reservation
    back - the 0.01 t was counted twice, in the plan and in the reservation.

    Runs at the end of the cancel, when the line's deliveries and
    reservations are back to what they were before the note. Bars always
    come back reserved; only weight is held back, and only up to:
    - what was released and put back by this cancel,
    - how much the line's effective plan grew since the release, and
    - how far the line is now over its order.
    """
    if not restored:
        return
    from madhav.madhav.override.production_plan import line_plan_figures

    held_back = []
    by_line = {}
    for rec in restored:
        by_line.setdefault(rec["so_detail"], []).append(rec)
    for so_detail, recs in by_line.items():
        figures = line_plan_figures(so_detail)
        over = max(0.0, -flt(figures.uncovered))
        grown = max(0.0, flt(figures.planned) - min(flt(r["planned"]) for r in recs))
        to_hold = flt(min(over, grown), 6)
        if to_hold <= 1e-6:
            continue
        for rec in recs:
            if to_hold <= 1e-6:
                break
            taken = 0.0
            taken_entries = []
            for e in rec["entries"]:
                row = frappe.db.get_value(
                    "Serial and Batch Entry", e["name"], ["qty", "delivered_qty", "batch_no"], as_dict=True
                )
                if not row:
                    continue
                take = flt(min(to_hold - taken, flt(e["qty"]), flt(row.qty) - flt(row.delivered_qty)), 6)
                if take <= 1e-9:
                    continue
                frappe.db.set_value(
                    "Serial and Batch Entry", e["name"], "qty", flt(row.qty) - take,
                    update_modified=False,
                )
                taken += take
                taken_entries.append(
                    {"name": e["name"], "qty": flt(row.qty), "batch_no": row.batch_no, "released": take}
                )
            if taken <= 1e-9:
                continue
            from madhav.madhav.utils.reservation_release_log import PLANNED_AFTER, log_releases

            log_releases(
                [{"sre": rec["sre"], "so_detail": so_detail, "entries": taken_entries}],
                "Delivery Note", doc.name, PLANNED_AFTER,
            )
            reserved = flt(frappe.db.get_value("Stock Reservation Entry", rec["sre"], "reserved_qty"))
            frappe.db.set_value(
                "Stock Reservation Entry", rec["sre"], "reserved_qty", flt(reserved - taken, 6),
                update_modified=False,
            )
            _refresh_sre_totals(rec["sre"])
            to_hold = flt(to_hold - taken, 6)
            held_back.append((rec["sre"], taken))

    if held_back:
        text = ", ".join(f"{flt(q, 3)} t on {sre}" for sre, q in held_back)
        frappe.get_doc({
            "doctype": "Comment",
            "comment_type": "Info",
            "reference_doctype": "Delivery Note",
            "reference_name": doc.name,
            "content": _(
                "Not reserved again on cancel: {0}. A Production Plan made after this note "
                "already planned that weight; it stays free on the batch."
            ).format(text),
        }).insert(ignore_permissions=True)
        frappe.msgprint(
            _(
                "The bars are reserved again. Leftover weight not reserved again: {0}, "
                "because a Production Plan made after this note already planned it."
            ).format(text),
            alert=True,
        )


@frappe.whitelist()
def release_stuck_reservations_on_delivered_so_lines(dry_run=1):
    """One-off, opt-in cleanup for records created before this fix.

    Lists (dry_run=1) or releases (dry_run=0) the undeliverable remainder of
    Partially Delivered SREs whose Sales Order line is already fully delivered.
    Not registered as a patch: it changes reservation data, so it runs only
    when someone calls it deliberately.
    """
    frappe.only_for("System Manager")
    dry_run = cint(dry_run)
    lines = frappe.db.sql_list(
        """
        select distinct voucher_detail_no from `tabStock Reservation Entry`
        where voucher_type = 'Sales Order' and docstatus = 1
          and status = 'Partially Delivered'
        """
    )
    out = []
    for so_detail in lines:
        for sre_name in _stuck_sres_for_so_line(so_detail):
            v = frappe.db.get_value(
                "Stock Reservation Entry", sre_name,
                ["voucher_no", "reserved_qty", "delivered_qty"], as_dict=True,
            )
            row = {"sre": sre_name, "sales_order": v.voucher_no,
                   "leftover": flt(v.reserved_qty) - flt(v.delivered_qty)}
            if not dry_run:
                from madhav.madhav.utils.reservation_release_log import CLEANUP, log_releases

                log_releases(
                    [_release_leftover_on_sre(sre_name)], "Stock Reservation Entry", sre_name, CLEANUP
                )
            out.append(row)
    if not dry_run:
        frappe.db.commit()
    return out


# ── Round 4 (team, Nov 2026): one row per item + length, oldest batch first ──
#
# Get Items From → Sales Order used to add one row per reservation, so one
# Sales Order line came in as several rows of the same length. Rows are now
# built per warehouse + length; the batches stay behind the row in its Serial
# and Batch Bundle, oldest first. When the user lowers Pieces (or Qty) on a
# draft, the bundle is rebuilt from the oldest batch first, and what is not
# taken stays reserved for the Sales Order line.

RESERVED_POOL_FIELD = "custom_reserved_batch_pool"


def _dn_item_has_field(fieldname):
    return bool(frappe.get_meta("Delivery Note Item").has_field(fieldname))


def _make_dn_bundle_from_allocations(item_code, warehouse, allocations):
    """New outward draft bundle for a Delivery Note row, entries oldest first."""
    entries = [a for a in allocations if flt(a.get("take_qty")) > 0]
    if not entries:
        return None
    bundle = frappe.new_doc("Serial and Batch Bundle")
    bundle.item_code = item_code
    bundle.warehouse = warehouse
    bundle.voucher_type = "Delivery Note"
    bundle.type_of_transaction = "Outward"
    bundle.has_batch_no = 1
    bundle.posting_date = nowdate()
    bundle.posting_time = nowtime()
    for a in entries:
        bundle.append(
            "entries",
            {
                "batch_no": a.get("batch_no"),
                "qty": -abs(flt(a.get("take_qty"))),
                "warehouse": a.get("warehouse") or warehouse,
                "pieces": cint(a.get("take_pieces")),
                "length": flt(a.get("length")),
                "section_weight": flt(a.get("section_weight")),
            },
        )
    bundle.total_qty = -sum(abs(flt(a.get("take_qty"))) for a in entries)
    bundle.flags.ignore_permissions = True
    bundle.insert(ignore_permissions=True)
    return bundle.name


def _stamp_length_group_on_dn_item(dn_item, so_item, group, total_qty, total_pieces):
    """Length, pieces, section weight and display fields for one length group."""
    so_length = flt(so_item.get("length_size"))
    if so_length and hasattr(dn_item, "length_sizeso"):
        dn_item.length_sizeso = so_length
    length = flt(group.get("length")) or so_length
    if length and hasattr(dn_item, "length_size"):
        dn_item.length_size = length
    if length and hasattr(dn_item, "average_length"):
        dn_item.average_length = length
    if hasattr(dn_item, "pieces"):
        dn_item.pieces = cint(total_pieces)
    if hasattr(dn_item, "lengthpieces_so") and total_pieces:
        dn_item.lengthpieces_so = cint(total_pieces)

    # The batches' own section weight (team feedback 3), else as before.
    section_weight = batch_section_weight(
        [(e.get("batch_no"), e.get("pieces"), flt(e.get("length")) or length) for e in group["entries"]]
    )
    if not section_weight:
        section_weight = flt(so_item.get("section_weight"))
    if not section_weight:
        section_weight = next(
            (flt(e.get("section_weight")) for e in group["entries"] if flt(e.get("section_weight"))),
            0,
        )
    if not section_weight and so_item.get("item_code"):
        section_weight = flt(
            frappe.db.get_value("Item", so_item.get("item_code"), "weight_per_meter") or 0
        )
    if hasattr(dn_item, "section_weight") and section_weight:
        dn_item.section_weight = section_weight

    assorted = group.get("assorted_length")
    if assorted and _dn_item_has_field("assorted_length"):
        df = frappe.get_meta("Delivery Note Item").get_field("assorted_length")
        if df.fieldtype != "Select" or assorted in (df.options or "").split("\n"):
            dn_item.assorted_length = assorted


def _fill_dn_item_branch(dn_item, so, so_item):
    """Branch on the row from the Sales Order line, else the Sales Order.

    Branch is a required accounting dimension when the note is submitted;
    Sales Order lines usually leave it blank and carry it on the header.
    """
    if not _dn_item_has_field("branch") or dn_item.get("branch"):
        return
    branch = so_item.get("branch") or getattr(so, "branch", None) or (
        so.get("branch") if hasattr(so, "get") else None
    )
    if branch:
        dn_item.branch = branch


def _dn_items_for_length_groups(so, so_item, groups):
    """Delivery Note Item rows, one per length group of one Sales Order line."""
    from madhav.madhav.utils.reserved_length_groups import pool_to_json

    rows = []
    for group in groups:
        allocations = [
            dict(e, take_qty=flt(e.get("qty")), take_pieces=cint(e.get("pieces")))
            for e in group["entries"]
        ]
        bundle_name = _make_dn_bundle_from_allocations(
            so_item.item_code, group["warehouse"], allocations
        )
        if not bundle_name:
            continue

        dn_item = get_mapped_doc(
            "Sales Order Item",
            so_item.name,
            {
                "Sales Order Item": {
                    "doctype": "Delivery Note Item",
                    "field_map": {
                        "name": "so_detail",
                        "parent": "against_sales_order",
                        "rate": "rate",
                    },
                }
            },
            ignore_permissions=True,
        )
        stock_qty = flt(group["qty"])
        dn_item.qty = stock_qty / flt(dn_item.conversion_factor or 1)
        dn_item.warehouse = group["warehouse"]
        dn_item.custom_deliver_as_qty = so.deliver_as_qty
        _fill_dn_item_branch(dn_item, so, so_item)
        dn_item.serial_and_batch_bundle = bundle_name
        if hasattr(dn_item, "batch_no"):
            dn_item.batch_no = None
        _stamp_length_group_on_dn_item(dn_item, so_item, group, stock_qty, group["pieces"])
        if _dn_item_has_field("sw_qty"):
            dn_item.sw_qty = _dn_sw_qty(dn_item)
        # One reservation behind the row: pin it (warehouse pin, cancel restore).
        # Several: leave it blank so submit matches every reservation by batch,
        # as the Create → Delivery Note merged bundle already does.
        if _dn_item_has_field("custom_sre") and len(group["sres"]) == 1:
            dn_item.custom_sre = group["sres"][0]
        if _dn_item_has_field(RESERVED_POOL_FIELD):
            dn_item.set(RESERVED_POOL_FIELD, pool_to_json(group["entries"]))
        rows.append(dn_item)
    return rows


def _so_line_length_groups(sales_order, so_detail, sre_names=None, warehouse=None):
    from madhav.madhav.utils.reserved_length_groups import (
        get_reserved_pool,
        group_pool_by_length,
    )

    pool = get_reserved_pool(sales_order, so_detail, warehouse=warehouse, sre_names=sre_names)
    return group_pool_by_length(pool)


def _row_reserved_pool(doc, item):
    """Open reserved batches this row may draw on, oldest first.

    The batches recorded when the row was fetched, else the batches already
    in its bundle; less what the note's other rows take from them.
    """
    from madhav.madhav.utils.reserved_length_groups import (
        get_reserved_pool,
        merge_entries_by_batch,
        pool_batches_from_json,
    )

    if not getattr(item, "against_sales_order", None) or not getattr(item, "so_detail", None):
        return []
    batch_nos = pool_batches_from_json(getattr(item, RESERVED_POOL_FIELD, None))
    bundle_name = getattr(item, "serial_and_batch_bundle", None)
    if not batch_nos and bundle_name:
        batch_nos = sorted(
            b
            for b in frappe.get_all(
                "Serial and Batch Entry",
                filters={"parent": bundle_name, "parenttype": "Serial and Batch Bundle"},
                pluck="batch_no",
            )
            or []
            if b
        )
    if not batch_nos:
        return []

    pool = merge_entries_by_batch(
        get_reserved_pool(
            item.against_sales_order,
            item.so_detail,
            warehouse=item.warehouse,
            batch_nos=batch_nos,
        )
    )
    if not pool:
        return []

    other_use = _other_rows_batch_use(doc, item) if doc is not None else {}
    out = []
    for entry in pool:
        used = flt(other_use.get((entry.get("warehouse") or item.warehouse, entry.get("batch_no"))))
        if used > 0:
            open_qty = flt(entry.get("qty"))
            left = max(0.0, open_qty - used)
            if open_qty > 0:
                entry["pieces"] = int(round(cint(entry.get("pieces")) * left / open_qty))
            entry["qty"] = left
        if flt(entry.get("qty")) > 0:
            out.append(entry)
    return out


def _keep_bars_new_weight(doc, item, entries, pool, new_qty, old_qty):
    """Allocations with each entry's bars unchanged and ``new_qty`` shared by weight.

    A batch may give more weight than is reserved for the line only from its
    free stock (the same rule as before), never from another order's stock.
    """
    pool_qty = {}
    for p in pool:
        key = (p.get("warehouse") or item.warehouse, p.get("batch_no"))
        pool_qty[key] = pool_qty.get(key, 0) + flt(p.get("qty"))
    other_use = None
    allocations = []
    left = flt(new_qty)
    for i, e in enumerate(entries):
        share = abs(flt(e.qty)) / old_qty if old_qty else 1.0 / len(entries)
        take = flt(left, 3) if i == len(entries) - 1 else flt(new_qty * share, 3)
        left -= take
        warehouse = getattr(e, "warehouse", None) or item.warehouse
        if take > flt(pool_qty.get((warehouse, e.batch_no))) + BUNDLE_QTY_TOLERANCE:
            if other_use is None:
                other_use = _other_rows_batch_use(doc, item)
            cap = flt(
                _row_batch_cap(item, warehouse, e.batch_no) - flt(other_use.get((warehouse, e.batch_no))), 3
            )
            if take > cap + BUNDLE_QTY_TOLERANCE:
                frappe.throw(
                    _(
                        "Row #{0}: Qty {1} for these {2} pieces is more than batch {3} can give this line "
                        "({4}: its reservation plus free stock). Lower the Qty, or reserve more stock first."
                    ).format(item.idx, flt(new_qty, 3), sum(cint(x.pieces) for x in entries),
                        frappe.bold(e.batch_no), cap),
                    title=_("Not enough reserved stock"),
                )
        allocations.append(
            {
                "batch_no": e.batch_no,
                "warehouse": warehouse,
                "take_qty": flt(take, 3),
                "take_pieces": cint(flt(e.pieces)),
                "length": flt(getattr(e, "length", 0)),
                "section_weight": flt(getattr(e, "section_weight", 0)),
            }
        )
    return allocations


def rebuild_row_bundle_fifo(doc, item, bundle=None):
    """Re-take a reserved row's batches oldest first after Pieces or Qty changed.

    Pieces changed → that many bars, oldest batch first; the weight follows.
    Otherwise Qty changed → the same bars at that weight (team feedback 4);
    a bundle without bar counts takes that weight oldest batch first.
    Returns True when the row was handled here (the caller then skips the
    proportional resize), False when the row has no reserved pool.
    """
    from madhav.madhav.utils.reserved_length_groups import (
        allocate_pieces_fifo,
        allocate_qty_fifo,
    )

    if cint(getattr(doc, "is_return", 0)) or not getattr(item, "serial_and_batch_bundle", None):
        return False
    pool = _row_reserved_pool(doc, item)
    if not pool:
        return False

    bundle = bundle or frappe.get_doc("Serial and Batch Bundle", item.serial_and_batch_bundle)
    if cint(bundle.docstatus) != 0:
        return False
    current = [e for e in bundle.entries if e.batch_no]
    bundle_qty = sum(abs(flt(e.qty)) for e in current)
    bundle_pieces = sum(cint(flt(e.pieces)) for e in current)
    row_pieces = cint(flt(getattr(item, "pieces", None)))
    row_stock_qty = flt(item.qty) * flt(item.conversion_factor or 1)

    # Pieces drive the rebuild only on rows fetched per length: older rows can
    # carry a display count that differs from the bundle (piece caps).
    pieces_changed = (
        bool(getattr(item, RESERVED_POOL_FIELD, None)) and row_pieces > 0 and row_pieces != bundle_pieces
    )
    qty_changed = row_stock_qty > 0 and abs(row_stock_qty - bundle_qty) > BUNDLE_QTY_TOLERANCE
    if not pieces_changed and not qty_changed:
        return True

    if pieces_changed:
        allocations, short = allocate_pieces_fifo(pool, row_pieces)
        short_qty = 0.0
        if short and allocations:
            last = allocations[-1]
            per_piece = (
                flt(last.get("qty")) / cint(last.get("pieces")) if cint(last.get("pieces")) else 0
            )
            short_qty = flt(short * per_piece, 3)
    elif bundle_pieces > 0:
        # Team feedback 4 (26 Nov 2026), DCA/26-27/1588: a typed Qty is the
        # weight of the same bars (63 stayed 63, not 58). Keep each batch's
        # bars and share the new weight over them.
        allocations = _keep_bars_new_weight(doc, item, current, pool, row_stock_qty, bundle_qty)
        short, short_qty = 0, 0.0
    else:
        allocations, short_qty = allocate_qty_fifo(pool, row_stock_qty)
        short = 0

    if not allocations:
        return False

    # Asked for more than is reserved: the newest batch on the row may still
    # give free stock (the same rule as before), never another order's stock.
    if short_qty > BUNDLE_QTY_TOLERANCE or short:
        last = allocations[-1]
        warehouse = last.get("warehouse") or item.warehouse
        cap = flt(
            _row_batch_cap(item, warehouse, last["batch_no"])
            - flt(_other_rows_batch_use(doc, item).get((warehouse, last["batch_no"]))),
            3,
        )
        want = flt(last["take_qty"] + short_qty, 3)
        if want > cap + BUNDLE_QTY_TOLERANCE:
            asked = (
                _("{0} pieces").format(row_pieces)
                if pieces_changed
                else _("Qty {0}").format(flt(row_stock_qty, 3))
            )
            reserved_pieces = sum(cint(e.get("pieces")) for e in pool)
            reserved_qty = flt(sum(flt(e.get("qty")) for e in pool), 3)
            frappe.throw(
                _(
                    "Row #{0}: {1} is more than is reserved for this Sales Order line at this length "
                    "({2} pieces, {3}) plus the free stock of batch {4}. Lower the Pieces or Qty, "
                    "or reserve more stock first."
                ).format(item.idx, asked, reserved_pieces, reserved_qty, frappe.bold(last["batch_no"])),
                title=_("Not enough reserved stock"),
            )
        last["take_qty"] = want
        last["take_pieces"] = cint(last.get("take_pieces")) + cint(short)

    bundle.set("entries", [])
    for a in allocations:
        if flt(a.get("take_qty")) <= 0:
            continue
        bundle.append(
            "entries",
            {
                "batch_no": a.get("batch_no"),
                "qty": -abs(flt(a.get("take_qty"))),
                "warehouse": a.get("warehouse") or item.warehouse,
                "pieces": cint(a.get("take_pieces")),
                "length": flt(a.get("length")),
                "section_weight": flt(a.get("section_weight")),
            },
        )
    new_qty = flt(sum(abs(flt(e.qty)) for e in bundle.entries), 3)
    new_pieces = sum(cint(e.pieces) for e in bundle.entries)

    # Deliver-as-Qty: an Invoice Qty still equal to the old Qty was never
    # typed (weighbridge weight), so it follows the new Qty.
    old_qty = flt(item.qty)
    if (
        cint(getattr(item, "custom_deliver_as_qty", 0))
        and hasattr(item, "invoice_qty")
        and abs(flt(item.invoice_qty) - old_qty) <= BUNDLE_QTY_TOLERANCE
    ):
        item.invoice_qty = new_qty / flt(item.conversion_factor or 1)
    item.qty = new_qty / flt(item.conversion_factor or 1)
    item.stock_qty = new_qty
    item.amount = flt(item.rate) * flt(item.qty)
    item.base_amount = item.amount * flt(getattr(doc, "conversion_rate", 1) or 1)
    if hasattr(item, "pieces"):
        item.pieces = new_pieces
    sync_dn_item_length_from_entries(item, bundle.entries, item.so_detail)
    if _dn_item_has_field("sw_qty"):
        item.sw_qty = _dn_sw_qty(item)

    bundle.total_qty = -new_qty
    bundle.flags.ignore_validate = True
    bundle.flags.ignore_links = True
    bundle.save(ignore_permissions=True)
    bundle.reload()
    return True


@frappe.whitelist()
def preview_fifo_for_dn_row(row, items=None):
    """Qty and pieces a draft row would get, oldest batch first (for the form).

    ``row`` is the Delivery Note Item as a dict; ``items`` the note's rows so
    batches other rows already take are not offered twice.
    """
    from madhav.madhav.utils.reserved_length_groups import (
        allocate_pieces_fifo,
        allocate_qty_fifo,
    )

    if isinstance(row, str):
        row = json.loads(row)
    if isinstance(items, str):
        items = json.loads(items)
    item = frappe._dict(row or {})
    doc = frappe._dict(items=[frappe._dict(d) for d in (items or [])], is_return=0)
    for d in doc["items"]:
        d.setdefault("serial_and_batch_bundle", None)
    pool = _row_reserved_pool(doc, item)
    if not pool:
        return None
    if cint(flt(getattr(item, "pieces", None))) > 0 and getattr(item, "_changed", None) == "pieces":
        allocations, short = allocate_pieces_fifo(pool, cint(flt(item.pieces)))
    else:
        allocations, _short = allocate_qty_fifo(
            pool, flt(getattr(item, "qty", None)) * flt(getattr(item, "conversion_factor", None) or 1)
        )
        short = 0
    qty = flt(sum(flt(a["take_qty"]) for a in allocations), 3)
    return {
        "qty": qty / flt(getattr(item, "conversion_factor", None) or 1),
        "pieces": sum(cint(a["take_pieces"]) for a in allocations),
        "short_pieces": cint(short),
        "reserved_pieces": sum(cint(e.get("pieces")) for e in pool),
        "batches": [
            {"batch_no": a["batch_no"], "pieces": cint(a["take_pieces"]), "qty": flt(a["take_qty"], 3)}
            for a in allocations
        ],
    }
