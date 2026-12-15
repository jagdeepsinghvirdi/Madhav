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

Each Work Order changed gets a Version, so its activity shows the old and new value "via
Sales Order ..." (team feedback 12, 10 Dec 2026, MAD-175: "when we changed the Customer PO
number although it was properly updated in work order but such change not marked in the work
order activity details"). The rows are updated in SQL, which writes no Version by itself.

The PO number is also copied onto the rows of Finish Work Orders (Pending Work Orders, po_no)
and Stock Transfers (Stock Transfer Item, customer_po_no). Those kept the old number after a
change (team feedback 13, 14 Dec 2026, MAD-175), so they are updated too, drafts and submitted,
with a Version on each document changed. A Stock Transfer row belongs to the order it was
filled from: its reservation's order, the hold's order, its Work Order's order, its Purchase
Receipt line's order, or else the transfer's own Sales Order.
"""

import frappe

DONE_STATUSES = ("Completed", "Closed", "Stopped", "Cancelled")


def sync_order_references(sales_order):
	"""Copy the order's PO number and line delivery dates down. Returns counts of rows changed."""
	po_no = frappe.db.get_value("Sales Order", sales_order, "po_no")
	changed = {"work_orders_po": 0, "plan_rows_po": 0, "plan_orders_po": 0, "work_orders_date": 0}
	history = _work_order_changes(sales_order, po_no)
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
	_add_versions(sales_order, history)
	if po_no:
		changed["finish_work_order_rows_po"] = _sync_finish_work_orders(sales_order, po_no)
		changed["stock_transfer_rows_po"] = _sync_stock_transfers(sales_order, po_no)
	return changed


def _sync_finish_work_orders(sales_order, po_no):
	"""Pending Work Orders rows of the order (by Sales Order or by its Work Orders)."""
	rows = frappe.db.sql(
		"""select pwo.name, pwo.parent, pwo.idx, pwo.po_no
		from `tabPending Work Orders` pwo join `tabFinish Work Order` fwo on fwo.name = pwo.parent
		where pwo.parenttype = 'Finish Work Order' and fwo.docstatus < 2
		and ifnull(pwo.po_no, '') != %(po)s
		and (pwo.sales_order = %(so)s or pwo.work_order in (
			select name from `tabWork Order` where sales_order = %(so)s))""",
		{"so": sales_order, "po": po_no},
		as_dict=True,
	)
	return _update_rows("Finish Work Order", "Pending Work Orders", "pending_work_orders", "po_no",
		rows, po_no, sales_order)


def _sync_stock_transfers(sales_order, po_no):
	"""Stock Transfer Item rows that belong to the order (see the module note)."""
	customer = frappe.db.get_value("Sales Order", sales_order, "customer")
	candidates = frappe.db.sql(
		"""select sti.name, sti.parent, sti.idx, sti.customer_po_no as po_no, sti.batch,
			sti.source_document_type, sti.source_document_name, st.sales_order as parent_order
		from `tabStock Transfer Item` sti join `tabStock Transfer` st on st.name = sti.parent
		where sti.parenttype = 'Stock Transfer' and st.docstatus < 2
		and ifnull(sti.customer_po_no, '') != %(po)s
		and (st.sales_order = %(so)s or sti.customer = %(customer)s)""",
		{"so": sales_order, "po": po_no, "customer": customer},
		as_dict=True,
	)
	rows = [r for r in candidates if _transfer_row_order(r) == sales_order]
	return _update_rows("Stock Transfer", "Stock Transfer Item", "transfer_item", "customer_po_no",
		rows, po_no, sales_order)


def _transfer_row_order(row):
	"""The Sales Order a Stock Transfer row took its customer and PO number from."""
	source_type, source = row.source_document_type, row.source_document_name
	order = None
	if source_type == "Stock Reservation Entry" and source:
		order = frappe.db.get_value("Stock Reservation Entry", source, "voucher_no")
	elif source_type == "Stock Entry" and source:
		from madhav.madhav.utils.qc_line import get_pending_hold

		hold = get_pending_hold(source, row.batch)
		if hold:
			order = hold.get("sales_order")
		else:
			work_order = frappe.db.get_value("Stock Entry", source, "work_order")
			if work_order:
				order = frappe.db.get_value("Work Order", work_order, "sales_order")
	elif source_type == "Purchase Receipt" and source:
		order = frappe.db.get_value(
			"Purchase Receipt Item", {"parent": source, "batch_no": row.batch}, "sales_order")
	return order or row.parent_order


def _update_rows(doctype, child_doctype, table_field, field, rows, po_no, sales_order):
	"""Set the PO number on the rows and leave one Version per document."""
	by_parent = {}
	for r in rows:
		frappe.db.set_value(child_doctype, r.name, field, po_no, update_modified=False)
		by_parent.setdefault(r.parent, []).append([table_field, r.idx, r.name, [[field, r.po_no, po_no]]])
	for parent, row_changes in by_parent.items():
		version = frappe.new_doc("Version")
		version.ref_doctype = doctype
		version.docname = parent
		version.data = frappe.as_json(
			{
				"added": [],
				"changed": [],
				"removed": [],
				"row_changed": row_changes,
				"data_import": None,
				"updater_reference": {"doctype": "Sales Order", "docname": sales_order,
					"label": frappe._("via Sales Order {0}").format(sales_order)},
			},
			indent=None,
		)
		version.insert(ignore_permissions=True)
	return len(rows)


def _work_order_changes(sales_order, po_no):
	"""{work order: [[field, old, new]]} that sync_order_references is about to make."""
	out = {}
	if po_no:
		for name, old in frappe.db.sql(
			"""select name, po_no from `tabWork Order`
			where sales_order = %(so)s and docstatus < 2 and ifnull(po_no, '') != %(po)s""",
			{"po": po_no, "so": sales_order},
		):
			out.setdefault(name, []).append(["po_no", old, po_no])
	for name, old, new in frappe.db.sql(
		"""select wo.name, wo.expected_delivery_date, soi.delivery_date
		from `tabWork Order` wo join `tabSales Order Item` soi on soi.name = wo.sales_order_item
		where wo.sales_order = %(so)s and wo.docstatus < 2 and wo.status not in %(done)s
		and soi.delivery_date is not null
		and (wo.expected_delivery_date is null or wo.expected_delivery_date != soi.delivery_date)""",
		{"so": sales_order, "done": DONE_STATUSES},
	):
		out.setdefault(name, []).append(
			["expected_delivery_date", str(old) if old else None, str(new)])
	return out


def _add_versions(sales_order, history):
	"""One Version per Work Order changed, as a save from the form would leave."""
	for name, changes in history.items():
		version = frappe.new_doc("Version")
		version.ref_doctype = "Work Order"
		version.docname = name
		version.data = frappe.as_json(
			{
				"added": [],
				"changed": changes,
				"removed": [],
				"row_changed": [],
				"data_import": None,
				"updater_reference": {"doctype": "Sales Order", "docname": sales_order,
					"label": frappe._("via Sales Order {0}").format(sales_order)},
			},
			indent=None,
		)
		version.insert(ignore_permissions=True)


def _run(sql, values):
	frappe.db.sql(sql, values)
	return frappe.db._cursor.rowcount if frappe.db._cursor else 0


def on_update_after_submit(doc, method=None):
	"""Sales Order changed after submit (PO number, or delivery dates through Update Items)."""
	sync_order_references(doc.name)
