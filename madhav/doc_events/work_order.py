import frappe
from frappe.utils import flt


def validate(self,method):
    self.db_set("pending_pcs",flt(self.pieces) - flt(self.completed_pcs))
    self.db_set("pending_qty",flt(self.qty) - flt(self.produced_qty))
    set_planned_qty_from_production_plan(self)


def planned_qty_from_production_plan(production_plan_item):
    """Planned Qty of the Production Plan row this Work Order was made from."""
    if not production_plan_item:
        return 0
    return flt(frappe.db.get_value("Production Plan Item", production_plan_item, "planned_qty"), 3)


def set_planned_qty_from_production_plan(doc):
    """Keep the Production Plan's figure on the Work Order (team feedback 5, C1).

    Finish Work Order raises Qty To Manufacture to what the mill made, since
    ERPNext refuses to produce more than the Work Order qty. The plan figure
    was then lost: MFG-WO-2026-04982 showed 1.064 against a plan of 0.670.
    """
    if not doc.meta.has_field("planned_qty_from_pp") or flt(doc.get("planned_qty_from_pp")):
        return
    planned = planned_qty_from_production_plan(doc.get("production_plan_item"))
    if planned:
        doc.planned_qty_from_pp = planned

def recompute_work_order_pieces(sales_order_item):
    """Sales Order Item.work_order_pieces = pieces of its submitted Work
    Orders, counting a Closed one only for the pieces it actually made.

    Recounting (instead of adding on submit and subtracting on cancel) keeps
    the figure right after closes, repeated closes and cancels of closed
    Work Orders."""
    if not sales_order_item:
        return
    total = frappe.db.sql(
        """
        select ifnull(sum(case when status = 'Closed' then least(ifnull(completed_pcs, 0), ifnull(pieces, 0))
            else ifnull(pieces, 0) end), 0)
        from `tabWork Order`
        where sales_order_item = %s and docstatus = 1
            and ifnull(production_plan_sub_assembly_item, '') = ''
        """,
        sales_order_item,
    )[0][0]
    frappe.db.set_value(
        "Sales Order Item", sales_order_item, "work_order_pieces", max(0, flt(total)), update_modified=False
    )


def update_so_pieces_from_work_order(doc, method=None):
    recompute_work_order_pieces(doc.sales_order_item)


def revert_so_pieces_from_work_order(doc, method=None):
    recompute_work_order_pieces(doc.sales_order_item)
