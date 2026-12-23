"""Close a Sales Order that still holds reserved stock (team feedback 3, 21 Nov 2026).

ERPNext (31 Oct 2026) refuses to close an order with reserved stock: the user
first unreserves it on the order and deals with partly delivered reservations
through their Delivery Notes. The team asked for one step instead:

* on Close, what is still reserved and not delivered is unreserved;
* that stock moves to the For Mill (EXTRA) warehouse;
* the order is Closed. Re-opening it works as before: nothing comes back
  reserved; the stock in For Mill (EXTRA) can be reserved again like any other.

A reservation with nothing delivered is cancelled. One that is partly
delivered is closed at what was delivered (its Delivery Notes stay as they
are). Everything moved goes in one Material Transfer, recorded on the order.

Team feedback 7 / answer Q3 (3 Dec 2026): "If a sale order is closed, its
pending Work Orders should be closed". On Close, every open Work Order of the
order (Not Started, In Process, Stopped) is closed through ERPNext's own close
(``update_status("Closed")`` + ``on_close_or_cancel``), as the Work Order's
Close button does: what was made stays made, only the unmade balance drops.
Madhav's Work Order class then recounts the order line's Work Order qty and
pieces. Re-opening the order does not re-open them.
"""
from __future__ import annotations

import time

import frappe
from frappe import _
from frappe.utils import cint, flt, nowdate, nowtime

FOR_MILL = "For Mill (EXTRA)"
QTY_EPSILON = 0.0005
OPEN_WORK_ORDER_STATUSES = ("Not Started", "In Process", "Stopped")
# Sales Order statuses with nothing left to deliver (besides Closed).
DELIVERED_ORDER_STATUSES = ("Completed", "To Bill")


def for_mill_warehouse(company):
	return frappe.db.get_value(
		"Warehouse", {"warehouse_name": FOR_MILL, "company": company, "is_group": 0, "disabled": 0}, "name"
	)


def is_for_mill(warehouse):
	"""For Mill (EXTRA) of any company ("For Mill (EXTRA) - MUPL"); no database call."""
	return bool(warehouse) and (warehouse == FOR_MILL or warehouse.startswith(FOR_MILL + " - "))


def _open_reservations(sales_order, so_details=None):
	filters = {
		"voucher_type": "Sales Order",
		"voucher_no": sales_order,
		"docstatus": 1,
		"status": ["not in", ["Delivered", "Cancelled"]],
	}
	if so_details:  # MAD-246: only these lines
		filters["voucher_detail_no"] = ["in", list(so_details)]
	return frappe.get_all(
		"Stock Reservation Entry",
		filters=filters,
		fields=["name", "item_code", "warehouse", "reserved_qty", "delivered_qty", "reservation_based_on"],
		# Item and warehouse first: every Close then writes the stock balance (Bin) rows in the
		# same order, so two people closing at once queue instead of deadlocking (8 Dec 2026).
		order_by="item_code, warehouse, creation",
	)


def _open_batches(sre_name):
	"""Undelivered part of each batch row of a reservation, with its pieces."""
	out = []
	for e in frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
		fields=["batch_no", "qty", "delivered_qty", "pieces", "length", "section_weight", "warehouse"],
	):
		open_qty = flt(e.qty) - flt(e.delivered_qty)
		if not e.batch_no or open_qty <= QTY_EPSILON:
			continue
		pieces = cint(round(flt(e.pieces) * open_qty / flt(e.qty))) if flt(e.qty) else 0
		out.append(frappe._dict(e, open_qty=flt(open_qty, 3), open_pieces=pieces))
	return out


def _live_batch_qty(item_code, warehouse, batch_no):
	from madhav.madhav.doctype.stock_transfer.stock_transfer import get_live_batch_qty

	return flt(get_live_batch_qty(item_code, warehouse, batch_no))


def plan_release(sales_order, so_details=None):
	"""What closing would unreserve and move (``so_details``: only those lines). Nothing is changed."""
	so = frappe.get_cached_doc("Sales Order", sales_order) if isinstance(sales_order, str) else sales_order
	target = for_mill_warehouse(so.company)
	reservations, moves, unreserve_only = [], {}, []
	for sre in _open_reservations(so.name, so_details):
		open_qty = flt(sre.reserved_qty) - flt(sre.delivered_qty)
		if open_qty <= QTY_EPSILON:
			continue
		reservations.append(frappe._dict(sre, open_qty=flt(open_qty, 3)))
		if sre.reservation_based_on != "Serial and Batch":
			unreserve_only.append(frappe._dict(item_code=sre.item_code, warehouse=sre.warehouse, qty=flt(open_qty, 3)))
			continue
		for e in _open_batches(sre.name):
			source = e.warehouse or sre.warehouse
			if source == target:
				continue  # already in For Mill (EXTRA): unreserving is enough
			key = (sre.item_code, source, e.batch_no)
			m = moves.setdefault(key, frappe._dict(item_code=sre.item_code, warehouse=source, batch_no=e.batch_no,
				qty=0.0, pieces=0, length=flt(e.length), section_weight=flt(e.section_weight)))
			m.qty += e.open_qty
			m.pieces += e.open_pieces
	# Never move more than the batch physically holds in that warehouse.
	for m in moves.values():
		live = _live_batch_qty(m.item_code, m.warehouse, m.batch_no)
		if m.qty > live:
			if m.qty and m.pieces:
				m.pieces = cint(round(m.pieces * live / m.qty))
			m.qty = live
		m.qty = flt(m.qty, 3)
		if not m.length or not m.section_weight:
			b = frappe.db.get_value("Batch", m.batch_no, ["average_length", "section_weight"], as_dict=True) or {}
			m.length = m.length or flt(b.get("average_length"))
			m.section_weight = m.section_weight or flt(b.get("section_weight"))
	return frappe._dict(
		target=target,
		reservations=reservations,
		moves=sorted((m for m in moves.values() if m.qty > QTY_EPSILON), key=lambda m: (m.item_code, m.warehouse, m.batch_no)),
		unreserve_only=unreserve_only,
	)


def open_work_orders(sales_order, so_details=None):
	"""Submitted Work Orders of the order (``so_details``: of those lines) that are not Completed / Closed."""
	filters = {
		"sales_order": sales_order,
		"docstatus": 1,
		"status": ["in", OPEN_WORK_ORDER_STATUSES],
	}
	if so_details:
		filters["sales_order_item"] = ["in", list(so_details)]
	rows = frappe.get_all(
		"Work Order",
		filters=filters,
		fields=["name", "status", "production_item", "qty", "produced_qty", "production_plan"],
		order_by="creation",
	)
	for r in rows:
		r.not_made_qty = flt(max(0.0, flt(r.qty) - flt(r.produced_qty)), 3)
	return rows


@frappe.whitelist()
def get_close_summary(sales_order):
	"""For the Close confirmation on the form."""
	frappe.has_permission("Sales Order", "read", sales_order, throw=True)
	plan = plan_release(sales_order)
	work_orders = open_work_orders(sales_order)
	return {
		"target": plan.target,
		"reserved_qty": flt(sum(r.open_qty for r in plan.reservations), 3),
		"reservations": len(plan.reservations),
		"move_qty": flt(sum(m.qty for m in plan.moves), 3),
		"moves": plan.moves,
		"work_orders": len(work_orders),
		"work_orders_in_process": sum(1 for w in work_orders if w.status == "In Process"),
		"work_order_not_made_qty": flt(sum(w.not_made_qty for w in work_orders), 3),
		"work_order_note": work_order_close_note(work_orders),
	}


def work_order_close_note(work_orders):
	"""One line for the Close confirmation, e.g. "3 Work Orders will be closed
	(1 in production; 2.4 t not made yet)." Empty when there are none."""
	if not work_orders:
		return ""
	in_process = sum(1 for w in work_orders if w.status == "In Process")
	not_made = flt(sum(w.not_made_qty for w in work_orders), 3)
	count = (
		_("1 Work Order will be closed")
		if len(work_orders) == 1
		else _("{0} Work Orders will be closed").format(len(work_orders))
	)
	details = []
	if in_process:
		details.append(_("{0} in production").format(in_process))
	if not_made > 0:
		details.append(_("{0} t not made yet").format(("%.3f" % not_made).rstrip("0").rstrip(".")))
	return count + (" ({0})".format("; ".join(details)) if details else "") + "."


def _close_work_order(name):
	"""ERPNext's Work Order Close (work_order.close_work_order) without the
	per-user permission check and message: closing the order is the user's
	action, and a Sales user may not have write on Work Order."""
	wo = frappe.get_doc("Work Order", name)
	if wo.get("operations") and frappe.db.exists(
		"Job Card", {"work_order": wo.name, "status": "Work In Progress", "docstatus": 1}
	):
		frappe.throw(
			_("Cannot close Work Order {0} with this order: it has Job Cards in Work In Progress.").format(
				frappe.bold(wo.name)
			)
		)
	wo.update_status("Closed")
	wo.on_close_or_cancel()
	wo.notify_update()
	return wo


def _drafts_on(work_orders):
	"""Draft Stock Entries and Finish Work Orders that still point at these
	Work Orders; ERPNext and Finish Work Order refuse to submit them now."""
	if not work_orders:
		return []
	drafts = frappe.get_all(
		"Stock Entry", filters={"work_order": ["in", work_orders], "docstatus": 0}, pluck="name"
	)
	drafts += frappe.db.sql_list(
		"""select distinct p.parent from `tabPending Work Orders` p
		join `tabFinish Work Order` f on f.name = p.parent
		where f.docstatus = 0 and p.work_order in %(wos)s""",
		{"wos": tuple(work_orders)},
	)
	return drafts


def close_work_orders_on_close(so, comment=True, message=True, heading=None):
	"""Close the order's open Work Orders (team answer Q3). Returns their names."""
	rows = open_work_orders(so.name)
	if not rows:
		return []
	for r in rows:
		_close_work_order(r.name)
	names = [r.name for r in rows]
	not_made = flt(sum(r.not_made_qty for r in rows), 3)
	if comment:
		lines = [
			_("{0} {1} ({2}): {3} t made of {4} t, {5} t not made dropped").format(
				'<a href="/app/work-order/{0}">{0}</a>'.format(r.name), r.production_item, r.status,
				flt(r.produced_qty, 3), flt(r.qty, 3), r.not_made_qty,
			)
			for r in rows
		]
		drafts = _drafts_on(names)
		if drafts:
			lines.append(_("Drafts that can no longer be submitted: {0}").format(", ".join(drafts)))
		frappe.get_doc({
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": "Sales Order",
			"reference_name": so.name,
			"content": (heading or _("Closed: {0} open Work Orders closed.")).format(len(rows)) + "<br>" + "<br>".join(lines),
		}).insert(ignore_permissions=True)
	if message:
		frappe.msgprint(
			_("{0} Work Orders of this order were closed ({1} t not made).").format(len(rows), not_made),
			indicator="green",
			alert=True,
		)
	return names


def release_and_move_on_close(so):
	"""Unreserve the order's open reservations and move their batches to For Mill (EXTRA)."""
	from madhav.doc_events.delivery_note import _release_leftover_on_sre

	plan = plan_release(so)
	if not plan.reservations:
		return None
	if plan.moves and not plan.target:
		frappe.throw(_("Warehouse {0} not found for {1}.").format(frappe.bold(FOR_MILL), so.company))

	from madhav.madhav.utils.reservation_release_log import (
		ORDER_CLOSED,
		cancelled_reservation_record,
		log_releases,
	)

	released = []
	for r in plan.reservations:
		if flt(r.delivered_qty) <= QTY_EPSILON:
			released.append(cancelled_reservation_record(r.name))
			sre = frappe.get_doc("Stock Reservation Entry", r.name)
			sre.flags.ignore_permissions = True
			sre.cancel()
		else:
			# Partly delivered: keep what was delivered (its Delivery Notes link to it, so it
			# cannot be cancelled) and the bars that went with it; the rest is released.
			released.append(_release_leftover_on_sre(r.name, keep=_delivered_part(r.name)))
	log_releases(released, "Sales Order", so.name, ORDER_CLOSED)

	se_name = _move_to_for_mill(so, plan) if plan.moves else None

	lines = [
		_("{0}: {1} t unreserved").format(r.name, r.open_qty) for r in plan.reservations
	]
	if se_name:
		lines.append(
			_("Moved {0} t to {1} by {2}").format(
				flt(sum(m.qty for m in plan.moves), 3), plan.target, frappe.get_desk_link("Stock Entry", se_name)
			)
		)
	frappe.get_doc({
		"doctype": "Comment",
		"comment_type": "Info",
		"reference_doctype": "Sales Order",
		"reference_name": so.name,
		"content": _("Closed: reserved stock released.") + "<br>" + "<br>".join(lines),
	}).insert(ignore_permissions=True)
	frappe.msgprint(
		_("{0} t reserved stock was unreserved{1}.").format(
			flt(sum(r.open_qty for r in plan.reservations), 3),
			_(" and moved to {0} ({1})").format(plan.target, se_name) if se_name else "",
		),
		indicator="green",
		alert=True,
	)
	return se_name


def _delivered_part(sre_name):
	"""{batch entry: (delivered qty, bars delivered)} of a partly delivered reservation. The bars
	left are those that move to For Mill (EXTRA), so if the note is cancelled after the order is
	re-opened, the reservation holds the returned bars with their own count (9 Dec 2026)."""
	keep = {}
	for e in frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
		fields=["name", "qty", "delivered_qty", "pieces"],
	):
		open_qty = flt(e.qty) - flt(e.delivered_qty)
		if open_qty <= QTY_EPSILON or not flt(e.qty):
			continue
		open_pieces = cint(round(flt(e.pieces) * open_qty / flt(e.qty)))
		keep[e.name] = (flt(e.delivered_qty), max(0, cint(flt(e.pieces)) - open_pieces))
	return keep


def _move_to_for_mill(so, plan, remarks=None):
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = "Material Transfer"
	se.purpose = "Material Transfer"
	se.company = so.company
	se.set_posting_time = 1
	se.posting_date = nowdate()
	se.posting_time = nowtime()
	se.to_warehouse = plan.target
	if se.meta.has_field("sales_order_no"):
		se.sales_order_no = so.name
	se.remarks = remarks or _("Reserved stock of Sales Order {0}, released when the order was closed.").format(so.name)
	branch = so.get("branch")
	cost_center = so.get("cost_center") or next(
		(i.get("cost_center") for i in (so.get("items") or []) if i.get("cost_center")), None
	)
	if not cost_center or not branch:
		# MU-SO26-00459 (9 Dec 2026) has no cost center, and ERPNext refuses a move without one.
		# Use those of the entry that made the batch, as a move to QC does.
		from madhav.madhav.utils.qc_line import move_dimensions

		batch_cost_center, batch_branch = move_dimensions(so.company, plan.moves[0].batch_no)
		cost_center = cost_center or batch_cost_center
		branch = branch or batch_branch
	for m in plan.moves:
		row = {
			"item_code": m.item_code,
			"qty": m.qty,
			"s_warehouse": m.warehouse,
			"t_warehouse": plan.target,
			"batch_no": m.batch_no,
			"use_serial_batch_fields": 1,
			"pieces": cint(m.pieces),
			"average_length": flt(m.length),
			"section_weight": flt(m.section_weight),
		}
		if cost_center:
			row["cost_center"] = cost_center
		if branch:
			row["branch"] = branch
		se.append("items", row)
	if branch and se.meta.has_field("branch"):
		se.branch = branch
	se.flags.ignore_permissions = True
	se.insert(ignore_permissions=True)
	se.submit()
	return se.name


def validate_no_reserved_stock(self):
	"""Replaces ERPNext's "Unreserve it before closing" check on Sales Order.

	ERPNext calls this only when the order is being Closed.
	"""
	release_and_move_on_close(self)
	close_work_orders_on_close(self)


def close_work_orders_of_closed_orders(dry_run=True):
	"""One-time (team answer Q3): close the open Work Orders of orders that
	were Closed before closing did it. Returns a summary; ``dry_run`` changes nothing."""
	return _close_open_work_orders_of(
		("Closed",),
		_("Order already Closed: {0} open Work Orders closed at go-live (team answer Q3)."),
		dry_run,
	)


def close_work_orders_of_delivered_orders(dry_run=True):
	"""One-time (team feedback 7, decision of 3 Dec 2026): close the open Work
	Orders of orders that are Completed or To Bill. Nothing is left to deliver
	on them, so nothing is left to make. Returns a summary; ``dry_run`` changes nothing."""
	return _close_open_work_orders_of(
		DELIVERED_ORDER_STATUSES,
		_("Order fully delivered: {0} open Work Orders closed at go-live (nothing left to deliver)."),
		dry_run,
	)


def _close_open_work_orders_of(order_statuses, heading, dry_run=True):
	orders = frappe.db.sql_list(
		"""select distinct wo.sales_order from `tabWork Order` wo
		join `tabSales Order` so on so.name = wo.sales_order
		where so.status in %(order_statuses)s and so.docstatus = 1 and wo.docstatus = 1
			and wo.status in %(open)s
		order by wo.sales_order""",
		{"order_statuses": tuple(order_statuses), "open": OPEN_WORK_ORDER_STATUSES},
	)
	out = frappe._dict(orders=len(orders), work_orders=0, not_made_qty=0.0, by_status={})
	for name in orders:
		rows = open_work_orders(name)
		out.work_orders += len(rows)
		out.not_made_qty += sum(r.not_made_qty for r in rows)
		for r in rows:
			out.by_status[r.status] = out.by_status.get(r.status, 0) + 1
		if not dry_run:
			close_work_orders_on_close(frappe._dict(name=name), message=False, heading=heading)
	out.not_made_qty = flt(out.not_made_qty, 3)
	return out


def skip_reservation_for_closed_order(sales_order, item_code=None):
	"""True (with a note to the user) when the order is Closed.

	Finish Work Order and Stock Transfer reserved new stock for orders that
	were already Closed (28 of the reservations on Closed orders, Nov 2026),
	stock nobody could deliver. A re-opened order is reserved for as usual.
	"""
	if not sales_order or frappe.db.get_value("Sales Order", sales_order, "status") != "Closed":
		return False
	frappe.msgprint(
		_("Stock not reserved for {0}: Sales Order {1} is Closed.").format(
			frappe.bold(item_code or _("this item")), frappe.bold(sales_order)
		),
		title=_("Reservation Skipped"),
		indicator="orange",
		alert=True,
	)
	return True


# --- Close tried again after a deadlock (8 Dec 2026) -------------------------------------
# 8 Dec, 11:00 on live: two users closing orders at the same moment wrote the same Bin rows
# and MariaDB stopped one Close with "Deadlock found" (Error Log 2mm3cproe7). A deadlock undoes
# that whole Close, so running it again is what the user would do by clicking Close again.
DEADLOCK_TRIES = 3


def _retry_on_deadlock(fn, *args, **kwargs):
	for attempt in range(DEADLOCK_TRIES):
		try:
			return fn(*args, **kwargs)
		except frappe.QueryDeadlockError:
			if attempt == DEADLOCK_TRIES - 1:
				raise
			frappe.db.rollback()
			frappe.local.message_log = []  # the next try shows its own messages
			time.sleep(1 + attempt)


@frappe.whitelist()
def update_status(status, name):
	"""Sales Order form: Close / Hold / Re-open (ERPNext's), with Close tried again after a deadlock."""
	from erpnext.selling.doctype.sales_order.sales_order import update_status as erpnext_update_status

	if status != "Closed":
		return erpnext_update_status(status, name)
	apply_close_patch()
	return _retry_on_deadlock(erpnext_update_status, status, name)


@frappe.whitelist()
def close_or_unclose_sales_orders(names, status):
	"""Sales Order list: Close / Re-open selected (ERPNext's), with Close tried again after a deadlock."""
	from erpnext.selling.doctype.sales_order.sales_order import (
		close_or_unclose_sales_orders as erpnext_close_or_unclose,
	)

	if status != "Closed":
		return erpnext_close_or_unclose(names, status)
	apply_close_patch()
	return _retry_on_deadlock(erpnext_close_or_unclose, names, status)


# --- Close always goes through Madhav's release (9 Dec 2026) ----------------------------
# MU-SO26-00459 on live got ERPNext's "has reserved stock. Unreserve it before closing." The
# patch in hooks.py is applied only when a process imports hooks.py, and a web worker does that
# only when the hooks cache is empty; a worker started later reads the hooks from the cache and
# runs ERPNext's own check. Close and the list's Close come here first, so set it here too.
def apply_close_patch():
	from erpnext.selling.doctype.sales_order.sales_order import SalesOrder

	if SalesOrder.validate_no_reserved_stock is not validate_no_reserved_stock:
		SalesOrder.validate_no_reserved_stock = validate_no_reserved_stock
