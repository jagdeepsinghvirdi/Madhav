# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Keep the order's PO number and delivery dates on its plans and Work Orders (audit 8 Dec 2026,
MAD-172, finding 5).

The customer's PO number is copied from the Sales Order to the plan rows and Work Orders when
they are made, and the line's delivery date to the Work Order. Both were never updated: the PO
number was changed after submit on 42 orders, so 594 Work Orders and 637 plan rows showed an
old number (the Rolling Schedule print, the Production Plan report and the Finish Work Order
read them), and 76 open Work Orders had another delivery date than their line.

- PO number: every Work Order and plan row of the order that is not cancelled. A blank order
  PO number is not copied over a filled one.
- Delivery date: Work Orders still open (not Completed, Closed or Stopped) take the date of
  their order line.
"""

import frappe

DONE_STATUSES = ("Completed", "Closed", "Stopped", "Cancelled")


def sync_order_references(sales_order):
	"""Copy the order's PO number and line delivery dates down. Returns counts of rows changed."""
	po_no = frappe.db.get_value("Sales Order", sales_order, "po_no")
	changed = {"work_orders_po": 0, "plan_rows_po": 0, "plan_orders_po": 0, "work_orders_date": 0}
	if po_no:
		changed["work_orders_po"] = _run(
			"""update `tabWork Order` set po_no = %(po)s
			where sales_order = %(so)s and docstatus < 2 and ifnull(po_no, '') != %(po)s""",
			{"po": po_no, "so": sales_order},
		)
		changed["plan_rows_po"] = _run(
			"""update `tabProduction Plan Item` ppi join `tabProduction Plan` pp on pp.name = ppi.parent
			set ppi.po_no = %(po)s, ppi.customers_purchase_order = %(po)s
			where ppi.sales_order = %(so)s and pp.docstatus < 2
			and (ifnull(ppi.po_no, '') != %(po)s or ifnull(ppi.customers_purchase_order, '') != %(po)s)""",
			{"po": po_no, "so": sales_order},
		)
		if frappe.db.has_column("Production Plan Sales Order", "po_no"):
			changed["plan_orders_po"] = _run(
				"""update `tabProduction Plan Sales Order` pso join `tabProduction Plan` pp on pp.name = pso.parent
				set pso.po_no = %(po)s
				where pso.sales_order = %(so)s and pp.docstatus < 2 and ifnull(pso.po_no, '') != %(po)s""",
				{"po": po_no, "so": sales_order},
			)
	changed["work_orders_date"] = _run(
		"""update `tabWork Order` wo join `tabSales Order Item` soi on soi.name = wo.sales_order_item
		set wo.expected_delivery_date = soi.delivery_date
		where wo.sales_order = %(so)s and wo.docstatus < 2 and wo.status not in %(done)s
		and soi.delivery_date is not null
		and (wo.expected_delivery_date is null or wo.expected_delivery_date != soi.delivery_date)""",
		{"so": sales_order, "done": DONE_STATUSES},
	)
	return changed


def _run(sql, values):
	frappe.db.sql(sql, values)
	return frappe.db._cursor.rowcount if frappe.db._cursor else 0


def on_update_after_submit(doc, method=None):
	"""Sales Order changed after submit (PO number, or delivery dates through Update Items)."""
	sync_order_references(doc.name)
