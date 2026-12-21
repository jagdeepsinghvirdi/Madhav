"""Close one or more lines of a Sales Order (MAD-246, team feedback 18).

Team, 18 Dec 2026 (ERP observations, item 6): "Currently, the system only allows closing the entire Sales
Order at once, which automatically closes all linked Work Orders and transfers the produced quantity to
FORMILL. We need to evaluate whether this same closure workflow (closing only the specific item's linked
Work Orders and transferring its produced stock to FORMILL)." Harsh, 19 Dec: "go with the line closed tick".

**Close Lines** (button on a submitted, open Sales Order) lists the lines with something left to deliver.
For each ticked line, exactly what the order Close does, limited to that line:

- its open Work Orders are closed (what was made stays made; the unmade balance drops);
- its reserved stock that is not delivered is unreserved and its batches move to For Mill (EXTRA), in one
  Material Transfer for all the lines (a partly delivered reservation keeps what was delivered);
- the line gets **Line Closed** (with who and when). Nothing about its qty, rate or billing changes.

A closed line is left out where an order line waits for something: the PO Sheet and the reports built on
it (SO Consolidated Status, Pending Sales Order Sheet, FG Pending To Roll) count it as complete, Production
Plan › Get Items does not offer it, a Production Plan counts its row as done for the plan's status (fb20),
and a Delivery Note or a new reservation for it is refused. When every
line of the order is delivered or closed, the order itself is closed.

**Re-open Lines** takes the tick off (on an order that is not Closed), as Re-open does for an order:
nothing comes back reserved, closed Work Orders stay closed, the bars in For Mill (EXTRA) can be reserved
again like any other.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

FIELD = "madhav_line_closed"
BY = "madhav_line_closed_by"
ON = "madhav_line_closed_on"
QTY_EPSILON = 0.0005


def has_field():
	return frappe.db.has_column("Sales Order Item", FIELD)


def is_line_closed(so_detail):
	return bool(so_detail) and has_field() and cint(frappe.db.get_value("Sales Order Item", so_detail, FIELD))


def closed_lines(so_details):
	"""The closed ones among ``so_details``."""
	so_details = [d for d in set(so_details or []) if d]
	if not so_details or not has_field():
		return set()
	return set(frappe.get_all("Sales Order Item", filters={"name": ["in", so_details], FIELD: 1}, pluck="name"))


# ----------------------------------------------------------------------
# Production Plan status (team feedback 20 Dec: "Production plan status still shows In Process")
# ----------------------------------------------------------------------
#
# ERPNext calls a plan Completed only when every row's produced qty reaches its planned qty (and only once
# something was produced). Closing a line closes its Work Order with the balance unmade, so its row never
# gets there and the plan stays In Process for ever. A row whose Sales Order line is closed needs nothing
# more, so it counts as done.

WORK_ORDER_DONE_STATUSES = ("Closed", "Stopped", "Completed")


def plan_done_by_closed_lines(plan):
	"""True when ``plan`` has a row whose Sales Order line is closed and every other row is produced, with
	no Work Order still open except on the closed lines (ERPNext's ``all_items_completed`` otherwise)."""
	rows = plan.get("po_items") or []
	closed = closed_lines(r.get("sales_order_item") for r in rows)
	if not closed:
		return False
	closed_rows = {r.name for r in rows if r.get("sales_order_item") in closed}
	if any(r.name not in closed_rows and flt(r.planned_qty) - flt(r.produced_qty) >= 0.000001 for r in rows):
		return False
	open_wos = frappe.get_all(
		"Work Order",
		filters={"production_plan": plan.name, "docstatus": ["<", 2], "status": ["not in", WORK_ORDER_DONE_STATUSES]},
		fields=["production_plan_item", "sales_order_item"],
	)
	return not any(w.production_plan_item not in closed_rows and w.sales_order_item not in closed for w in open_wos)


def refresh_plan_status(so_details):
	"""Work the status out again on the submitted Production Plans with a row for these lines (after Close
	Lines / Re-open Lines). A plan the user Closed stays Closed."""
	so_details = [d for d in set(so_details or []) if d]
	if not so_details:
		return []
	plans = frappe.get_all("Production Plan Item", filters={"sales_order_item": ["in", so_details], "docstatus": 1},
		pluck="parent", distinct=True)
	done = []
	for name in sorted(set(plans)):
		if frappe.db.get_value("Production Plan", name, "status") in ("Closed", "Cancelled"):
			continue
		pp = frappe.get_doc("Production Plan", name)
		pp.flags.ignore_permissions = True
		pp.update_status_and_bin_qty()
		done.append(name)
	return done


def _left_to_deliver(row):
	return flt(row.qty) - flt(row.delivered_qty) > QTY_EPSILON


def _rows(so, rows):
	if isinstance(rows, str):
		rows = json.loads(rows)
	rows = [r for r in (rows or []) if r]
	by_name = {d.name: d for d in so.items}
	unknown = [r for r in rows if r not in by_name]
	if unknown:
		frappe.throw(_("{0} has no line {1}.").format(so.name, ", ".join(unknown)))
	if not rows:
		frappe.throw(_("Tick the lines."))
	return [by_name[r] for r in rows]


def _check_order(so, action):
	if so.docstatus != 1:
		frappe.throw(_("Only a submitted Sales Order's lines can be {0}.").format(action))
	if so.status in ("Closed", "Completed", "On Hold"):
		frappe.throw(_("Sales Order {0} is {1}.").format(so.name, _(so.status)))
	if not frappe.has_permission("Sales Order", "write"):
		frappe.throw(_("You are not allowed to change {0}.").format(so.name), frappe.PermissionError)


@frappe.whitelist()
def get_close_lines_plan(sales_order):
	"""For the dialog: each line with what closing it does, or why it can't be closed."""
	from madhav.madhav.utils.close_sales_order import open_work_orders, plan_release

	so = frappe.get_doc("Sales Order", sales_order)
	_check_order(so, _("closed"))
	out = []
	for d in so.items:
		row = {
			"row": d.name, "idx": d.idx, "item_code": d.item_code, "item_name": d.item_name,
			"length": flt(d.get("length_size")), "qty": flt(d.qty, 3),
			"delivered_qty": flt(d.delivered_qty, 3), "closed": cint(d.get(FIELD)),
			"allowed": False, "why": "", "effects": [],
		}
		if cint(d.get(FIELD)):
			row["why"] = _("closed on {0} by {1}").format(frappe.utils.format_datetime(d.get(ON)), d.get(BY) or "")
		elif not _left_to_deliver(d):
			row["why"] = _("fully delivered")
		else:
			row["allowed"] = True
			plan = plan_release(so, [d.name])
			wos = open_work_orders(so.name, [d.name])
			if wos:
				row["effects"].append(_("{0} Work Order(s) closed: {1} ({2} t not made)").format(
					len(wos), ", ".join(w.name for w in wos), flt(sum(w.not_made_qty for w in wos), 3)))
			if plan.reservations:
				row["effects"].append(_("{0} t unreserved").format(flt(sum(r.open_qty for r in plan.reservations), 3)))
			if plan.moves:
				row["effects"].append(_("{0} t moved to {1}").format(flt(sum(m.qty for m in plan.moves), 3), plan.target))
			if not row["effects"]:
				row["effects"].append(_("no Work Order or reserved stock: only the line is marked closed"))
		out.append(row)
	return out


@frappe.whitelist()
def close_lines(sales_order, rows):
	"""Close the chosen lines; returns the For Mill (EXTRA) transfer made, if any."""
	from madhav.doc_events.delivery_note import _release_leftover_on_sre
	from madhav.madhav.utils.close_sales_order import (
		FOR_MILL,
		_close_work_order,
		_delivered_part,
		_move_to_for_mill,
		open_work_orders,
		plan_release,
	)
	from madhav.madhav.utils.reservation_release_log import LINE_CLOSED, cancelled_reservation_record, log_releases

	so = frappe.get_doc("Sales Order", sales_order)
	_check_order(so, _("closed"))
	lines = _rows(so, rows)
	refused = [
		_("Line {0} ({1}): {2}").format(d.idx, d.item_code, _("already closed") if cint(d.get(FIELD)) else _("fully delivered"))
		for d in lines if cint(d.get(FIELD)) or not _left_to_deliver(d)
	]
	if refused:
		frappe.throw("<br>".join(refused), title=_("Can't close these lines"))
	names = [d.name for d in lines]

	work_orders = open_work_orders(so.name, names)
	for w in work_orders:
		_close_work_order(w.name)

	plan = plan_release(so, names)
	if plan.moves and not plan.target:
		frappe.throw(_("Warehouse {0} not found for {1}.").format(frappe.bold(FOR_MILL), so.company))
	released = []
	for r in plan.reservations:
		if flt(r.delivered_qty) <= QTY_EPSILON:
			released.append(cancelled_reservation_record(r.name))
			sre = frappe.get_doc("Stock Reservation Entry", r.name)
			sre.flags.ignore_permissions = True
			sre.cancel()
		else:
			released.append(_release_leftover_on_sre(r.name, keep=_delivered_part(r.name)))
	log_releases(released, "Sales Order", so.name, LINE_CLOSED)
	labels = ", ".join(f"#{d.idx} {d.item_code}" for d in lines)
	se_name = None
	if plan.moves:
		se_name = _move_to_for_mill(so, plan, remarks=_(
			"Reserved stock of Sales Order {0} lines {1}, released when the lines were closed.").format(so.name, labels))

	at, by = now_datetime(), frappe.session.user
	for d in lines:
		frappe.db.set_value("Sales Order Item", d.name, {FIELD: 1, BY: by, ON: at}, update_modified=False)
	# Its Work Orders were closed before the line was marked: work the plans' status out again now.
	refresh_plan_status(names)

	notes = [_("Lines closed: {0}.").format(labels)]
	if work_orders:
		notes.append(_("Work Orders closed: {0} ({1} t not made dropped).").format(
			", ".join(w.name for w in work_orders), flt(sum(w.not_made_qty for w in work_orders), 3)))
	if plan.reservations:
		notes.append(_("{0} t unreserved.").format(flt(sum(r.open_qty for r in plan.reservations), 3)))
	if se_name:
		notes.append(_("Moved {0} t to {1} by {2}.").format(
			flt(sum(m.qty for m in plan.moves), 3), plan.target, frappe.get_desk_link("Stock Entry", se_name)))
	so.add_comment("Info", "<br>".join(notes))

	# Every line delivered or closed: the order is done too.
	if all(cint(frappe.db.get_value("Sales Order Item", d.name, FIELD)) or not _left_to_deliver(d) for d in so.items):
		from madhav.madhav.utils.close_sales_order import update_status

		update_status("Closed", so.name)
		notes.append(_("Every line is delivered or closed, so the order is Closed."))

	frappe.msgprint("<br>".join(notes), title=_("Lines closed"), indicator="green")
	return se_name


@frappe.whitelist()
def reopen_lines(sales_order, rows):
	so = frappe.get_doc("Sales Order", sales_order)
	_check_order(so, _("re-opened"))
	lines = _rows(so, rows)
	not_closed = [d for d in lines if not cint(d.get(FIELD))]
	if not_closed:
		frappe.throw(_("These lines are not closed: {0}").format(", ".join(f"#{d.idx}" for d in not_closed)))
	for d in lines:
		frappe.db.set_value("Sales Order Item", d.name, {FIELD: 0, BY: None, ON: None}, update_modified=False)
	refresh_plan_status([d.name for d in lines])
	so.add_comment("Info", _("Lines re-opened: {0}. Nothing comes back reserved; closed Work Orders stay closed.").format(
		", ".join(f"#{d.idx} {d.item_code}" for d in lines)))
	frappe.msgprint(_("Re-opened. Nothing comes back reserved; plan or reserve the line again if needed."),
		indicator="green", alert=True)


# ----------------------------------------------------------------------
# Guards: a closed line takes no delivery and no new reservation
# ----------------------------------------------------------------------


def refuse_delivery_of_closed_lines(doc, method=None):
	"""Delivery Note validate (not returns)."""
	if doc.get("is_return"):
		return
	closed = closed_lines(d.get("so_detail") for d in doc.get("items") or [])
	if not closed:
		return
	rows = [f"#{d.idx} {d.item_code} ({d.against_sales_order})" for d in doc.get("items") or [] if d.get("so_detail") in closed]
	frappe.throw(
		_("These rows are for Sales Order lines that are closed: {0}. Remove them, or re-open the line on the order "
			"(Close Lines › Re-open).").format(", ".join(rows)),
		title=_("Line closed"),
	)


def refuse_reservation_for_closed_line(doc, method=None):
	"""Stock Reservation Entry validate: no new reservation for a closed line."""
	if doc.get("voucher_type") != "Sales Order" or doc.docstatus != 0:
		return
	if is_line_closed(doc.get("voucher_detail_no")):
		frappe.throw(
			_("Sales Order {0}: the line for {1} is closed. Re-open it on the order before reserving stock for it.").format(
				doc.voucher_no, doc.item_code),
			title=_("Line closed"),
		)
