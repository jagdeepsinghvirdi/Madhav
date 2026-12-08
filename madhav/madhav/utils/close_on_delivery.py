# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Close an order's open Work Orders once a delivery leaves nothing to deliver (MAD-143, 8 Dec 2026).

The team decided on 3 Dec that an order which is To Bill or Completed has nothing left to make,
and the go-live patch closed the open Work Orders of such orders once. Orders delivered since
kept theirs open, so FG Pending To Roll and the PO Sheet still counted them.

- After a Delivery Note is submitted (in the background, once it is saved, so the delivery is
  never slowed or stopped by this), each of its orders that is now To Bill or Completed has its
  open Work Orders closed with ERPNext's own close: what was made stays, the unmade balance is
  released. A Work Order that can't be closed (Job Card in progress) is left and named in the
  order's comment.
- Cancelling that Delivery Note does not re-open them (ERPNext has no re-open for a Closed Work
  Order). The released qty can be planned again from Get Sales Orders; the order gets a comment
  saying so.
- Returns change nothing here.
"""

import time

import frappe
from frappe import _
from frappe.utils import flt

from madhav.madhav.utils.close_sales_order import (
	DELIVERED_ORDER_STATUSES,
	_close_work_order,
	open_work_orders,
)

MARK = "Order fully delivered by Delivery Note"


def _orders_of(doc):
	return sorted({d.against_sales_order for d in doc.get("items") or [] if d.get("against_sales_order")})


def on_delivery_note_submit(doc, method=None):
	if doc.get("is_return"):
		return
	orders = _orders_of(doc)
	if orders:
		frappe.enqueue(
			"madhav.madhav.utils.close_on_delivery.close_after_delivery",
			queue="short",
			enqueue_after_commit=True,
			# In tests there is no commit and no worker: run it in the note's own transaction.
			now=bool(frappe.flags.in_test),
			sales_orders=orders,
			delivery_note=doc.name,
		)


def close_after_delivery(sales_orders, delivery_note):
	"""Close the open Work Orders of each order that this note left fully delivered.

	Closing a Work Order updates Bin rows that other notes may be writing at the same
	moment (the 8 Dec bulk closes hit a deadlock there): try again up to twice."""
	for attempt in range(3):
		try:
			return _close_after_delivery(sales_orders, delivery_note)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			if attempt == 2:
				raise
			time.sleep(2 * (attempt + 1))


def _close_after_delivery(sales_orders, delivery_note):
	closed_all = {}
	for so in sales_orders:
		if frappe.db.get_value("Sales Order", so, "status") not in DELIVERED_ORDER_STATUSES:
			continue
		if frappe.db.get_value("Delivery Note", delivery_note, "docstatus") != 1:
			continue
		rows = open_work_orders(so)
		if not rows:
			continue
		closed, left = [], []
		for r in rows:
			try:
				frappe.db.savepoint("madhav_close_wo")
				_close_work_order(r.name)
				closed.append(r)
			except frappe.QueryDeadlockError:
				raise
			except Exception as e:
				frappe.db.rollback(save_point="madhav_close_wo")
				left.append((r, frappe.utils.strip_html(str(e))[:200]))
		lines = [
			_("{0} {1} ({2}): {3} t made of {4} t, {5} t not made released").format(
				'<a href="/app/work-order/{0}">{0}</a>'.format(r.name), r.production_item, r.status,
				flt(r.produced_qty, 3), flt(r.qty, 3), r.not_made_qty,
			)
			for r in closed
		]
		lines += [_("{0} left open: {1}").format(r.name, why) for r, why in left]
		frappe.get_doc({
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": "Sales Order",
			"reference_name": so,
			"content": _("{0} {1}: {2} open Work Orders closed (nothing left to deliver).").format(
				MARK, delivery_note, len(closed)
			) + "<br>" + "<br>".join(lines),
		}).insert(ignore_permissions=True)
		closed_all[so] = [r.name for r in closed]
	return closed_all


def on_delivery_note_cancel(doc, method=None):
	"""Say on the order that its Work Orders closed by this note stay closed."""
	if doc.get("is_return"):
		return
	for so in _orders_of(doc):
		if not frappe.db.exists(
			"Comment",
			{"reference_doctype": "Sales Order", "reference_name": so, "content": ["like", f"{MARK} {doc.name}:%"]},
		):
			continue
		if frappe.db.get_value("Sales Order", so, "status") in DELIVERED_ORDER_STATUSES:
			continue
		msg = _(
			"Delivery Note {0} was cancelled. The Work Orders it closed stay closed; "
			"the qty still to deliver can be planned again from Get Sales Orders."
		).format(doc.name)
		frappe.get_doc({
			"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Sales Order",
			"reference_name": so, "content": msg,
		}).insert(ignore_permissions=True)
		frappe.msgprint(_("{0}: {1}").format(so, msg), indicator="orange", alert=True)
