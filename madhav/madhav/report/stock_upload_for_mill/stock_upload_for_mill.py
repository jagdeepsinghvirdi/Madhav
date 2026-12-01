# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Stock Upload For Mill: every uploaded row, or part of a row, that came in to
For Mill instead of being reserved on its order (team answer 4.1, 1 Dec 2026:
"It should also provide the report of entries transferred to FOR Mill").

Read from submitted Stock Uploads: the qty, pieces and batch each row sent to
For Mill, and the reason the upload gave at the time.
"""

import frappe
from frappe import _
from frappe.utils import flt

EPS = 0.0005


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns():
	return [
		{"label": _("Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 95},
		{"label": _("Stock Upload"), "fieldname": "stock_upload", "fieldtype": "Link", "options": "Stock Upload", "width": 130},
		{"label": _("Row"), "fieldname": "row", "fieldtype": "Int", "width": 55},
		{"label": _("Material Receipt"), "fieldname": "stock_entry", "fieldtype": "Link", "options": "Stock Entry", "width": 140},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 110},
		{"label": _("Customer Name"), "fieldname": "customer_name", "fieldtype": "Data", "width": 160},
		{"label": _("PO No"), "fieldname": "po_no", "fieldtype": "Data", "width": 110},
		{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 130},
		{"label": _("Item"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 100},
		{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 180},
		{"label": _("Length"), "fieldname": "length", "fieldtype": "Float", "precision": 2, "width": 75},
		{"label": _("Assorted Length"), "fieldname": "assorted_length", "fieldtype": "Data", "width": 90},
		{"label": _("Pcs in File"), "fieldname": "pieces", "fieldtype": "Int", "width": 85},
		{"label": _("Qty in File"), "fieldname": "qty", "fieldtype": "Float", "precision": 3, "width": 95},
		{"label": _("Reserved Qty"), "fieldname": "reserve_qty", "fieldtype": "Float", "precision": 3, "width": 100},
		{"label": _("Pcs to For Mill"), "fieldname": "for_mill_pieces", "fieldtype": "Int", "width": 100},
		{"label": _("Qty to For Mill"), "fieldname": "for_mill_qty", "fieldtype": "Float", "precision": 3, "width": 105},
		{"label": _("For Mill Warehouse"), "fieldname": "for_mill_warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 150},
		{"label": _("Batch"), "fieldname": "for_mill_batch_no", "fieldtype": "Link", "options": "Batch", "width": 120},
		{"label": _("Reason"), "fieldname": "reason", "fieldtype": "Data", "width": 320},
	]


def get_conditions(filters):
	conditions = ["su.docstatus = 1", "sui.for_mill_qty > %(eps)s"]
	values = {"eps": EPS}
	for field, column, operator in (
		("from_date", "su.posting_date", ">="),
		("to_date", "su.posting_date", "<="),
		("stock_upload", "su.name", "="),
		("customer", "sui.customer", "="),
		("sales_order", "sui.sales_order", "="),
		("item_code", "sui.item_code", "="),
	):
		if filters.get(field):
			conditions.append(f"{column} {operator} %({field})s")
			values[field] = filters.get(field)
	return " and ".join(conditions), values


def get_data(filters):
	conditions, values = get_conditions(filters)
	rows = frappe.db.sql(
		f"""
		select su.posting_date, su.name as stock_upload, sui.idx as `row`, su.stock_entry,
			sui.customer, sui.customer_name, sui.po_no, sui.sales_order, sui.item_code, sui.item_name,
			sui.length, sui.assorted_length, sui.pieces, sui.qty, sui.reserve_qty,
			sui.for_mill_pieces, sui.for_mill_qty, su.for_mill_warehouse, sui.for_mill_batch_no,
			sui.result
		from `tabStock Upload Item` sui
		inner join `tabStock Upload` su on su.name = sui.parent and sui.parenttype = 'Stock Upload'
		where {conditions}
		order by su.posting_date desc, su.name desc, sui.idx asc
		""",
		values,
		as_dict=True,
	)
	for row in rows:
		row.reason = _reason(row.result)
		row.for_mill_qty = flt(row.for_mill_qty, 3)
	return rows


def _reason(result):
	"""The upload's own text, without its 'To For Mill:' prefix."""
	text = (result or "").strip()
	prefix = _("To For Mill:")
	if text.startswith(prefix):
		text = text[len(prefix):].strip()
	return text
