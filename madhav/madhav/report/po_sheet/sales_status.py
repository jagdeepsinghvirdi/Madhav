# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Order-level views built from the PO Sheet's own line figures (team, 30 Nov 2026).

SO Consolidated Status, FG Pending To Roll and Pending Sales Order Sheet use
the PO Sheet rows, so their figures always match the PO Sheet.
"""

from collections import OrderedDict

import frappe
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet

PO_SHEET_FILTERS = ("type", "sales_order", "from_date", "to_date", "party_name", "item_code", "po_no", "sort_by")


def po_sheet_lines(filters, open_orders_only=False):
    """One PO Sheet row per order line, submitted orders only.

    open_orders_only leaves out Completed / Closed orders before any figure
    is worked out (they have nothing pending); every line of the remaining
    orders is returned.
    """
    filters = frappe._dict(filters or {})
    args = {k: filters.get(k) for k in PO_SHEET_FILTERS if filters.get(k)}
    args.update(show_batch_wise=0, submitted_only=1, skip_closed_orders=1 if open_orders_only else 0)
    return po_sheet.get_data(args)


def consolidate_by_order(lines):
    """SO Consolidated Status: one row per order (one customer PO per order).

    Order and Dispatch Qty are the plain sums of the lines. RFD Qty is the sum of
    the PO Sheet's RFD Qty and Order Balance Qty the sum of its SO Balance Qty
    (settled by pieces), each line counted from 0 up (line_total_figure): the
    same figures as the party summary, so the order rows of a party add up to
    its party row (MAD-245, 21 Dec 2026). Before, Ready Qty was the PO Sheet's
    Ready Qty (what was made) and Balance was Order Qty - Dispatch Qty.
    """
    orders = OrderedDict()
    for r in lines:
        o = orders.get(r.get("sales_order"))
        if o is None:
            o = orders[r.get("sales_order")] = frappe._dict(
                customer=r.get("customer"), party_name=r.get("party_name"),
                sales_order=r.get("sales_order"), so_date=r.get("so_date"),
                po_no=r.get("po_no"), po_date=r.get("po_date"),
                order_qty=0, ready_qty=0, dispatch_qty=0, balance_qty=0, complete=True,
            )
        o.order_qty += flt(r.get("total_weight"))
        o.ready_qty += line_total_figure(r, "rfd")
        o.dispatch_qty += flt(r.get("dispatch_weight"))
        o.balance_qty += line_total_figure(r, "balance_weight")
        o.complete = o.complete and po_sheet.line_is_complete(r)
    return list(orders.values())


def filter_orders(orders, order_status):
    if order_status == "Complete":
        return [o for o in orders if o.complete]
    if order_status == "Incomplete":
        return [o for o in orders if not o.complete]
    return orders


def line_total_figure(row, field):
    """A line's figure as a total over several lines takes it: never below 0.

    One over-dispatched line (more sent than ordered, or than was ready) must
    not reduce what the other lines still have pending or ready (MAD-245, team
    feedback 20, 20 Dec 2026). Pending Sales Order Sheet has always summed
    SO Balance Qty this way.
    """
    return max(0, flt(row.get(field)))


def pending_orders(lines):
    """Pending Sales Order Sheet: one row per order with weight still to dispatch."""
    orders = OrderedDict()
    for r in lines:
        if po_sheet.line_is_complete(r):
            continue
        balance = line_total_figure(r, "balance_weight")
        if balance <= 0.0005:
            continue
        o = orders.get(r.get("sales_order"))
        if o is None:
            o = orders[r.get("sales_order")] = frappe._dict(
                po_date=r.get("po_date"), party_name=r.get("party_name"), customer=r.get("customer"),
                po_no=r.get("po_no"), sales_order=r.get("sales_order"), balance_weight=0,
            )
        o.balance_weight += balance
    # Oldest PO first; orders without a PO date at the end.
    return sorted(orders.values(), key=lambda o: (o.po_date is None, str(o.po_date or ""), o.sales_order or ""))
