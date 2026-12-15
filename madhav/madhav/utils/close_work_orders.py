"""Close several Work Orders at once from the Work Order list or report view (MAD-221, 15 Dec 2026).

The team selected Work Orders in the report view and used Actions > Edit > Status = Closed, which
ERPNext refuses ("Work Order status cannot be set to Closed"): a bulk edit is not the Close action.
The list's old "Close" action did not work either (it called ERPNext's Stop / Re-open method with
status Closed, which refuses the same way).

"Close selected" closes each Work Order exactly as the form's Status > Close button does: ERPNext's
``close_work_order(work_order, status="Closed")``, with its own permission and Job Card checks.
Madhav's Work Order class then recounts the order line (``on_close_or_cancel``): what was made
stays made, the unmade quantity goes back to the order line to plan.

* Each Work Order is checked on its own (write permission on that Work Order) and one that
  cannot be closed (draft, cancelled, already Closed or Completed, Job Card in progress, ...)
  is skipped with the reason.
* Each one is committed on its own, so a failure does not undo the others.
* More than ``BACKGROUND_THRESHOLD`` rows run as a background job; the user gets the summary as a
  message when it finishes.
"""
from __future__ import annotations

import hashlib
import json
import time

import frappe
from frappe import _
from frappe.utils import strip_html

BACKGROUND_THRESHOLD = 20
DEADLOCK_TRIES = 3
# The form's Close button shows for a submitted Work Order that is not Closed or Completed.
NOT_CLOSABLE_STATUSES = {
	"Closed": "Already Closed",
	"Completed": "Completed: nothing left to make",
}


def _clean_names(names):
	if isinstance(names, str):
		try:
			names = json.loads(names)
		except ValueError:
			names = [names]
	seen, out = set(), []
	for n in names or []:
		n = (n or "").strip() if isinstance(n, str) else n
		if n and n not in seen:
			seen.add(n)
			out.append(n)
	return out


@frappe.whitelist()
def close_selected(names):
	"""Work Order list / report view: "Close selected"."""
	names = _clean_names(names)
	if not names:
		frappe.throw(_("Select at least one Work Order."))
	frappe.has_permission("Work Order", "write", throw=True)

	if len(names) > BACKGROUND_THRESHOLD:
		job_id = "madhav_close_work_orders::" + hashlib.md5("\n".join(sorted(names)).encode()).hexdigest()
		job = frappe.enqueue(
			"madhav.madhav.utils.close_work_orders.close_in_background",
			queue="long",
			timeout=60 * 60,
			job_id=job_id,
			deduplicate=True,
			names=names,
		)
		return {"queued": bool(job), "already_running": not job, "count": len(names)}

	result = close_work_orders(names)
	result["summary"] = summary_html(result)
	return result


def close_in_background(names):
	"""Background job: close, then send the summary to the user who asked."""
	result = close_work_orders(names)
	frappe.publish_realtime(
		"msgprint",
		{
			"message": summary_html(result),
			"title": _("Close selected Work Orders"),
			"indicator": "green" if not result["skipped"] else "orange",
		},
		user=frappe.session.user,
		after_commit=True,
	)
	frappe.publish_realtime("list_update", {"doctype": "Work Order"}, user=frappe.session.user, after_commit=True)
	return result


def close_work_orders(names):
	"""Close each Work Order in turn. Returns {"closed": [names], "skipped": [{name, reason}]}."""
	closed, skipped = [], []
	for name in _clean_names(names):
		reason = skip_reason(name)
		if reason:
			skipped.append({"name": name, "reason": reason})
			continue
		error = _close_one(name)
		if error:
			skipped.append({"name": name, "reason": error})
		else:
			closed.append(name)
	return {"closed": closed, "skipped": skipped}


def skip_reason(name):
	"""Why this Work Order can't be closed by this user, or None."""
	wo = frappe.db.get_value("Work Order", name, ["docstatus", "status"], as_dict=True)
	if not wo:
		return _("Not found")
	if wo.docstatus == 0:
		return _("Draft: not submitted")
	if wo.docstatus == 2:
		return _("Cancelled")
	if wo.status in NOT_CLOSABLE_STATUSES:
		return _(NOT_CLOSABLE_STATUSES[wo.status])
	if not frappe.has_permission("Work Order", "write", doc=name):
		return _("You have no permission to close it")
	return None


def _close_one(name):
	"""Close one Work Order with ERPNext's close; commit it. Returns an error text or None."""
	from erpnext.manufacturing.doctype.work_order.work_order import close_work_order

	for attempt in range(DEADLOCK_TRIES):
		log_len = len(frappe.local.message_log)
		frappe.db.savepoint("madhav_close_wo")
		try:
			close_work_order(name, "Closed")
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			del frappe.local.message_log[log_len:]
			# Another user holds these rows (deadlock or lock wait timeout): undo this one and try
			# again. A full rollback is safe: earlier rows are already committed.
			frappe.db.rollback()
			if attempt == DEADLOCK_TRIES - 1:
				return _("The database was busy; try this one again")
			time.sleep(1 + attempt)
			continue
		except Exception as e:
			frappe.db.rollback(save_point="madhav_close_wo")
			messages = frappe.local.message_log[log_len:]
			del frappe.local.message_log[log_len:]
			text = strip_html(str(e) or "").strip()
			if not text and messages:
				text = strip_html(str(messages[-1].get("message") or "")).strip()
			if not isinstance(e, frappe.ValidationError):
				frappe.log_error(title=f"Close selected Work Orders: {name}")
			return text or e.__class__.__name__
		# One summary replaces ERPNext's "Work Order has been Closed" per row.
		closed_msg = _("Work Order has been {0}").format("Closed")
		frappe.local.message_log[log_len:] = [
			m for m in frappe.local.message_log[log_len:] if m.get("message") != closed_msg
		]
		_commit_row()
		return None


def _commit_row():
	"""Each Work Order stands on its own (tests run inside one transaction)."""
	if not frappe.flags.in_test:
		frappe.db.commit()


def summary_html(result):
	closed, skipped = result.get("closed") or [], result.get("skipped") or []
	link = lambda n: '<a href="/app/work-order/{0}">{0}</a>'.format(frappe.utils.escape_html(n))  # noqa: E731
	parts = [
		"<p>"
		+ (
			_("1 Work Order closed.")
			if len(closed) == 1
			else _("{0} Work Orders closed.").format(len(closed))
		)
		+ "</p>"
	]
	if skipped:
		parts.append("<p>" + _("Not closed ({0}):").format(len(skipped)) + "</p>")
		parts.append(
			"<ul>"
			+ "".join(
				"<li>{0}: {1}</li>".format(link(s["name"]), frappe.utils.escape_html(s["reason"])) for s in skipped
			)
			+ "</ul>"
		)
	return "".join(parts)
