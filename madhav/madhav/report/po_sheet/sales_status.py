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
    """SO Consolidated Status: one row per order (one customer PO per order)."""
    orders = OrderedDict()
    for r in lines:
        o = orders.get(r.get("sales_order"))
        if o is None:
            o = orders[r.get("sales_order")] = frappe._dict(
                customer=r.get("customer"), party_name=r.get("party_name"),
                sales_order=r.get("sales_order"), so_date=r.get("so_date"),
                po_no=r.get("po_no"), po_date=r.get("po_date"),
                order_qty=0, ready_qty=0, dispatch_qty=0, complete=True,
            )
        o.order_qty += flt(r.get("total_weight"))
        o.ready_qty += flt(r.get("ready_weight"))
        o.dispatch_qty += flt(r.get("dispatch_weight"))
        o.complete = o.complete and po_sheet.line_is_complete(r)
    out = []
    for o in orders.values():
        o.balance_qty = o.order_qty - o.dispatch_qty
        out.append(o)
    return out


def filter_orders(orders, order_status):
    if order_status == "Complete":
        return [o for o in orders if o.complete]
    if order_status == "Incomplete":
        return [o for o in orders if not o.complete]
    return orders


def pending_to_roll(lines):
    """FG Pending To Roll: lines still to be made, grouped by size and grade.

    Returns tree rows: a group row per size + grade with the totals, then its
    order lines (indent 1).
    """
    groups = OrderedDict()
    for r in sorted(lines, key=lambda r: (r.get("section") or "", r.get("grade") or "")):
        weight = flt(r.get("pending_ready_weight"))
        if weight <= 0.0005 or po_sheet.line_is_complete(r):
            continue
        key = (r.get("section") or "", r.get("grade") or "")
        groups.setdefault(key, []).append(r)
    out = []
    for (section, grade), rows in groups.items():
        out.append(frappe._dict(
            section=section, grade=grade, indent=0, is_group=1,
            pending_pcs=sum(max(0, flt(r.get("pending_ready_pc"))) for r in rows),
            pending_weight=sum(flt(r.get("pending_ready_weight")) for r in rows),
        ))
        for r in rows:
            out.append(frappe._dict(
                section=section, grade=grade, indent=1, is_group=0,
                sales_order=r.get("sales_order"), party_name=r.get("party_name"),
                po_no=r.get("po_no"), length=_length_text(r.get("length")), delivery_date=r.get("delivery_date"),
                pending_pcs=max(0, flt(r.get("pending_ready_pc"))),
                pending_weight=flt(r.get("pending_ready_weight")),
            ))
    return out


def _length_text(length):
    """Line length as text, so size + grade rows show it blank rather than 0.00."""
    return f"{flt(length):.2f}" if flt(length) else ""


def pending_orders(lines):
    """Pending Sales Order Sheet: one row per order with weight still to dispatch."""
    orders = OrderedDict()
    for r in lines:
        if po_sheet.line_is_complete(r):
            continue
        balance = max(0, flt(r.get("balance_weight")))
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
