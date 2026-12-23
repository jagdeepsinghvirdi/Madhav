import frappe
from frappe.utils import cint, flt

from madhav.madhav.report.po_sheet.bulk import LineDispatch, PoSheetBulk, dispatched_pieces, order_lines
from madhav.madhav.report.po_sheet.qc_columns import (
    ZERO,
    PcQty,
    is_reserved_source,
    qc_figures,
    reservation_split,
    transfer_split,
)


VIEW_LINES = "Lines"
VIEW_FG_PENDING_TO_ROLL = "FG Pending To Roll"


def execute(filters=None):
    # Team feedback 6 (2 Dec 2026): FG Pending To Roll as a view of the PO
    # Sheet, not only a separate report.
    if (filters or {}).get("view") == VIEW_FG_PENDING_TO_ROLL:
        from madhav.madhav.report.fg_pending_to_roll import fg_pending_to_roll

        # The view has its own Total row (feedback 7 layout): no report total.
        result = list(fg_pending_to_roll.execute(filters))
        result += [None] * (5 - len(result))
        return (*result[:5], True)
    columns = get_columns(filters)
    data = get_data(filters)
    lengths_as_text(data)
    if data and in_report_export():
        # Excel / CSV export: the Total row as the screen shows it (see
        # export_total_row); Frappe's own sum is skipped.
        return columns, data + [export_total_row(columns, data)], None, None, None, True
    return columns, data


# Team feedback 9 (4 Dec 2026), point 4: the SO Len / New Length columns are
# Data columns, and the datatable's filter breaks on a number (it strips HTML
# from the value, which only works on text), so typing 5.62 filtered nothing.
LENGTH_TEXT_FIELDS = ("length", "new_length")


def length_text(value):
    """A length as the filter needs it: text, shown as before (5.62, 6)."""
    if value is None or isinstance(value, str):
        return value
    return ("%.4f" % flt(value)).rstrip("0").rstrip(".")


def lengths_as_text(rows):
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for field in LENGTH_TEXT_FIELDS:
            if field in row:
                row[field] = length_text(row[field])
    return rows


# The Total row, the same rules as po_sheet.js (madhav_po_sheet_column_total);
# keep the two in step. Every figure adds up: with Show Batch Wise the order
# line's own figures (SO, Pending To Ready, SO Balance) sit on its first batch
# row only and the batch figures on each batch row (team feedback 13, MAD-201).
# Lengths and rates don't add up.
TOTAL_NONE = ("length", "new_length", "assorted_length", "rate")
TOTAL_FIELDTYPES = ("Currency", "Int", "Float", "Percent")


def in_report_export():
    """True while Frappe exports a report to Excel / CSV (foreground or background)."""
    import sys

    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_name == "_export_query" and frame.f_globals.get("__name__") == "frappe.desk.query_report":
            return True
        frame = frame.f_back
    return False


def export_total_row(columns, rows):
    """The Total row of an export, as the PO Sheet shows it on screen.

    Frappe's export added its own server sum: it totalled Rate (team feedback
    7, PO 10, open point 4).
    """
    total = {}
    for col in columns:
        field = col.get("fieldname")
        if field in TOTAL_NONE or col.get("disable_total") or col.get("fieldtype") not in TOTAL_FIELDTYPES:
            continue
        if col.get("fieldtype") == "Percent":
            total[field] = sum(flt(r.get(field)) for r in rows) / len(rows)
        else:
            total[field] = sum(flt(r.get(field)) for r in rows)
    if columns:
        total[columns[0]["fieldname"]] = "Total"
    return total


# Team's approved PO Sheet format (Reports-Sales_NEW.xlsx, sheet PO SHEET;
# feedback 6, 2 Dec 2026): its column order and headings; columns the format
# does not have come last. The QC columns follow the team's plan (feedback 7,
# answer Q5): Clearance is QC Accepted, Pending CLR is Under Inspection and
# After CLR (Rejected) is QC Rejected, each with its pieces (see qc_columns).
# Team feedback 7 (3 Dec 2026): Customer Code before Customer Name, Assorted
# Length after SO Length, Sales Order No. before Customer PO No.; After MFG,
# Grade and Section removed (the rows keep grade and section for FG Pending
# To Roll).
APPROVED_ORDER = [
    ("customer", "Customer Code"),
    ("party_name", "Customer Name"),
    ("item_code", "Item Code"),
    ("item_name", "Item Name"),
    ("po_date", "Customer PO Date"),
    ("sales_order", "Sales Order No."),
    ("po_no", "Customer PO No."),
    ("length", "SO Length (Mtr)"),
    ("assorted_length", "Assorted Length"),
    ("pcs", "SO Pcs"),
    ("total_weight", "SO Qty"),
    ("delivery_date", "Expected Delivery Date"),
    ("rate", "Rate"),
    ("location", "Location"),
    # Show Batch Wise (team feedback 13, MAD-201): the batch after the order's columns.
    ("batch_no", "Batch No"),
    ("warehouse", "Warehouse"),
    ("new_length", "New Length"),
    ("ready_pc", "Ready PC"),
    ("ready_weight", "Ready Qty"),
    ("reserved_pc", "Reserved PC"),
    ("reserved_weight", "Reserved Qty"),
    ("qc_accepted_pc", "QC Accepted PC"),
    ("clearence", "QC Accepted Qty"),
    ("qc_rejected_pc", "QC Rejected PC"),
    ("after_clr_rejected", "QC Rejected Qty"),
    ("under_inspection_pc", "Under Inspection PC"),
    ("pending_clr", "Under Inspection Qty"),
    ("pending_ready_pc", "Pending To Ready PC"),
    ("pending_ready_weight", "Pending To Ready Qty"),
    ("dispatch_pcs", "Dispatch PCS"),
    ("dispatch_weight", "Dispatch Qty"),
    ("balance_pcs", "SO Balance PCS"),
    ("balance_weight", "SO Balance Qty"),
    ("rfd_pc", "RFD PC"),
    ("rfd", "RFD Qty"),
    ("so_warehouse", None),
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
    if row.get("so_status") in ("Completed", "Closed") or cint(row.get("line_closed")):
        return True
    return flt(row.get("balance_pcs")) <= 0 and flt(row.get("balance_weight")) <= 0.0005


def filter_by_order_status(data, order_status, complete_orders=None):
    """order_status: "Complete", "Incomplete", or blank for all lines.

    Judged per whole order: an order is Complete when every line of it is
    (team feedback 7, 3 Dec 2026: MU-SO26-00526 showed under both). The
    Complete orders come in complete_orders, worked out on all lines of the
    order, including lines a Type or Item filter leaves out; without it, the
    lines given are judged.
    """
    if order_status not in ("Complete", "Incomplete"):
        return data
    if complete_orders is None:
        incomplete = {r.get("sales_order") for r in data if not line_is_complete(r)}
        complete_orders = {r.get("sales_order") for r in data} - incomplete
    want = order_status == "Complete"
    return [r for r in data if (r.get("sales_order") in complete_orders) == want]


def balance_weight_after_pieces(pcs, balance_pcs, balance_weight):
    """SO Balance Qty is 0 once a line with pieces has no pieces left to send.

    Bars weigh a little off the order weight, so the qty balance was left at
    a few kg when every piece had gone (team feedback 7, PO 9b: MU-SO26-00307
    FG000911, 0 pcs and 0.009 t). More pieces sent than ordered also gives 0;
    a qty balance with pieces still to send is left as it is.
    """
    if flt(pcs) > 0 and flt(balance_pcs) <= 0:
        return 0
    return balance_weight


def settle_by_pieces(row):
    """Pending To Ready Qty and SO Balance Qty follow the pieces (team feedback 7, PO 9a / 9b).

    A line with pieces whose pieces are all ready needs no more weight made,
    except what was rejected (After CLR), and never more than the weight
    still short: the few kg the bars weigh off the order weight are dropped.
    A line whose pieces are all sent has no qty balance. RFD Qty follows RFD
    PC the same way: no pieces ready to dispatch, no qty (MU-SO26-00526 showed
    RFD 0 PC with -0.025 t and 0.12 t, browser check of 3 Dec).
    """
    if row.get("batch_row"):
        # Show Batch Wise: settled per line when the rows were built (batch_rows_of_line).
        return row
    pcs = flt(row.get("pcs"))
    if pcs > 0 and flt(row.get("pending_ready_pc")) <= 0:
        row["pending_ready_weight"] = max(0, min(
            flt(row.get("after_clr_rejected")), flt(row.get("pending_ready_weight"))
        ))
    row["balance_weight"] = balance_weight_after_pieces(pcs, row.get("balance_pcs"), row.get("balance_weight"))
    if pcs > 0 and "rfd_pc" in row and flt(row.get("rfd_pc")) <= 0:
        row["rfd"] = 0
    return nothing_below_zero(row)


def nothing_below_zero(row):
    """RFD Qty and SO Balance Qty of a line are never below 0 (team feedback 22, MAD-245).

    "We are filtering Order Status: Complete, but the RFD and balance figures do
    not match the PO Sheet": a line sent beyond what was ready or ordered was
    negative here and 0 in SO Consolidated Status (their 20 Dec ask), so the
    totals of the two reports differed. Pieces are left as they are."""
    for field in ("rfd", "balance_weight"):
        if row.get(field) is not None and flt(row[field]) < 0:
            row[field] = 0
    return row


def complete_orders_of(sales_orders, bulk, item_filter=None):
    """Names of the orders whose every line is complete, judged on all lines of the order.

    Without an Item filter the run's lines are every line of the order; with
    one, the order's other lines and their dispatch are read here.
    """
    status = {so.name: so.status for so in sales_orders}
    if item_filter:
        lines = order_lines(list(status))
        dispatch = LineDispatch([l.name for l in lines]).dispatch
    else:
        lines = [l for name in status for l in bulk.so_items(name)]
        dispatch = bulk.dispatch
    incomplete = set()
    for l in lines:
        dispatch_pcs, dispatch_qty = dispatch(l.name)
        balance_pcs = flt(l.pieces) - dispatch_pcs
        row = {
            "so_status": status.get(l.parent),
            "balance_pcs": balance_pcs,
            "balance_weight": balance_weight_after_pieces(l.pieces, balance_pcs, flt(l.qty) - dispatch_qty),
        }
        if not line_is_complete(row):
            incomplete.add(l.parent)
    return set(status) - incomplete


def reserved_excluding_rejected(sre_qty_by_warehouse):
    """Reserved qty of a line in every warehouse but a rejected one.

    Clearance counted only the line's own warehouse; reservations made by
    the Batch Wise Reservation Tool or a Party Transfer usually sit in
    another (team feedback 7, PO 5: MU-SO26-00322 line 1u8sf3645r showed
    80.091 of 119.211 reserved).
    """
    return sum(qty for wh, qty in sre_qty_by_warehouse.items() if not is_rejected_warehouse(wh))


def take_reserved(remaining_by_wh, preferred, cap):
    """Take up to cap from the line's remaining reservations: the preferred
    warehouses first, then any other warehouse that is not a rejected one.
    remaining_by_wh is reduced by what is taken."""
    taken = 0
    order = [wh for wh in preferred if wh] + sorted(wh for wh in remaining_by_wh if wh not in preferred)
    seen = set()
    for wh in order:
        if wh in seen or taken >= cap:
            continue
        seen.add(wh)
        if is_rejected_warehouse(wh):
            continue
        qty = min(flt(remaining_by_wh.get(wh)), cap - taken)
        if qty > 0:
            remaining_by_wh[wh] = flt(remaining_by_wh.get(wh)) - qty
            taken += qty
    return taken


def work_order_of_line(wo_line, so_name, soi_name):
    """A Work Order (its (order, order line), or None) belongs to the line
    unless it was made for another line of the same order."""
    if not wo_line:
        return True
    wo_so, wo_item = wo_line
    return not (wo_so == so_name and wo_item and wo_item != soi_name)


def finish_row_of_line(pwo, so_name, soi, bulk):
    """A Finish Work Order row belongs to the line unless its Work Order was
    made for another line of the same order.

    Ready was matched by order + item + length only, so two lines of the same
    item and length each showed every Finish row of both (team feedback 7, PO
    sheet open point 5). A row without a Work Order, or whose Work Order has
    no order line or belongs to another order (a variation), keeps the old
    match.

    A row made unplanned gets a new Work Order without an order; the order's
    own Work Order is kept as its Old Work Order, and that one names the line.
    It used to match every line of the item (MU-SO26-00695: one unplanned bar
    showed on all four FG001624 lines, two rejected bars on all six FG001681
    lines)."""
    work_order = pwo.get("work_order")
    if cint(pwo.get("make_it_unplanned")) and pwo.get("old_work_order"):
        work_order = pwo.old_work_order
    if not work_order:
        return True
    return work_order_of_line(bulk.work_order_line(work_order), so_name, soi.name)


def line_work_orders(so_name, soi, work_orders, pwo_rows, bulk):
    """Work Orders whose rejections belong to this order line.

    Rejections were matched by order + item, so an order with the same item
    on several lines showed every line's rejections on each (team feedback 7,
    PO 12: MU-SO26-00664 has three FG001451 lines). A Work Order made for
    another line of the same order is left out now; one without an order
    line, or made for another order (a variation), still counts.
    """
    def of_this_line(name, wo_line=None):
        return work_order_of_line(wo_line or bulk.work_order_line(name), so_name, soi.name)

    names = [wo.name for wo in work_orders if of_this_line(wo.name, (wo.sales_order, wo.sales_order_item))]
    names += [pwo.work_order for pwo in pwo_rows if pwo.work_order and of_this_line(pwo.work_order)]
    return sorted(set(names))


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
            "label": "PO No",
            "fieldname": "po_no",
            "fieldtype": "Data",
            "width": 120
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
        {"label": "Reserved PC", "fieldname": "reserved_pc", "fieldtype": "Float", "width": 110},
        {"label": "Reserved Qty", "fieldname": "reserved_weight", "fieldtype": "Float", "width": 120},
        {"label": "QC Accepted PC", "fieldname": "qc_accepted_pc", "fieldtype": "Float", "width": 120},
        {"label": "QC Rejected PC", "fieldname": "qc_rejected_pc", "fieldtype": "Float", "width": 120},
        {"label": "Under Inspection PC", "fieldname": "under_inspection_pc", "fieldtype": "Float", "width": 140},
        {"label": "RFD PC", "fieldname": "rfd_pc", "fieldtype": "Float", "width": 100},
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
            # Data, not a Link: ERPNext shows an Item link as "code: name"
            # when the row has item_name (team feedback 7, 3 Dec 2026).
            "label": "Item Code",
            "fieldname": "item_code",
            "fieldtype": "Data",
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
            "disable_total": 1,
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
    negative qty and net off, their pieces too (a return row keeps its pieces
    positive, team feedback 7, Q6).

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
    return sum(dispatched_pieces(d) for d in rows), sum(flt(d.qty) for d in rows)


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


def order_names(value):
    """The Sales Order filter as a list of order names.

    The PO Sheet and SO Consolidated Status pick several orders (team feedback
    12, 10 Dec 2026, MAD-202: "on the same pattern as ... multiple parties
    selection and multiple item selection"); FG Pending To Roll and saved
    links still send one name.
    """
    if not value:
        return []
    if isinstance(value, str):
        value = value.strip()
        if not value.startswith("["):
            return [value]
        value = frappe.parse_json(value)
    return [v for v in value if v]


def po_numbers(value):
    """The PO No filter: a list of PO numbers from the multi-select, or typed text.

    The PO Sheet and SO Consolidated Status pick several PO numbers (team feedback
    13, 14 Dec 2026, MAD-202: multi-select on PO Number, like Sales Order). FG
    Pending To Roll and saved links still send text, matched as before (contains).
    Returns (list, None) or (None, text).
    """
    if not value:
        return None, None
    if isinstance(value, str):
        text = value.strip()
        if not text.startswith("["):
            return None, text
        value = frappe.parse_json(text)
    values = [v for v in value if v]
    return (values or None), None


@frappe.whitelist()
def po_number_options(txt=None, party_name=None):
    """PO numbers of orders that are not cancelled, for the PO No multi-select. With parties
    chosen in the report, only theirs (team feedback 23, 24 Dec 2026)."""
    txt = (txt or "").strip()
    filters = {"docstatus": ["!=", 2], "po_no": ["like", f"%{txt}%"] if txt else ["is", "set"]}
    parties = frappe.parse_json(party_name) if (party_name or "").startswith("[") else party_name
    if parties:
        filters["customer"] = ["in", [parties] if isinstance(parties, str) else parties]
    rows = frappe.get_all(
        "Sales Order",
        filters=filters,
        fields=["po_no", "customer_name"],
        order_by="transaction_date desc",
        limit_page_length=500,
    )
    seen, out = set(), []
    for r in rows:
        if r.po_no and r.po_no not in seen:
            seen.add(r.po_no)
            out.append({"value": r.po_no, "description": r.customer_name or ""})
        if len(out) >= 50:
            break
    return out


def get_data(filters):
    filters = filters or {}

    so_filters = {}

    orders = order_names(filters.get("sales_order"))
    if orders:
        so_filters["name"] = ["in", orders]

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

    po_list, po_text = po_numbers(filters.get("po_no"))
    if po_list:
        so_filters["po_no"] = ["in", po_list]
    elif po_text:
        so_filters["po_no"] = ["like", f"%{po_text}%"]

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
            "transaction_date", "status", "quality_required"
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
        settle_by_pieces(row)
        clear_pending_production_of_finished_order(row)
    order_status = filters.get("order_status")
    if order_status in ("Complete", "Incomplete"):
        return filter_by_order_status(data, order_status, complete_orders_of(sales_orders, bulk, item_filter))
    return data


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
            made_rejected = ZERO
            warehouse_display = ""

            # ===================================
            # MANUFACTURING ITEMS
            # ===================================
            if soi.is_manufacture:

                work_orders = bulk.work_orders(so.name, soi.item_code)

                all_pwo_rows = bulk.pwo_rows(so.name, soi.item_code)

                matching_pwo_rows = []
                for pwo in all_pwo_rows:
                    if pwo.item_name and soi.item_name and pwo.item_name != soi.item_name:
                        continue
                    # Bars made into For Mill (EXTRA) are extra stock, not the
                    # line's: not Ready, QC Accepted or RFD in either view (15 Dec
                    # 2026: 267.7 t on 132 open lines of the 12 Dec copy counted
                    # as Ready). Stock reserved to the line from there still
                    # counts, as Reserved.
                    if made_into_for_mill(pwo, bulk):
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

                    if (is_direct_match or is_variation) and finish_row_of_line(pwo, so.name, soi, bulk):
                        matching_pwo_rows.append(pwo)

                all_wo_names = line_work_orders(so.name, soi, work_orders, matching_pwo_rows, bulk)

                # Rows the Finish Work Order made straight into a rejected
                # warehouse are not Ready: they are QC Rejected (team feedback
                # 10, 3.1).
                made_rejected = ZERO
                for pwo in matching_pwo_rows:
                    if made_into_rejected(pwo, bulk.rejected_warehouses):
                        made_rejected = made_rejected + PcQty(pwo.ready_pieces, pwo.ready_qty)
                total_ready_pc = sum(
                    flt(pwo.ready_pieces) for pwo in matching_pwo_rows
                    if not made_into_rejected(pwo, bulk.rejected_warehouses)
                )
                total_ready_weight = sum(
                    flt(pwo.ready_qty) for pwo in matching_pwo_rows
                    if not made_into_rejected(pwo, bulk.rejected_warehouses)
                )

                clearence = flt(soi.stock_reserved_qty)

                sre_rows = bulk.reservations(so.name, soi.name)

                if not clearence:
                    clearence = sum(flt(sre.reserved_qty) for sre in sre_rows)

                sre_qty_by_warehouse = reserved_qty_by_warehouse(sre_rows)


                # QC of the line's own production (team feedback 7, Q5): Stock
                # Transfers of its manufacture entries out of Quality Inspection
                # accept it, to a rejected warehouse reject it. Made straight
                # into a good warehouse counts as accepted.
                own_sources = bulk.stock_entries(all_wo_names) if all_wo_names else []
                production_qc = production_qc_warehouses(bulk)
                st_accepted, own_rejected, st_rejected_late = transfer_split(
                    bulk.transfers(soi.item_code, own_sources), production_qc, bulk.rejected_warehouses
                )
                made_outside_qc = ZERO
                for pwo in matching_pwo_rows:
                    if pwo.target_warehouse not in production_qc and not made_into_rejected(
                        pwo, bulk.rejected_warehouses
                    ):
                        made_outside_qc = made_outside_qc + PcQty(pwo.ready_pieces, pwo.ready_qty)
                accepted_production = st_accepted + made_outside_qc - st_rejected_late

                ready_pc = total_ready_pc
                ready_weight = total_ready_weight

                all_batches = []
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
                                pwo_length_map[pwo.name] = length_val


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

                    wh_qty_map = batch_warehouse_qty(bulk, soi.item_code, batch_no)
                    # What of the line's own batch sits in For Mill (EXTRA) is
                    # no longer the line's (team feedback 17): not listed.
                    in_for_mill = {wh for wh in wh_qty_map if wh in (getattr(bulk, "for_mill_warehouses", None) or ())}
                    current_whs = sorted(set(wh_qty_map) - in_for_mill)

                    if current_whs:
                        pwo_warehouse_map[pwo.name] = current_whs
                        pwo_warehouse_qty_map[pwo.name] = wh_qty_map
                        current_warehouses.update(current_whs)
                    elif in_for_mill:
                        pwo_warehouse_map[pwo.name] = []
                    elif pwo.target_warehouse:
                        pwo_warehouse_map[pwo.name] = [pwo.target_warehouse]
                        current_warehouses.add(pwo.target_warehouse)

                warehouse_display = ", ".join(sorted(current_warehouses)) if current_warehouses else ""

            # ===================================
            # TRADING ITEMS
            # ===================================
            else:
                # Extra stock received into For Mill (EXTRA) is not the line's
                # (team feedback 16, item 10), as bars made there (1df7ad6).
                pr_items = [pr for pr in bulk.pr_items(so.name, soi.name) if not received_into_for_mill(pr, bulk)]

                ready_pc = sum(flt(pr.pieces) for pr in pr_items)
                ready_weight = sum(flt(pr.qty) for pr in pr_items)

                # ============================================
                # Calculate after_clr_rejected for Trading
                # Check each batch's current (primary) warehouse for
                # rejected warehouse. Also collect ALL current
                # warehouses per batch for the display column.
                # ============================================
                after_clr_rejected = 0
                own_rejected = ZERO
                pr_in_qc = ZERO
                pr_rejected_qty_map = {}  # Track rejected qty per PR item
                pr_current_warehouses_map = {}  # Full warehouse list per PR item (for display)
                pr_qc_map = {}  # (rejected, in QC) per PR item, for its batch row

                for pr in pr_items:
                    batch_no = pr.batch_no or ""
                    pr_qty = flt(pr.qty)

                    if not batch_no or pr_qty <= 0:
                        pr_rejected_qty_map[pr.name] = 0
                        continue

                    # Get qty currently sitting in EACH warehouse for this batch
                    wh_qty_map = batch_warehouse_qty(bulk, soi.item_code, batch_no)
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
                    # Still in a Quality Inspection warehouse: not accepted yet.
                    in_qc = min(
                        sum(q for wh, q in wh_qty_map.items() if wh in bulk.qc_warehouses),
                        max(0, pr_qty - rejected_qty),
                    )
                    pr_pieces = flt(pr.pieces)
                    pr_rejected = PcQty(round(pr_pieces * rejected_qty / pr_qty), rejected_qty)
                    pr_waiting = PcQty(round(pr_pieces * in_qc / pr_qty), in_qc)
                    pr_qc_map[pr.name] = (pr_rejected, pr_waiting)
                    own_rejected = own_rejected + pr_rejected
                    pr_in_qc = pr_in_qc + pr_waiting

                # Bought stock is accepted once out of Quality Inspection.
                accepted_production = PcQty(ready_pc, ready_weight) - own_rejected - pr_in_qc

                sre_rows = bulk.reservations(so.name, soi.name)
                sre_qty_by_warehouse = reserved_qty_by_warehouse(sre_rows)

                all_batches = []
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
                        pr_length_map[pr.name] = length_val
                    if pr.warehouse:
                        pr_warehouse_map[pr.name] = pr.warehouse


                # -----------------------------------
                # CURRENT WAREHOUSE(S) -- show every warehouse the
                # batch(es) currently sit in, not just one.
                # -----------------------------------
                current_warehouses = set()

                for batch in set(all_batches):
                    if not batch:
                        continue

                    current_whs = sorted(batch_warehouse_qty(bulk, soi.item_code, batch))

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
            after_mfg = max(0, total_weight - ready_weight)

            grade, section = get_grade_and_section(soi.item_code, soi.item_name, bulk.grade(soi.item_code))

            dispatch_pcs, dispatch_weight = bulk.dispatch(soi.name)

            balance_pcs = total_pcs - dispatch_pcs
            balance_weight = total_weight - dispatch_weight

            location = bulk.city(so.customer_address)

            # QC columns (team feedback 7: PO 3, 4, 5; answer Q5). Pending To
            # Ready = SO - Ready - Reserved + Rejected: rejected weight is part
            # of Ready and must be made again (added before clamping at 0, so
            # 10 ordered, 12 made, 3 rejected leaves 1).
            line_qc = cint(soi.get("quality_required"))
            reserved, reserved_in_qc = reservation_split(
                list(sre_rows) + bulk.held(soi.name), bulk.qc_warehouses, bulk.rejected_warehouses
            )
            hold_rejected = transfer_split(
                bulk.hold_transfers(soi.name), bulk.qc_warehouses, bulk.rejected_warehouses
            )[1]
            if soi.is_manufacture:
                given_rows = list(bulk.given_away(soi.name))
                given_rows += written_off_rows(matching_pwo_rows, pwo_batch_map, bulk, given_rows)
                given_rows += moved_to_for_mill_rows(matching_pwo_rows, pwo_batch_map, bulk, given_rows)
            else:
                given_rows = bulk.given_away(soi.name)
            # Customer returns of the line (team feedback 7, Q6): not delivered,
            # and not ready to dispatch either (see qc_figures).
            returned = PcQty(*bulk.returned(soi.name))
            so_figure = PcQty(total_pcs, total_weight)
            dispatched = PcQty(dispatch_pcs, dispatch_weight)

            # -----------------------------------
            # APPEND DATA
            # -----------------------------------
            given = ZERO
            for g in given_rows:
                given = given + PcQty(g.transfer_pieces, g.transfer_qty)
            line_figures = qc_figures(
                line_qc, so_figure, dispatched,
                ready=PcQty(ready_pc, ready_weight),
                given=given,
                reserved=reserved,
                reserved_in_qc=reserved_in_qc,
                hold_rejected=hold_rejected,
                returned=returned,
                rejected=own_rejected,
                accepted_production=accepted_production,
                made_rejected=made_rejected,
            )

            line_row = {
                "customer": so.customer,
                "party_name": so.customer_name,
                "sales_order": so.name,
                "sales_order_item": soi.name,
                "so_status": so.status,
                # MAD-246: closed by Close Lines; complete, nothing more to make.
                "line_closed": cint(soi.get("madhav_line_closed")),
                "so_date": so.transaction_date,
                "item_name": soi.item_name,
                "grade": grade,
                "po_no": so.po_no,
                "section": section,
                "so_warehouse": soi.warehouse,
                "length": soi.length_size,
                "new_length": "",
                "batch_no": "",
                "pcs": total_pcs,
                "assorted_length": soi.assorted_length,
                "total_weight": total_weight,
                "after_mfg": after_mfg,
                **line_figures,
                "dispatch_pcs": dispatch_pcs,
                "dispatch_weight": dispatch_weight,
                "balance_pcs": balance_pcs,
                "balance_weight": balance_weight,
                "po_date": so.po_date,
                "item_code": soi.item_code,
                "delivery_date": so.delivery_date,
                "rate": soi.rate,
                "location": location,
                "warehouse": warehouse_display,
            }

            if not show_batch_wise_flag:
                data.append(line_row)
                continue

            # Show Batch Wise (team feedback 13, MAD-201): one row per batch.
            if soi.is_manufacture:
                parts = production_batch_parts(
                    matching_pwo_rows, pwo_batch_map, pwo_length_map, pwo_warehouse_map, soi.item_code, bulk
                )
            else:
                parts = purchase_batch_parts(pr_items, pr_batch_map, pr_length_map, pr_current_warehouses_map, pr_qc_map)
            data.extend(batch_rows_of_line(
                line_row, parts, soi, bulk, line_qc, so_figure, dispatched,
                list(sre_rows) + bulk.held(soi.name), given_rows,
            ))

    return data


def made_into_rejected(pwo, rejected_warehouses):
    """A Finish Work Order row the mill sent straight to a rejected warehouse."""
    return bool(pwo.get("target_warehouse")) and pwo.get("target_warehouse") in (rejected_warehouses or ())


def made_into_for_mill(pwo, bulk):
    """A Finish Work Order row made into For Mill (EXTRA): extra bars, not the order's.

    Team feedback 13 (MAD-201): "For mill warehouse will not fetch in this; it
    is extra material under unplanned". Show Batch Wise leaves these batches
    out (MU-SO26-00442 FG000407: MUBT-16158/59/60, 2 bars each, unplanned),
    and since 16 Dec the line view leaves them out of Ready too."""
    return bool(pwo.get("target_warehouse")) and pwo.get("target_warehouse") in (
        getattr(bulk, "for_mill_warehouses", None) or ()
    )


def delivered_from_for_mill(r, bulk, item_code=None, batch_no=None):
    """A reservation of For Mill (EXTRA) stock delivered in full (one row of reserved_batch_rows).

    Team feedback 17 (17 Dec 2026), MAD-226 / 239: Show Batch Wise filtered on
    "for" still listed batches reserved from For Mill to a line and delivered
    long ago (MU-SO26-00381 MUBT-12413, 29 Sep; MU-SO26-00435 MUBT-12048 ...),
    Reserved = Dispatch, RFD 0. Such a batch has no row of its own; its Reserved
    and Dispatch stay on the line (its first row). A For Mill reservation with
    something still to deliver keeps its row.

    The same when the reservation was of another warehouse but the batch's
    stock now sits in For Mill (EXTRA): local browser check, 18 Dec, live copy,
    MU-SO26-00557 MUBT-15522, reserved from Finished Goods and delivered in
    full, the rest of the batch moved into For Mill when the order was closed
    on 17 Dec; its row showed only For Mill extra stock, Reserved = Dispatch."""
    for_mill = getattr(bulk, "for_mill_warehouses", None) or ()
    reserved = flt(r.get("sre_reserved_qty"))
    if not (reserved > 0 and flt(r.get("sre_delivered_qty")) >= reserved - 0.0005):
        return False
    if r.get("warehouse") in for_mill:
        return True
    if not (item_code and batch_no and for_mill):
        return False
    now = batch_warehouse_qty(bulk, item_code, batch_no) or {}
    return any(wh in for_mill and flt(qty) > 0 for wh, qty in now.items())


def received_into_for_mill(pr, bulk):
    """A Purchase Receipt row received into For Mill (EXTRA): extra stock, not the order's.

    Team feedback 16 (16 Dec 2026), item 10: "In Trading, extra stock is added
    as one manual line in the Purchase Receipt and it should not reflect in the
    PO Sheet." Left out of both views, as bars made into For Mill (EXTRA)."""
    return bool(pr.get("warehouse")) and pr.get("warehouse") in (getattr(bulk, "for_mill_warehouses", None) or ())


def production_qc_warehouses(bulk):
    """Where the line's own production waits for QC: Quality Inspection, and
    Restraight / Rework / Bubbling (team feedback 16, item 13: bars the Finish
    Work Order made into Restraight showed as QC Accepted before inspection)."""
    return set(bulk.qc_warehouses) | set(getattr(bulk, "awaiting_qc_warehouses", None) or ())


def batch_warehouse_qty(bulk, item_code, batch_no):
    """{warehouse: qty} the batch holds now (team feedback 16, MAD-226: the
    Warehouse column listed every warehouse the batch had passed through while
    the item had stock there). Stand-ins for the bulk loader without the
    batch's own balance give it from their ledger rows, as before."""
    own = getattr(bulk, "batch_warehouse_qty", None)
    if own:
        return own(item_code, batch_no)
    return get_warehouse_qty_map_from_sle(bulk.sle_by_batch(item_code, batch_no))


def new_batch_part(batch_no, new_length=""):
    """One batch row of an order line, before the line's reservations, dispatch and so on are added."""
    return frappe._dict(
        batch_no=batch_no or "", new_length=new_length or "", warehouses=set(),
        ready=ZERO, made_rejected=ZERO, rejected=ZERO, accepted=ZERO,
    )


def production_batch_parts(pwo_rows, pwo_batch_map, pwo_length_map, pwo_warehouse_map, item_code, bulk):
    """{batch: part} of a manufacturing line: its Finish Work Order rows by batch, in their order.

    The same figures as the line view takes for the whole line, per batch: Ready
    (less what the mill made straight into a rejected warehouse), QC Rejected,
    and what QC accepted. A row without a batch is a part of its own."""
    parts = {}
    production_qc = production_qc_warehouses(bulk)
    for pwo in pwo_rows:
        if made_into_for_mill(pwo, bulk):
            continue
        batch = pwo_batch_map.get(pwo.name, "")
        part = parts.setdefault(batch or ("row", pwo.name), new_batch_part(batch, pwo_length_map.get(pwo.name, "")))
        ready, made_rejected = PcQty(pwo.ready_pieces, pwo.ready_qty), ZERO
        if made_into_rejected(pwo, bulk.rejected_warehouses):
            made_rejected, ready = ready, ZERO
        accepted, rejected, rejected_late = transfer_split(
            bulk.transfers(item_code, [pwo.stock_entry_reference] if pwo.stock_entry_reference else []),
            production_qc, bulk.rejected_warehouses,
        )
        if pwo.target_warehouse not in production_qc:
            accepted = accepted + ready
        part.ready = part.ready + ready
        part.made_rejected = part.made_rejected + made_rejected
        part.rejected = part.rejected + rejected
        part.accepted = part.accepted + accepted - rejected_late
        part.warehouses.update(pwo_warehouse_map.get(pwo.name) or [])
    return parts


def purchase_batch_parts(pr_items, pr_batch_map, pr_length_map, pr_warehouses_map, pr_qc_map):
    """{batch: part} of a trading line: its Purchase Receipt rows by batch."""
    parts = {}
    for pr in pr_items:
        batch = pr_batch_map.get(pr.name, "")
        part = parts.setdefault(batch or ("row", pr.name), new_batch_part(batch, pr_length_map.get(pr.name, "")))
        ready = PcQty(pr.pieces, pr.qty)
        rejected, in_qc = pr_qc_map.get(pr.name, (ZERO, ZERO))
        part.ready = part.ready + ready
        part.rejected = part.rejected + rejected
        part.accepted = part.accepted + ready - rejected - in_qc
        part.warehouses.update(pr_warehouses_map.get(pr.name) or ([pr.warehouse] if pr.warehouse else []))
    return parts


def reserved_batch_rows(rows, rejected_warehouses):
    """[(batch, row)] of a line's reservations, one per reserved batch, for reservation_split.

    A reservation's batches are its Serial and Batch Entry rows (r.batches); a
    QC hold carries its batch_no. A reservation without a batch gives batch ""."""
    out = []
    for r in rows or []:
        batches = r.get("batches")
        if batches:
            for b in batches:
                out.append((b.batch_no or "", frappe._dict(
                    reserved_qty=b.qty, pieces=b.pieces, warehouse=r.get("warehouse"),
                    from_voucher_type=r.get("from_voucher_type"),
                    sre_reserved_qty=r.get("reserved_qty"), sre_delivered_qty=r.get("delivered_qty"),
                )))
        else:
            out.append((r.get("batch_no") or "", r))
    return out


# Order-line figures: on the first batch row only (team feedback 13, MAD-201).
LINE_ONLY_FIELDS = (
    "pcs", "total_weight", "pending_ready_pc", "pending_ready_weight", "balance_pcs", "balance_weight", "after_mfg",
)


def batch_rows_of_line(line_row, parts, soi, bulk, line_qc, so_figure, dispatched, reservation_rows, given_rows):
    """The Show Batch Wise rows of one order line (team feedback 13, MAD-201).

    One row per batch: the line's own batches (made by its Finish Work Order,
    or bought, for trading), then the batches reserved to it from free stock.
    Each row has its batch's Ready, Reserved, QC, Dispatch and RFD. The line's
    own figures (SO Pcs / Qty, Pending To Ready, SO Balance) are on the first
    row only, as the line view has them, so every column adds up. What has no
    batch row (a reservation or dispatch without a batch, or of another batch)
    goes on the first row, so the rows add up to the line. A line with no
    batch is one row, as in the line view.
    """
    parts = dict(parts)
    reserved_rows = reserved_batch_rows(reservation_rows, bulk.rejected_warehouses)
    for batch, r in reserved_rows:
        if (batch and batch not in parts and is_reserved_source(r.get("from_voucher_type"))
                and r.get("warehouse") not in bulk.rejected_warehouses
                and not delivered_from_for_mill(r, bulk, soi.item_code, batch)):
            part = parts[batch] = new_batch_part(batch, bulk.batch_length(batch))
            part.warehouses.update(sorted(batch_warehouse_qty(bulk, soi.item_code, batch))
                or ([r.warehouse] if r.get("warehouse") else []))
    if not parts:
        return [line_row]

    keys = list(parts)
    row_batches = {parts[k].batch_no for k in keys if parts[k].batch_no}

    def by_batch(amounts):
        """{batch: PcQty} of the batch rows, and the rest (for the first row)."""
        rows, rest = {}, ZERO
        for batch, amount in amounts:
            if batch and batch in row_batches:
                rows[batch] = rows.get(batch, ZERO) + amount
            else:
                rest = rest + amount
        return rows, rest

    reservations, reservations_left = {}, []
    for batch, r in reserved_rows:
        if batch and batch in row_batches:
            reservations.setdefault(batch, []).append(r)
        else:
            reservations_left.append(r)
    hold_rows = {}
    for t in bulk.hold_transfers(soi.name):
        hold_rows.setdefault(t.get("batch") or "", []).append(t)
    hold_rejected, hold_rejected_left = by_batch(
        (batch, transfer_split(rows, bulk.qc_warehouses, bulk.rejected_warehouses)[1])
        for batch, rows in hold_rows.items()
    )
    given, given_left = by_batch((g.batch_no, PcQty(g.transfer_pieces, g.transfer_qty)) for g in given_rows)
    returned_by_batch = getattr(bulk, "returned_by_batch", None)
    returned, _ = by_batch((returned_by_batch(soi.name) if returned_by_batch else {}).items())
    returned_left = PcQty(*bulk.returned(soi.name))
    for v in returned.values():
        returned_left = returned_left - v
    dispatch, dispatch_left = split_dispatch_by_batch(dispatched, bulk.dispatch_by_batch(soi.name), row_batches)

    line = settle_by_pieces(dict(line_row))
    out = []
    for i, key in enumerate(keys):
        part, first = parts[key], i == 0
        batch = part.batch_no

        def take(by, left):
            value = by.get(batch, ZERO) if batch else ZERO
            return value + left if first else value

        reserved, reserved_in_qc = reservation_split(
            reservations.get(batch, []) if batch else [], bulk.qc_warehouses, bulk.rejected_warehouses
        )
        if first:
            left, left_in_qc = reservation_split(reservations_left, bulk.qc_warehouses, bulk.rejected_warehouses)
            reserved, reserved_in_qc = reserved + left, reserved_in_qc + left_in_qc
        row_dispatch = take(dispatch, dispatch_left)
        figures = qc_figures(
            line_qc, so_figure, row_dispatch,
            ready=part.ready,
            given=take(given, given_left),
            reserved=reserved,
            reserved_in_qc=reserved_in_qc,
            hold_rejected=take(hold_rejected, hold_rejected_left),
            returned=take(returned, returned_left),
            rejected=part.rejected,
            accepted_production=part.accepted,
            made_rejected=part.made_rejected,
            line_dispatch=dispatched,
        )
        row = dict(line_row, **figures)
        row.update({
            "batch_row": 1,
            "batch_no": batch,
            "new_length": part.new_length,
            "warehouse": ", ".join(sorted(part.warehouses)),
            "dispatch_pcs": row_dispatch.pcs,
            "dispatch_weight": row_dispatch.qty,
        })
        # RFD Qty follows RFD PC on each row, as settle_by_pieces does for a line.
        if flt(line_row.get("pcs")) > 0 and flt(row["rfd_pc"]) <= 0:
            row["rfd"] = 0
        for field in LINE_ONLY_FIELDS:
            row[field] = line.get(field) if first else None
        out.append(row)
    return without_empty_batch_rows(out)


# What a batch row shows of its batch (team feedback 13 layout, MAD-201).
BATCH_FIGURE_FIELDS = (
    "ready_pc", "ready_weight", "reserved_pc", "reserved_weight", "qc_accepted_pc", "clearence",
    "qc_rejected_pc", "after_clr_rejected", "under_inspection_pc", "pending_clr",
    "dispatch_pcs", "dispatch_weight", "rfd_pc", "rfd",
)


def batch_row_is_empty(row):
    """Nothing of the batch on the row: no Ready, Reserved, QC Accepted / Rejected,
    Under Inspection, Dispatch or RFD (pieces or qty)."""
    return all(abs(flt(row.get(field))) < 0.0005 for field in BATCH_FIGURE_FIELDS)


def without_empty_batch_rows(rows):
    """A line's batch rows less the ones that carry nothing.

    Team feedback 16 (16 Dec 2026), MAD-201: "Batch number is visible although
    we don't have any ready qty/pcs and reserved qty/pcs" (STP00264: batches in
    Quality Inspection and Finished Goods with every figure 0, e.g. bars made for
    the line and then issued out or given to another order). The line's own
    figures (SO, Pending To Ready, SO Balance) move to the first row left. A
    line whose every batch row is empty is one row without a batch, as a line
    that has none."""
    kept = [r for r in rows if not batch_row_is_empty(r)]
    if len(kept) == len(rows):
        return rows
    first = rows[0]
    if not kept:
        return [dict(first, batch_no="", new_length="", warehouse="")]
    if kept[0] is not first:
        kept[0] = dict(kept[0], **{field: first.get(field) for field in LINE_ONLY_FIELDS})
    return kept


def split_dispatch_by_batch(dispatched, by_batch, row_batches):
    """({batch: PcQty} of the line's batch rows, PcQty of the rest).

    by_batch is the line's dispatch per batch (returns netted). What went out
    in batches that have no row of the line, or with no batch, is the rest:
    the line's dispatch less the rows' part, so the rows add up to the line.
    """
    rows = {b: v for b, v in (by_batch or {}).items() if b and b in row_batches}
    matched = ZERO
    for v in rows.values():
        matched = matched + v
    return rows, dispatched - matched


def clear_pending_production_of_finished_order(row):
    """A Completed / Closed order needs no more production (team, Observation
    7): Pending To Ready is 0. Ready, Dispatch and Balance are left as they are. So does a line closed
    by Close Lines (MAD-246)."""
    if row.get("so_status") in ("Completed", "Closed") or cint(row.get("line_closed")):
        for field in ("pending_ready_pc", "pending_ready_weight", "after_mfg"):
            # A later batch row leaves the line's figures blank (team feedback 13, MAD-201).
            if row.get(field, 0) is not None:
                row[field] = 0
    return row


def written_off_rows(pwo_rows, pwo_batch_map, bulk, party_given=()):
    """Own production written off by a Material Issue, as rows given away.

    Team feedback 9 (4 Dec 2026), point 3: a bar made for the order and then
    issued out (the 20 Sep write-off, from any warehouse) is no longer the
    order's: like stock given away, it comes off Ready and RFD, and Pending To
    Ready asks for it again. Pieces: the batch's share of the Finish row's
    pieces (the issue entries carry no pieces). Never more than the batch made,
    less what a Party Transfer already gave away.

    Ready is the actual weight (team feedback 12, MAD-187) while the issue
    took the weight in stock, which on older Deliver-as-Qty-off rows was the
    section weight: the issued share of what was posted is given away at the
    actual weight (MU-SO26-00379: all 29.777 t issued, nothing left Ready)."""
    made = {}
    for pwo in pwo_rows or []:
        batch = pwo_batch_map.get(pwo.name)
        if batch:
            pcs, qty, posted = made.get(batch, (0, 0, 0))
            posted_qty = bulk.posted_qty(pwo) if hasattr(bulk, "posted_qty") else flt(pwo.ready_qty)
            made[batch] = (pcs + flt(pwo.ready_pieces), qty + flt(pwo.ready_qty), posted + posted_qty)
    given_before = {}
    for g in party_given or ():
        if g.batch_no:
            given_before[g.batch_no] = given_before.get(g.batch_no, 0) + flt(g.transfer_qty)
    rows = []
    for batch, (pcs, qty, posted) in made.items():
        posted = posted or qty
        issued = min(flt(bulk.written_off(batch)), max(0, posted - given_before.get(batch, 0)))
        if issued <= 0.0005 or qty <= 0 or posted <= 0:
            continue
        share = issued / posted
        rows.append(frappe._dict(
            batch_no=batch,
            transfer_qty=flt(qty * share, 6),
            transfer_pieces=min(pcs, round(pcs * share)),
            source="Material Issue",
        ))
    return rows


def moved_to_for_mill_rows(pwo_rows, pwo_batch_map, bulk, given_before=()):
    """Own production moved into For Mill (EXTRA), as rows given away.

    Team feedback 17 (17 Dec 2026), MAD-226 / 239: closing an order moves its
    free bars into For Mill (EXTRA); the closed line still counted them as
    Ready and RFD (MU-SO26-00416 MUBT-14477 2 bars, MU-SO26-00422 MUBT-14481
    6 bars, moved on 8 Dec). Bars in For Mill are extra stock, not the
    order's, however they got there (team feedback 13: "For mill warehouse
    will not fetch in this"). As written_off_rows: off Ready and RFD; pieces
    are the batch's share of its Finish rows' pieces; never more than the
    batch made less what was given away or written off before."""
    moved_of = getattr(bulk, "moved_to_for_mill", None)
    if not moved_of:
        return []
    made = {}
    for pwo in pwo_rows or []:
        batch = pwo_batch_map.get(pwo.name)
        if batch:
            pcs, qty, posted = made.get(batch, (0, 0, 0))
            posted_qty = bulk.posted_qty(pwo) if hasattr(bulk, "posted_qty") else flt(pwo.ready_qty)
            made[batch] = (pcs + flt(pwo.ready_pieces), qty + flt(pwo.ready_qty), posted + posted_qty)
    before = {}
    for g in given_before or ():
        if g.batch_no:
            before[g.batch_no] = before.get(g.batch_no, 0) + flt(g.transfer_qty)
    rows = []
    for batch, (pcs, qty, posted) in made.items():
        posted = posted or qty
        moved = min(flt(moved_of(batch)), max(0, posted - before.get(batch, 0)))
        if moved <= 0.0005 or qty <= 0 or posted <= 0:
            continue
        share = moved / posted
        rows.append(frappe._dict(
            batch_no=batch,
            transfer_qty=flt(qty * share, 6),
            transfer_pieces=min(pcs, round(pcs * share)),
            source="For Mill (EXTRA)",
        ))
    return rows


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