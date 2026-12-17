import frappe
from frappe import _
from frappe.utils import flt
from erpnext.controllers.status_updater import OverAllowanceError

def validate_limit_on_save(self, method):
	"""Save of a Purchase Order: no Material Request row may be ordered beyond its qty, counting
	every Purchase Order that is not cancelled (draft or submitted) and all rows of this order
	(MAD-243, 17 Dec 2026: the message names the orders that hold it).

	ERPNext checks only submitted orders, and only on Submit. The allowance is Stock Settings >
	Over Transfer Allowance (``mr_qty_allowance``, as this check always used; 0 on live)."""
	if hasattr(self, "validate_qty"):
		self.validate_qty()

	from madhav.madhav.override.material_request import on_purchase_orders, order_names

	rows = {}
	for d in self.get("items") or []:
		if d.get("material_request_item"):
			rows.setdefault(d.material_request_item, []).append(d)
	if not rows:
		return

	mr_qty_allowance = flt(frappe.db.get_single_value("Stock Settings", "mr_qty_allowance")) or 0.0
	requested = {
		r.name: r
		for r in frappe.get_all(
			"Material Request Item",
			{"name": ["in", list(rows)]},
			["name", "parent", "item_code", "stock_qty", "stock_uom"],
		)
	}
	held = on_purchase_orders(list(rows), exclude=self.name if not self.is_new() else None)

	problems = []
	for mr_item, lines in rows.items():
		mr = requested.get(mr_item)
		if not mr or flt(mr.stock_qty) <= 0:
			continue
		precision = lines[0].precision("stock_qty") or 3
		here = flt(sum(flt(d.get("stock_qty")) for d in lines), precision)
		elsewhere = flt((held.get(mr_item) or {}).get("qty"), precision)
		allowed = flt(flt(mr.stock_qty) * (100.0 + mr_qty_allowance) / 100.0, precision)
		if flt(here + elsewhere, precision) <= allowed:
			continue
		left = max(flt(allowed - elsewhere, precision), 0)
		orders = (held.get(mr_item) or {}).get("orders") or []
		problems.append(
			_("Row {0} {1}: Material Request {2} asks for {3} {4}{5}; {6} is already on {7}, so this order can take {8} at most, not {9}.").format(
				", ".join(str(d.idx) for d in lines),
				frappe.bold(mr.item_code),
				frappe.bold(mr.parent),
				flt(mr.stock_qty),
				mr.stock_uom or "",
				_(" (with the {0}% allowance, {1})").format(mr_qty_allowance, allowed) if mr_qty_allowance else "",
				elsewhere,
				order_names(orders),
				left,
				here,
			)
			if orders
			else _("Row {0} {1}: Material Request {2} asks for {3} {4}{5}; this order has {6}.").format(
				", ".join(str(d.idx) for d in lines),
				frappe.bold(mr.item_code),
				frappe.bold(mr.parent),
				flt(mr.stock_qty),
				mr.stock_uom or "",
				_(" (with the {0}% allowance, {1})").format(mr_qty_allowance, allowed) if mr_qty_allowance else "",
				here,
			)
		)
	if problems:
		frappe.throw(
			"<br>".join(problems)
			+ "<br><br>"
			+ _("Lower the qty, or take it off the other order first."),
			OverAllowanceError,
			title=_("More than the Material Request"),
		)

def round_off_stock_qty(doc, method=None):
	"""Round stock_qty for rows where UOM is Kg and stock UOM is Nos."""

	for row in doc.items or []:
		if (row.get("uom") or "").lower() == "kg" and (row.get("stock_uom") or "").lower() == "nos":
			if row.get("stock_qty") is not None:
				row.db_set("stock_qty",round(flt(row.stock_qty)))

def on_submit(self, method):
    for row in self.items:
        if row.blanket_order:
            doc = frappe.get_doc("Blanket Order",row.blanket_order)
            if doc.docstatus != 1:
                frappe.throw(f"Blanket Order {row.blanket_order} is not submitted. Please submit the Blanket Order before submitting this Purchase Order.")
   
def validate(self,method):
    for row in self.items:
        if row.blanket_order:
            row.against_blanket_order = 1
    if self.against_blanket_order and self.blanket_order:
        doc = frappe.get_doc("Blanket Order",self.blanket_order)
        self.blanket_order_qty = doc.items[0].qty - doc.items[0].ordered_qty
        for row in self.items:
            row.against_blanket_order = self.against_blanket_order
            row.blanket_order = self.blanket_order
            row.blanket_order_item = doc.items[0].name
            row.blanket_order_rate = doc.items[0].rate
            
def update_blanket_order_reference_in_item(self):
    if self.against_blanket_order and self.blanket_order:
        doc = frappe.get_doc("Blanket Order",self.blanket_order)
        for row in self.items:
            row.against_blanket_order = self.against_blanket_order
            row.blanket_order = self.blanket_order
            row.blanket_order_item = doc.items[0].name
            
import frappe
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt

import json

@frappe.whitelist()
def make_purchase_order_from_blanket(source_name, target_doc=None, args=None):
    from madhav.madhav.utils.blanket_order import refuse_stopped_blanket_order

    if args is None:
        args = {}
    elif isinstance(args, str):
        args = json.loads(args)
    refuse_stopped_blanket_order(source_name, _("a Purchase Order"))

    def set_missing_values(source, target):
        target.supplier = source.supplier
        target.company = source.company
        target.against_blanket_order = 1

    def update_item(source, target, source_parent):
        remaining_qty = flt(source.qty) - flt(source.ordered_qty)
        if remaining_qty <= 0:
            return

        target.qty = remaining_qty
        target.rate = source.rate
        target.blanket_order_rate = source.rate
        target.blanket_order = source_parent.name
        target.blanket_order_item = source.name
        target.against_blanket_order = 1

    def select_item(item):
        filtered_items = args.get("filtered_children", [])
        child_filter = item.name in filtered_items if filtered_items else True
        return flt(item.qty) > flt(item.ordered_qty) and child_filter

    return get_mapped_doc(
        "Blanket Order",
        source_name,
        {
            "Blanket Order": {
                "doctype": "Purchase Order",
                "validation": {"docstatus": ["=", 1]},
                "field_map": {
                    "supplier": "supplier",
                    "company": "company"
                },
            },
            "Blanket Order Item": {
                "doctype": "Purchase Order Item",
                "field_map": {
                    "item_code": "item_code",
                    "item_name": "item_name",
                    "uom": "uom",
                    "rate": "rate",
                    "blanket_order_rate":"rate"
                },
                "postprocess": update_item,
                "condition": select_item,
            }
        },
        target_doc,
        set_missing_values
    )



@frappe.whitelist()
def get_blanket_order_items(doctype, txt, searchfield, start, page_len, filters):
    from madhav.madhav.utils.blanket_order import has_status_field

    filters = frappe._dict(filters or {})
    # Team item 8 (16 Dec 2026): On Hold / Closed Blanket Orders are not offered.
    open_only = (
        "AND IFNULL(bo.madhav_status, 'Open') NOT IN ('On Hold', 'Closed')" if has_status_field() else ""
    )

    return frappe.db.sql("""
        SELECT
            bo.name as name,
            bo.company as company,
            bo.supplier as supplier
        FROM `tabBlanket Order` bo
        WHERE
            bo.docstatus = 1
            AND bo.blanket_order_type = 'Purchasing'
            {open_only}
            AND (%(supplier)s IS NULL OR bo.supplier = %(supplier)s)
            AND (%(company)s IS NULL OR bo.company = %(company)s)
            AND bo.name LIKE %(txt)s
            AND EXISTS (
                SELECT 1
                FROM `tabBlanket Order Item` boi
                WHERE boi.parent = bo.name
                  AND IFNULL(boi.qty, 0) > IFNULL(boi.ordered_qty, 0)
            )
        ORDER BY bo.creation DESC
        LIMIT %(start)s, %(page_len)s
    """.format(open_only=open_only), {
        "txt": f"%{txt}%",
        "supplier": filters.get("supplier"),
        "company": filters.get("company"),
        "start": int(start),
        "page_len": int(page_len)
    }, as_dict=1)
