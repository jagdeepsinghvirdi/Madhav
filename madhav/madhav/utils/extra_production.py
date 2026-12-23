# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Extra production through one customer's orders (MAD-254, team, 21 Dec 2026).

"Sometimes, extra material is produced through a Production Plan using the
customer Advance Madhav Stelco. Whenever a Production Plan is raised for
Advance Madhav Stelco: the material should not be reserved against the party;
Quality Control (QC) should not be required/triggered; the produced stock
should automatically route to the For Mill (EXTRA) - MUPL warehouse as free,
unallocated inventory."

The customer is set in Manufacturing Settings > "Extra Production Customer"
(patch ``mad254_extra_production_customer`` sets it to Advance Madhav Stelco,
STP00617). Empty: off, every order works as before.

For a Finish Work Order row whose Sales Order is of that customer (and not
"Make it unplanned", which is already off the order):

* Fetch shows For Mill (EXTRA) as the row's Target Warehouse and QC off;
* Save / Submit put For Mill (EXTRA) on the row while it is still on the
  warehouse the system chose (blank, the Work Order's Finished Goods warehouse
  or the Quality Inspection warehouse). A warehouse the user picked stays;
* the row's Quality Required is off, so nothing goes to Quality Inspection;
* no Stock Reservation Entry is made for the order: the batch is free stock.

The Production Plan and Work Order are unchanged; the decision is taken on the
Finish Work Order (``FinishWorkOrder.apply_quality_inspection_warehouses`` and
``create_fg_stock_reservation``) and on its Fetch (``populate_pending_work_orders``).
"""

import frappe
from frappe import _

SETTINGS = "Manufacturing Settings"
CUSTOMER_FIELD = "madhav_extra_production_customer"
SECTION_FIELD = "madhav_extra_production_section"
# Advance Madhav Stelco on live; only the patch uses it.
DEFAULT_CUSTOMER = "STP00617"
DEFAULT_CUSTOMER_NAME = "Advance Madhav Stelco"


def extra_production_customer():
	"""The customer whose orders are extra production, or None.

	Read from the Singles table, so it is simply None on a site where the
	field has not been made yet (before migrate)."""
	row = frappe.db.sql(
		"select `value` from `tabSingles` where `doctype` = %s and `field` = %s",
		(SETTINGS, CUSTOMER_FIELD),
	)
	return (row[0][0] or None) if row else None


def is_extra_production_order(sales_order, customer=None):
	"""Is this Sales Order one of the extra-production customer's?"""
	if not sales_order:
		return False
	customer = customer if customer is not None else extra_production_customer()
	if not customer:
		return False
	return frappe.db.get_value("Sales Order", sales_order, "customer") == customer


def extra_production_warehouse(company):
	"""For Mill (EXTRA) of the company, or None."""
	from madhav.madhav.utils.close_sales_order import for_mill_warehouse

	return for_mill_warehouse(company) if company else None


def missing_warehouse_message(company):
	return _(
		"There is no For Mill (EXTRA) warehouse for {0}. Production for {1}'s orders goes there "
		"(Manufacturing Settings > Extra Production Customer)."
	).format(frappe.bold(company), frappe.bold(extra_production_customer() or ""))


def mark_fetched_rows(rows, company):
	"""Finish Work Order Fetch: rows of an extra-production order show For Mill
	(EXTRA) and no QC. ``rows`` are the Work Order rows ``populate_pending_work_orders``
	returns (``fg_warehouse`` is what Fetch puts in Target Warehouse)."""
	if not rows:
		return rows
	customer = extra_production_customer()
	if not customer:
		return rows
	warehouses = {}
	for row in rows:
		if not is_extra_production_order(row.get("sales_order"), customer):
			continue
		row_company = row.get("company") or company
		if row_company not in warehouses:
			warehouses[row_company] = extra_production_warehouse(row_company)
		row["quality_required"] = 0
		if warehouses[row_company]:
			row["fg_warehouse"] = warehouses[row_company]
	return rows


# ----------------------------------------------------------------------
# No reservation by hand (team feedback 22, 22 Dec 2026)
# ----------------------------------------------------------------------

# "Reserve button and Batch-Wise Reservation Tool should not allow reservation for
# Advance Madhav Stelco": the entries these two make. Stock Upload, Purchase Receipt and
# Party Transfer name themselves on the entry and are not touched.
RESERVED_BY_HAND = ("", "Batch Wise Reservation Tool")


def refuse_reservation(sales_order):
	"""Stop when the order is the extra-production customer's."""
	customer = extra_production_customer()
	if not customer or not is_extra_production_order(sales_order, customer):
		return
	frappe.throw(
		_("Stock is not reserved for {0} (Sales Order {1}): its production is extra stock and stays free in "
			"For Mill (EXTRA).").format(
			frappe.bold(frappe.db.get_value("Customer", customer, "customer_name") or customer), sales_order),
		title=_("No reservation for this customer"),
	)


def refuse_reservation_in_tool(doc):
	"""Batch-Wise Reservation Tool, on Save and Submit."""
	for sales_order in dict.fromkeys(r.sales_order for r in doc.get("reservation_batches") or [] if r.sales_order):
		refuse_reservation(sales_order)


def refuse_reservation_entry(doc, method=None):
	"""Stock Reservation Entry validate: an entry made by the Reserve button or the tool."""
	if doc.get("voucher_type") != "Sales Order" or doc.docstatus != 0:
		return
	if (doc.get("from_voucher_type") or "") in RESERVED_BY_HAND:
		refuse_reservation(doc.voucher_no)
