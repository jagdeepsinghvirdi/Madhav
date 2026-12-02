import frappe
from frappe.utils import flt

from madhav.madhav.report.po_sheet.bulk import PoSheetBulk


VIEW_LINES = "Lines"
VIEW_FG_PENDING_TO_ROLL = "FG Pending To Roll"


def execute(filters=None):
    # Team feedback 6 (2 Dec 2026): FG Pending To Roll as a view of the PO
    # Sheet, not only a separate report.
    if (filters or {}).get("view") == VIEW_FG_PENDING_TO_ROLL:
        from madhav.madhav.report.fg_pending_to_roll import fg_pending_to_roll

        return fg_pending_to_roll.execute(filters)
    columns = get_columns(filters)
    data = get_data(filters)
    return columns, data


# Team's approved PO Sheet format (Reports-Sales_NEW.xlsx, sheet PO SHEET;
# feedback 6, 2 Dec 2026): its column order and headings. Columns the format
# names differently in meaning (QC Accepted / Rejected, Under Inspection)
# wait for the team's definitions and keep their own names; columns the
# format does not have come last.
APPROVED_ORDER = [
    ("party_name", "Customer Name"),
    ("item_code", "Item Code"),
    ("item_name", "Item Name"),
    ("po_date", "Customer PO Date"),
    ("po_no", "Customer PO No."),
    ("length", "SO Length (Mtr)"),
    ("new_length", None),
    ("batch_no", None),
    ("warehouse", None),
    ("pcs", "SO Pcs"),
    ("total_weight", "SO Qty"),
    ("delivery_date", "Expected Delivery Date"),
    ("rate", "Rate"),
    ("location", "Location"),
    ("ready_pc", "Ready PC"),
    ("ready_weight", "Ready Qty"),
    ("clearence", "Clearance"),
    ("pending_clr", "Pending CLR"),
    ("after_clr_rejected", "After CLR (Rejected)"),
    ("pending_ready_pc", "Pending To Ready PC"),
    ("pending_ready_weight", "Pending To Ready Qty"),
    ("dispatch_pcs", "Dispatch PCS"),
    ("dispatch_weight", "Dispatch Qty"),
    ("balance_pcs", "SO Balance PCS"),
    ("balance_weight", "SO Balance Qty"),
    ("rfd", "RFD Qty"),
    ("sales_order", None),
    ("customer", None),
    ("grade", None),
    ("section", None),
    ("so_warehouse", None),
    ("assorted_length", None),
    ("after_mfg", None),
]


def in_approved_order(columns):
    """The columns in the team's order and headings; any column not listed keeps its place at the end."""
    by_field = {c["fieldname"]: c for c in columns}
    if "item_name" not in by_field:
        by_field["item_name"] = {"label": "Item Name", "fieldname": "item_name", "fieldtype": "Data", "width": 200}
    out = []
    for fieldname, label in APPROVED_ORDER:
        col = by_field.pop(fieldname, None)
        if col:
            col = dict(col)
            if label:
                col["label"] = label
            out.append(col)
    return out + list(by_field.values())


SORT_BY_ORDER_NO = "Sales Order No"
SORT_BY_ORDER_DATE = "Sales Order Date"


def line_is_complete(row):
    """Complete order line: nothing left to dispatch, or the order is Completed / Closed.

    Team (SO Itemized Status, 30 Nov 2026): the Complete filter shows lines
    with 0 balance pieces and qty.
    """
    if row.get("so_status") in ("Completed", "Closed"):
        return True
    return flt(row.get("balance_pcs")) <= 0 and flt(row.get("balance_weight")) <= 0.0005


def filter_by_order_status(data, order_status):
    """order_status: "Complete", "Incomplete", or blank for all lines."""
    if order_status == "Complete":
        return [r for r in data if line_is_complete(r)]
    if order_status == "Incomplete":
        return [r for r in data if not line_is_complete(r)]
    return data


def order_by_for(sort_by):
    """Sales Order sort for the report: by order date (then number), or by order number."""
    if sort_by == SORT_BY_ORDER_NO:
        return "name asc"
    return "transaction_date asc, name asc"


def get_columns(filters=None):
    filters = filters or {}
    show_batch_wise_flag = filters.get("show_batch_wise")

    columns = [
        {
            "label": "Customer",
            "fieldname": "customer",
            "fieldtype": "Link",
            "options": "Customer",
            "width": 180
        },
        {
            "label": "Party Name",
            "fieldname": "party_name",
            "fieldtype": "Data",
            "width": 220
        },
        {
            "label": "Sales Order",
            "fieldname": "sales_order",
            "fieldtype": "Link",
            "options": "Sales Order",
            "width": 180
        },
        {
            "label": "Grade",
            "fieldname": "grade",
            "fieldtype": "Data",
            "width": 150
        },
        {
            "label": "PO No",
            "fieldname": "po_no",
            "fieldtype": "Data",
            "width": 120
        },
        {
            "label": "Section",
            "fieldname": "section",
            "fieldtype": "Data",
            "width": 180
        },
        {
            "label": "SO Warehouse",
            "fieldname": "so_warehouse",
            "fieldtype": "Link",
            "options": "Warehouse",
            "width": 180
        },
        {
            "label": "Length",
            "fieldname": "length",
            "fieldtype": "Data",
            "width": 90
        },
    ]

    if show_batch_wise_flag:
        columns.append({
            "label": "New Length",
            "fieldname": "new_length",
            "fieldtype": "Data",
            "width": 100
        })
        columns.append({
            "label": "Batch No",
            "fieldname": "batch_no",
            "fieldtype": "Link",
            "options": "Batch",
            "width": 120
        })
        columns.append({
           "label": "Warehouse",
            "fieldname": "warehouse",
            "fieldtype": "Link",
            "options": "Warehouse",
            "width": 120
        })

    columns += [
        {
            "label": "PCS",
            "fieldname": "pcs",
            "fieldtype": "Float",
            "width": 90
        },
        {
            "label": "Total Weight",
            "fieldname": "total_weight",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "Ready PC",
            "fieldname": "ready_pc",
            "fieldtype": "Float",
            "width": 100
        },
        {
            "label": "Assorted Length",
            "fieldname": "assorted_length",
            "fieldtype": "Data",
            "width": 100
        },
        {
            "label": "Ready Weight",
            "fieldname": "ready_weight",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "Pending to Ready PC",
            "fieldname": "pending_ready_pc",
            "fieldtype": "Float",
            "width": 160
        },
        {
            "label": "Pending to Ready Weight",
            "fieldname": "pending_ready_weight",
            "fieldtype": "Float",
            "width": 180
        },
        {
            "label": "Clearence",
            "fieldname": "clearence",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "After MFG",
            "fieldname": "after_mfg",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "Pending CLR",
            "fieldname": "pending_clr",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "After CLR (Rejected)",
            "fieldname": "after_clr_rejected",
            "fieldtype": "Float",
            "width": 160
        },
        {
            "label": "Dispatch PCS",
            "fieldname": "dispatch_pcs",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "Dispatch Weight",
            "fieldname": "dispatch_weight",
            "fieldtype": "Float",
            "width": 140
        },
        {
            "label": "Balance PCS",
            "fieldname": "balance_pcs",
            "fieldtype": "Float",
            "width": 120
        },
        {
            "label": "Balance Weight",
            "fieldname": "balance_weight",
            "fieldtype": "Float",
            "width": 140
        },
        {
            "label": "RFD",
            "fieldname": "rfd",
            "fieldtype": "Float",
            "width": 100
        },
        {
            "label": "PO Date",
            "fieldname": "po_date",
            "fieldtype": "Date",
            "width": 100
        },
        {
            "label": "Item Code",
            "fieldname": "item_code",
            "fieldtype": "Link",
            "options": "Item",
            "width": 150
        },
        {
            "label": "Delivery Date",
            "fieldname": "delivery_date",
            "fieldtype": "Date",
            "width": 120
        },
        {
            "label": "Rate",
            "fieldname": "rate",
            "fieldtype": "Currency",
            "width": 100
        },
        {
            "label": "Location",
            "fieldname": "location",
            "fieldtype": "Data",
            "width": 150
        },
    ]

    return in_approved_order(columns)


def get_line_reservations(sales_order, sales_order_item, fields):
    """Submitted Stock Reservation Entries of one order line.

    Cancelled ones were counted too (docstatus 1 and 2), adding reservations
    that no longer exist to Clearance (team feedback 5, 30 Nov 2026).
    """
    return frappe.get_all(
        "Stock Reservation Entry",
        filters={
            "voucher_type": "Sales Order",
            "voucher_no": sales_order,
            "voucher_detail_no": sales_order_item,
            "docstatus": 1,
        },
        fields=fields,
    )


def get_line_dispatch(sales_order_item):
    """(pieces, qty) dispatched against one order line.

    Delivery Notes of the line, plus invoices of the line that moved stock
    themselves (Update Stock, not made from a Delivery Note). Returns carry
    negative qty and net off.

    Dispatch was taken from Sales Invoices: first by order + item code (both
    lines of the same item showed both lines' dispatch), then by the invoice's
    order line. But almost no invoice carries its order line: Nov 2026, 7 of
    1,321 invoice items did, against 277 of 332 Delivery Note items. Qty is
    the weight that left the yard, the same figure as the line's Delivered
    Qty (team feedback 5, 30 Nov 2026).
    """
    if not sales_order_item:
        return 0, 0
    rows = frappe.get_all(
        "Delivery Note Item",
        filters={"so_detail": sales_order_item, "docstatus": 1},
        fields=["qty", "pieces"],
    )
    invoice_rows = frappe.get_all(
        "Sales Invoice Item",
        filters={"so_detail": sales_order_item, "docstatus": 1},
        fields=["qty", "pieces", "parent", "dn_detail", "delivery_note"],
    )
    invoice_rows = [r for r in invoice_rows if not r.dn_detail and not r.delivery_note]
    if invoice_rows:
        stock_invoices = set(
            frappe.get_all(
                "Sales Invoice",
                filters={"name": ["in", list({r.parent for r in invoice_rows})], "update_stock": 1},
                pluck="name",
            )
        )
        rows += [r for r in invoice_rows if r.parent in stock_invoices]
    return sum(flt(d.pieces) for d in rows), sum(flt(d.qty) for d in rows)


def reserved_qty_by_warehouse(sre_rows):
    """Reserved qty of a line's reservations, per warehouse; each counted once.

    The trading branch added each reservation twice: its total, then again
    batch by batch, so Clearance could show up to double the reserved weight
    (team feedback 5, 30 Nov 2026).
    """
    out = {}
    for sre in sre_rows:
        wh = sre.warehouse or ""
        out[wh] = out.get(wh, 0) + flt(sre.reserved_qty)
    return out


def get_sle_by_batch(item_code, batch_no):
    """
    Get Stock Ledger Entries for a batch.
    Handles ERPNext v15 where batch is in Serial and Batch Bundle.
    Returns list of SLE dicts with warehouse and qty_after_transaction.
    """
    sle_entries = []

    # v15 path: query via Serial and Batch Bundle
    sabb_entries = frappe.get_all(
        "Serial and Batch Entry",
        filters={
            "batch_no": batch_no,
            "docstatus": 1
        },
        fields=["parent"],
        order_by="creation DESC"
    )

    matching_sabb_names = list(set([e.parent for e in sabb_entries]))

    if matching_sabb_names:
        sle_entries = frappe.get_all(
            "Stock Ledger Entry",
            filters={
                "item_code": item_code,
                "serial_and_batch_bundle": ["in", matching_sabb_names],
                "is_cancelled": 0
            },
            fields=["warehouse", "qty_after_transaction", "posting_date", "posting_time", "creation"],
            order_by="posting_date DESC, posting_time DESC, creation DESC"
        )

    # Fallback: direct batch_no (older ERPNext or if SABB returns nothing)
    if not sle_entries:
        sle_entries = frappe.get_all(
            "Stock Ledger Entry",
            filters={
                "item_code": item_code,
                "batch_no": batch_no,
                "is_cancelled": 0
            },
            fields=["warehouse", "qty_after_transaction", "posting_date", "posting_time", "creation"],
            order_by="posting_date DESC, posting_time DESC, creation DESC"
        )

    return sle_entries


def get_warehouse_qty_map_from_sle(sle_entries):
    """
    Return {warehouse: current_positive_qty} for every warehouse that
    currently holds stock for this batch, based on the most recent SLE
    in EACH warehouse (not just the single most-recent SLE overall).
    A batch can legitimately be split across multiple warehouses
    (e.g. partly in Quality Inspection, partly in Finished Goods, partly
    in Rejected) at the same time.
    """
    latest_qty_by_warehouse = {}
    for sle in sle_entries:
        wh = sle.warehouse
        # sle_entries is sorted DESC, so the first time we see a warehouse
        # here is its most recent (i.e. current) entry.
        if wh not in latest_qty_by_warehouse:
            latest_qty_by_warehouse[wh] = flt(sle.qty_after_transaction)

    return {wh: qty for wh, qty in latest_qty_by_warehouse.items() if qty > 0}


def get_current_warehouses_from_sle(sle_entries):
    """
    Return ALL warehouses that currently hold a positive balance for this
    batch (sorted, names only -- for display purposes).
    """
    return sorted(get_warehouse_qty_map_from_sle(sle_entries).keys())


def get_current_warehouse_from_sle(sle_entries):
    """
    Backwards-compatible single-warehouse helper.
    Returns the primary (most recent) warehouse only.
    Kept for any other callers that still expect a single value.
    """
    current_whs = get_current_warehouses_from_sle(sle_entries)
    return current_whs[0] if current_whs else ""


def get_rejected_qty_from_warehouse_map(wh_qty_map):
    """
    Given {warehouse: qty}, sum the qty sitting specifically in
    warehouses flagged is_rejected_warehouse. This lets a batch that is
    split across warehouses count ONLY its rejected-warehouse portion
    toward 'After CLR (Rejected)', instead of treating the whole batch
    as rejected/not-rejected based on a single warehouse.
    """
    return sum(
        qty for wh, qty in wh_qty_map.items() if is_rejected_warehouse(wh)
    )


def is_rejected_warehouse(warehouse):
    """Check if warehouse is a rejected warehouse"""
    if not warehouse:
        return False
    # During get_data: the run's set, read once (was one query per call).
    rejected = getattr(frappe.local, "po_sheet_rejected_warehouses", None)
    if rejected is not None:
        return warehouse in rejected
    return frappe.db.get_value("Warehouse", warehouse, "is_rejected_warehouse") or False


def get_data(filters):
    filters = filters or {}

    so_filters = {}

    if filters.get("sales_order"):
        so_filters["name"] = filters.get("sales_order")

    if filters.get("from_date") and filters.get("to_date"):
        so_filters["delivery_date"] = [
            "between",
            [filters.get("from_date"), filters.get("to_date")]
        ]
    elif filters.get("from_date"):
        so_filters["delivery_date"] = [">=", filters.get("from_date")]
    elif filters.get("to_date"):
        so_filters["delivery_date"] = ["<=", filters.get("to_date")]

    if filters.get("party_name"):
        customers = filters.get("party_name")
        if isinstance(customers, str):
            customers = frappe.parse_json(customers)
        so_filters["customer"] = ["in", customers]

    if filters.get("po_no"):
        so_filters["po_no"] = ["like", f"%{filters.get('po_no')}%"]

    # Cancelled orders never count (team feedback, 2 Dec 2026: 79 cancelled
    # orders showed their lines, reservations and pending production). Drafts
    # still show unless "submitted only" is asked for.
    so_filters["docstatus"] = 1 if filters.get("submitted_only") else ["!=", 2]

    if filters.get("order_status") == "Incomplete" or filters.get("skip_closed_orders"):
        # Completed / Closed orders are always complete; skip them early.
        so_filters["status"] = ["not in", ["Completed", "Closed"]]

    sales_orders = frappe.get_all(
        "Sales Order",
        filters=so_filters,
        fields=[
            "name", "customer", "customer_name", "po_no",
            "po_date", "delivery_date", "customer_address",
            "transaction_date", "status"
        ],
        order_by=order_by_for(filters.get("sort_by")),
    )

    data = []
    item_filter = []

    if filters.get("item_code"):
        item_filter = filters.get("item_code")
        if isinstance(item_filter, str):
            item_filter = frappe.parse_json(item_filter)

    # One query per lookup for the whole run instead of per line (team feedback
    # 6, 2 Dec 2026: 318,201 queries and up to 224 s per run).
    bulk = PoSheetBulk(sales_orders, item_filter)
    frappe.local.po_sheet_rejected_warehouses = bulk.rejected_warehouses
    try:
        data = _build_rows(sales_orders, filters, bulk)
    finally:
        frappe.local.po_sheet_rejected_warehouses = None

    for row in data:
        clear_pending_production_of_finished_order(row)
    return filter_by_order_status(data, filters.get("order_status"))


def _build_rows(sales_orders, filters, bulk):
    data = []

    type_filter = filters.get("type")
    show_batch_wise_flag = filters.get("show_batch_wise")

    for so in sales_orders:

        so_items = bulk.so_items(so.name)

        for soi in so_items:

            if type_filter == "Manufacturing" and not soi.is_manufacture:
                continue
            if type_filter == "Trading" and soi.is_manufacture:
                continue

            total_pcs = flt(soi.pieces)
            total_weight = flt(soi.qty)
            ready_pc = 0
            ready_weight = 0
            clearence = 0
            after_clr_rejected = 0
            new_length_val = ""
            batch_no_val = ""
            warehouse_display = ""

            # ===================================
            # MANUFACTURING ITEMS
            # ===================================
            if soi.is_manufacture:

                work_orders = bulk.work_orders(so.name, soi.item_code)

                wo_names = [wo.name for wo in work_orders]

                all_pwo_rows = bulk.pwo_rows(so.name, soi.item_code)

                matching_pwo_rows = []
                for pwo in all_pwo_rows:
                    if pwo.item_name and soi.item_name and pwo.item_name != soi.item_name:
                        continue

                    is_direct_match = (
                        pwo.sales_order == so.name
                        and flt(pwo.variation) == 0
                        and flt(pwo.length_size) == flt(soi.length_size)
                    )
                    is_variation = (
                        (pwo.old_sales_order == so.name or pwo.sales_order == so.name)
                        and flt(pwo.variation) == 1
                    )

                    if is_direct_match or is_variation:
                        matching_pwo_rows.append(pwo)

                all_wo_names = list(set(
                    wo_names + [pwo.work_order for pwo in matching_pwo_rows if pwo.work_order]
                ))

                total_ready_pc = sum(flt(pwo.ready_pieces) for pwo in matching_pwo_rows)
                total_ready_weight = sum(flt(pwo.ready_qty) for pwo in matching_pwo_rows)

                clearence = flt(soi.stock_reserved_qty)

                sre_rows = bulk.reservations(so.name, soi.name)

                if not clearence:
                    clearence = sum(flt(sre.reserved_qty) for sre in sre_rows)

                sre_qty_by_warehouse = reserved_qty_by_warehouse(sre_rows)


                if all_wo_names:
                    # Stock moved to a rejected warehouse from this line's
                    # manufacture entries, by Stock Transfer.
                    se_names = bulk.stock_entries(all_wo_names)
                    if se_names:
                        after_clr_rejected += bulk.rejected_transfer_qty(soi.item_code, se_names)

                ready_pc = total_ready_pc
                ready_weight = total_ready_weight

                all_batches = []
                all_lengths = []
                pwo_batch_map = {}
                pwo_length_map = {}

                for pwo in matching_pwo_rows:
                    if pwo.stock_entry_reference:
                        se_items = bulk.stock_entry_detail(pwo.stock_entry_reference, soi.item_code)
                        if se_items:
                            batch_no = se_items[0].batch_no or ""
                            length_val = ""
                            if se_items[0].length:
                                length_val = str(se_items[0].length)
                            elif batch_no:
                                batch_length = bulk.batch_length(batch_no)
                                length_val = str(batch_length) if batch_length else ""

                            if batch_no:
                                all_batches.append(batch_no)
                                pwo_batch_map[pwo.name] = batch_no
                            if length_val:
                                all_lengths.append(length_val)
                                pwo_length_map[pwo.name] = length_val

                batch_no_val = ", ".join(sorted(set(all_batches))) if all_batches else ""
                new_length_val = ", ".join(sorted(set(all_lengths))) if all_lengths else ""

                # -----------------------------------
                # CURRENT WAREHOUSE(S)
                # Each PWO row's batch may currently be split across
                # multiple warehouses -- keep the FULL list for display,
                # and a "primary" (first) warehouse for the existing
                # rejected/reservation matching logic below.
                # -----------------------------------
                pwo_warehouse_map = {}
                pwo_warehouse_qty_map = {}
                current_warehouses = set()

                for pwo in matching_pwo_rows:
                    batch_no = pwo_batch_map.get(pwo.name)

                    if not batch_no:
                        if pwo.target_warehouse:
                            pwo_warehouse_map[pwo.name] = [pwo.target_warehouse]
                            current_warehouses.add(pwo.target_warehouse)
                        continue

                    sle_entries = bulk.sle_by_batch(soi.item_code, batch_no)
                    wh_qty_map = get_warehouse_qty_map_from_sle(sle_entries)
                    current_whs = sorted(wh_qty_map.keys())

                    if current_whs:
                        pwo_warehouse_map[pwo.name] = current_whs
                        pwo_warehouse_qty_map[pwo.name] = wh_qty_map
                        current_warehouses.update(current_whs)
                    elif pwo.target_warehouse:
                        pwo_warehouse_map[pwo.name] = [pwo.target_warehouse]
                        current_warehouses.add(pwo.target_warehouse)

                warehouse_display = ", ".join(sorted(current_warehouses)) if current_warehouses else ""

            # ===================================
            # TRADING ITEMS
            # ===================================
            else:
                pr_items = bulk.pr_items(so.name, soi.name)

                ready_pc = sum(flt(pr.pieces) for pr in pr_items)
                ready_weight = sum(flt(pr.qty) for pr in pr_items)

                # ============================================
                # Calculate after_clr_rejected for Trading
                # Check each batch's current (primary) warehouse for
                # rejected warehouse. Also collect ALL current
                # warehouses per batch for the display column.
                # ============================================
                after_clr_rejected = 0
                pr_rejected_qty_map = {}  # Track rejected qty per PR item
                pr_current_warehouses_map = {}  # Full warehouse list per PR item (for display)

                for pr in pr_items:
                    batch_no = pr.batch_no or ""
                    pr_qty = flt(pr.qty)

                    if not batch_no or pr_qty <= 0:
                        pr_rejected_qty_map[pr.name] = 0
                        continue

                    # Get qty currently sitting in EACH warehouse for this batch
                    sle_entries = bulk.sle_by_batch(soi.item_code, batch_no)
                    wh_qty_map = get_warehouse_qty_map_from_sle(sle_entries)
                    current_whs = sorted(wh_qty_map.keys())

                    if current_whs:
                        pr_current_warehouses_map[pr.name] = current_whs
                    elif pr.warehouse:
                        pr_current_warehouses_map[pr.name] = [pr.warehouse]

                    if wh_qty_map:
                        # Sum only the qty sitting in warehouses that have
                        # is_rejected_warehouse ticked -- a batch split
                        # across warehouses only counts its rejected
                        # portion here, not the whole batch.
                        rejected_qty = get_rejected_qty_from_warehouse_map(wh_qty_map)
                        # Can't exceed what this PR line represents
                        rejected_qty = min(rejected_qty, pr_qty)
                    else:
                        # No SLE found -- fall back to the PR's own warehouse
                        rejected_qty = pr_qty if is_rejected_warehouse(pr.warehouse or "") else 0

                    pr_rejected_qty_map[pr.name] = rejected_qty
                    after_clr_rejected += rejected_qty

                # Clearence should only be for non-rejected stock
                clearence = ready_weight - after_clr_rejected

                sre_rows = bulk.reservations(so.name, soi.name)
                sre_qty_by_warehouse = reserved_qty_by_warehouse(sre_rows)

                all_batches = []
                all_lengths = []
                pr_batch_map = {}
                pr_length_map = {}
                pr_warehouse_map = {}

                for pr in pr_items:
                    batch_no = pr.batch_no or ""
                    length_val = ""

                    if pr.average_length:
                        length_val = str(pr.average_length)
                    elif batch_no:
                        batch_length = bulk.batch_length(batch_no)
                        length_val = str(batch_length) if batch_length else ""

                    if batch_no:
                        all_batches.append(batch_no)
                        pr_batch_map[pr.name] = batch_no
                    if length_val:
                        all_lengths.append(length_val)
                        pr_length_map[pr.name] = length_val
                    if pr.warehouse:
                        pr_warehouse_map[pr.name] = pr.warehouse

                batch_no_val = ", ".join(sorted(set(all_batches))) if all_batches else ""
                new_length_val = ", ".join(sorted(set(all_lengths))) if all_lengths else ""

                # -----------------------------------
                # CURRENT WAREHOUSE(S) -- show every warehouse the
                # batch(es) currently sit in, not just one.
                # -----------------------------------
                current_warehouses = set()

                for batch in set(all_batches):
                    if not batch:
                        continue

                    sle_entries = bulk.sle_by_batch(soi.item_code, batch)
                    current_whs = get_current_warehouses_from_sle(sle_entries)

                    if current_whs:
                        current_warehouses.update(current_whs)

                if current_warehouses:
                    warehouse_display = ", ".join(sorted(current_warehouses))
                elif pr_warehouse_map:
                    warehouse_display = ", ".join(sorted(set(pr_warehouse_map.values())))
                else:
                    warehouse_display = ""

            # -----------------------------------
            # FORMULAS
            # -----------------------------------
            pending_ready_pc = total_pcs - ready_pc
            after_mfg = max(0, total_weight - ready_weight)
            pending_ready_weight = after_mfg + after_clr_rejected
            pending_clr = max(
                    0,
                    ready_weight - clearence - after_clr_rejected
                )

            grade, section = get_grade_and_section(soi.item_code, soi.item_name, bulk.grade(soi.item_code))

            dispatch_pcs, dispatch_weight = bulk.dispatch(soi.name)

            balance_pcs = total_pcs - dispatch_pcs
            balance_weight = total_weight - dispatch_weight

            location = bulk.city(so.customer_address)

            # -----------------------------------
            # APPEND DATA
            # -----------------------------------
            if soi.is_manufacture and show_batch_wise_flag and matching_pwo_rows:

                # ============================================
                # FIX: Track remaining reserved qty per ACTUAL
                # (primary) warehouse, not per soi.warehouse.
                # Each PWO row may sit in a different warehouse
                # than what the SO line says.
                # ============================================
                remaining_reserved_by_wh = dict(sre_qty_by_warehouse)

                for pwo in matching_pwo_rows:
                    pwo_batch_no = pwo_batch_map.get(pwo.name, "")
                    pwo_new_length = pwo_length_map.get(pwo.name, "")

                    wh_current_list = pwo_warehouse_map.get(pwo.name, [])
                    wh_qty_map = pwo_warehouse_qty_map.get(pwo.name, {})
                    # Primary warehouse (most recent) drives the reservation
                    # lookup below when some of the batch remains clearable.
                    wh_current = wh_current_list[0] if wh_current_list else ""
                    # Display value shows EVERY warehouse the batch
                    # currently sits in.
                    wh_display = ", ".join(wh_current_list) if wh_current_list else ""

                    wh_target = pwo.target_warehouse or ""
                    ready_qty = flt(pwo.ready_qty)

                    # ============================================
                    # Sum only the qty sitting in warehouses that have
                    # is_rejected_warehouse ticked, instead of treating
                    # the whole ready_qty as rejected/not based on a
                    # single warehouse.
                    # ============================================
                    pwo_clearence = 0
                    pwo_pending_clr = 0

                    if wh_qty_map:
                        pwo_after_clr_rejected = min(
                            get_rejected_qty_from_warehouse_map(wh_qty_map), ready_qty
                        )
                    else:
                        pwo_after_clr_rejected = ready_qty if is_rejected_warehouse(wh_current) else 0

                    remaining_ready_qty = max(0, ready_qty - pwo_after_clr_rejected)

                    if remaining_ready_qty <= 0:
                        pwo_clearence = 0
                        pwo_pending_clr = 0
                    else:
                        # Use the first non-rejected warehouse for the
                        # reservation lookup (falls back to the primary
                        # warehouse if all are rejected, or none found).
                        non_rejected_wh = next(
                            (wh for wh in wh_current_list if not is_rejected_warehouse(wh)),
                            wh_current
                        )

                        # ============================================
                        # FIX: Look up reservation using the batch's
                        # actual (non-rejected) warehouse, NOT soi.warehouse
                        # (which may be a different warehouse like Stores).
                        # Also fall back to soi.warehouse if no match found.
                        # ============================================
                        reserved_for_this_wh = remaining_reserved_by_wh.get(non_rejected_wh, 0)

                        # Fallback: if no reservation found for actual warehouse,
                        # try the SO warehouse
                        if not reserved_for_this_wh and non_rejected_wh != soi.warehouse:
                            reserved_for_this_wh = remaining_reserved_by_wh.get(soi.warehouse, 0)

                        pwo_clearence = min(reserved_for_this_wh, remaining_ready_qty)

                        # Deduct from the warehouse we actually used for lookup
                        used_wh = non_rejected_wh if remaining_reserved_by_wh.get(non_rejected_wh, 0) > 0 else soi.warehouse
                        remaining_reserved_by_wh[used_wh] = max(
                            0, remaining_reserved_by_wh.get(used_wh, 0) - pwo_clearence
                        )

                        pwo_pending_clr = max(0, remaining_ready_qty - pwo_clearence)

                    data.append({
                        "customer": so.customer,
                        "party_name": so.customer_name,
                        "sales_order": so.name,
                        "so_status": so.status,
                        "so_date": so.transaction_date,
                        "item_name": soi.item_name,
                        "grade": grade,
                        "po_no": so.po_no,
                        "section": section,
                        "so_warehouse": soi.warehouse,
                        "length": soi.length_size,
                        "new_length": pwo_new_length,
                        "batch_no": pwo_batch_no,
                        "pcs": total_pcs,
                        "assorted_length": soi.assorted_length,
                        "total_weight": total_weight,
                        "ready_pc": flt(pwo.ready_pieces),
                        "ready_weight": flt(pwo.ready_qty),
                        "pending_ready_pc": total_pcs - flt(pwo.ready_pieces),
                        "pending_ready_weight": max(0, total_weight - flt(pwo.ready_qty)) + pwo_after_clr_rejected,
                        "clearence": pwo_clearence,
                        "after_mfg": max(0, total_weight - flt(pwo.ready_qty)),
                        "pending_clr": pwo_pending_clr,
                        "after_clr_rejected": pwo_after_clr_rejected,
                        "dispatch_pcs": dispatch_pcs,
                        "dispatch_weight": dispatch_weight,
                        "balance_pcs": total_pcs - dispatch_pcs,
                        "balance_weight": total_weight - dispatch_weight,
                        "rfd": pwo_clearence - dispatch_weight,
                        "po_date": so.po_date,
                        "item_code": soi.item_code,
                        "delivery_date": so.delivery_date,
                        "rate": soi.rate,
                        "location": location,
                        "warehouse": wh_display,
                    })
            else:
                display_new_length = new_length_val if show_batch_wise_flag else ""
                display_batch_no = batch_no_val if show_batch_wise_flag else ""

                if soi.is_manufacture:
                    filtered_clearence = 0
                    # ============================================
                    # FIX: Try SO warehouse first, then try actual
                    # current warehouses (where batches actually sit)
                    # ============================================
                    if sre_qty_by_warehouse:
                        filtered_clearence = sre_qty_by_warehouse.get(soi.warehouse, 0)

                    # If no match on SO warehouse, sum reservations
                    # from all actual current warehouses
                    if not filtered_clearence and current_warehouses:
                        for wh in current_warehouses:
                            filtered_clearence += sre_qty_by_warehouse.get(wh, 0)

                    # Last fallback: sum all reservations if still zero
                    if not filtered_clearence and sre_qty_by_warehouse:
                        filtered_clearence = sum(sre_qty_by_warehouse.values())

                    clearence = filtered_clearence
                else:
                    # ============================================
                    # TRADING: Calculate clearence for non-rejected stock only
                    # ============================================
                    filtered_clearence = 0

                    # Get non-rejected ready weight
                    non_rejected_ready_weight = ready_weight - after_clr_rejected

                    # Try SO warehouse first
                    if soi.warehouse and sre_qty_by_warehouse:
                        if not is_rejected_warehouse(soi.warehouse):
                            filtered_clearence = min(
                                sre_qty_by_warehouse.get(soi.warehouse, 0),
                                non_rejected_ready_weight
                            )

                    # Fallback: try actual current warehouses
                    if not filtered_clearence and current_warehouses and sre_qty_by_warehouse:
                        for wh in current_warehouses:
                            if not is_rejected_warehouse(wh):
                                wh_reserved = sre_qty_by_warehouse.get(wh, 0)
                                filtered_clearence += min(wh_reserved, non_rejected_ready_weight - filtered_clearence)

                    clearence = filtered_clearence

                    # Recalculate pending_clr with updated clearence
                    pending_clr = max(0, non_rejected_ready_weight - clearence)

                data.append({
                    "customer": so.customer,
                    "party_name": so.customer_name,
                    "sales_order": so.name,
                    "so_status": so.status,
                    "so_date": so.transaction_date,
                    "item_name": soi.item_name,
                    "grade": grade,
                    "po_no": so.po_no,
                    "section": section,
                    "so_warehouse": soi.warehouse,
                    "length": soi.length_size,
                    "new_length": display_new_length,
                    "batch_no": display_batch_no,
                    "pcs": total_pcs,
                    "assorted_length": soi.assorted_length,
                    "total_weight": total_weight,
                    "ready_pc": ready_pc,
                    "ready_weight": ready_weight,
                    "pending_ready_pc": pending_ready_pc,
                    "pending_ready_weight": pending_ready_weight,
                    "clearence": clearence,
                    "after_mfg": after_mfg,
                    "pending_clr": pending_clr,
                    "after_clr_rejected": after_clr_rejected,
                    "dispatch_pcs": dispatch_pcs,
                    "dispatch_weight": dispatch_weight,
                    "balance_pcs": balance_pcs,
                    "balance_weight": balance_weight,
                    "rfd": clearence - dispatch_weight,
                    "po_date": so.po_date,
                    "item_code": soi.item_code,
                    "delivery_date": so.delivery_date,
                    "rate": soi.rate,
                    "location": location,
                    "warehouse": warehouse_display,
                })

    return data


def clear_pending_production_of_finished_order(row):
    """A Completed / Closed order needs no more production (team, Observation
    7): Pending To Ready is 0. Ready, Dispatch and Balance are left as they are."""
    if row.get("so_status") in ("Completed", "Closed"):
        row["pending_ready_pc"] = 0
        row["pending_ready_weight"] = 0
        row["after_mfg"] = 0
    return row


def get_grade_and_section(item_code, item_name, grade=None):
    """grade: given by the bulk loader; read here when not given."""
    if not item_code:
        return "", ""

    if grade is None:
        grade = ""
        attributes = frappe.get_all(
            "Item Variant Attribute",
            filters={"parent": item_code, "attribute": "Grade"},
            fields=["attribute_value"],
            limit=1
        )
        if attributes:
            grade = attributes[0].attribute_value or ""

    section = item_name or ""
    if grade and grade in section:
        section = section.replace(grade, "").strip()

    return grade, section