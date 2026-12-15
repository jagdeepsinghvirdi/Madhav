"""Correct a submitted Finish Work Order within 72 hours (team feedback 12, MAD-208).

Team (10 Dec 2026): "Correction should be allowed upto 72 hours to change
quantity, pieces, length, batch."

Correct (button on a submitted Finish Work Order) cancels the order's own
entries (Manufacture Stock Entries, the reservations it made, the Work Order
progress, an unplanned row's Work Order) and opens an amended copy, where
quantity, pieces, length and raw-material batches are corrected under the same
rules as a new entry; submitting it books the production again.

- 72 hours from the first submit of the production (an amended copy keeps the
  original's time, so a correction does not restart the clock).
- Refused while a batch it made has moved on (another entry, a delivery), is
  reserved to another order line, or sits on a draft entry.
- The same checks apply to a plain Cancel. A data fix past 72 h can set
  ``doc.flags.ignore_correction_window`` in the console.
- Users who may submit a Finish Work Order may correct it; the cancel runs
  with their submit right, as they have no Cancel right.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime, time_diff_in_hours

DOCTYPE = "Finish Work Order"
CORRECTION_HOURS = 72


def _stock_entries(doc):
	return [row.stock_entry_reference for row in doc.pending_work_orders if row.get("stock_entry_reference")]


def submitted_at(doc):
	"""When the production was first submitted: the earliest Manufacture Stock
	Entry of this order or of the orders it amends (None if none is known)."""
	entries, seen, current = [], set(), doc
	while current is not None and current.name not in seen:
		seen.add(current.name)
		entries += _stock_entries(current)
		parent = current.get("amended_from")
		current = frappe.get_doc(DOCTYPE, parent) if parent and frappe.db.exists(DOCTYPE, parent) else None
	if not entries:
		return None
	first = frappe.db.sql("select min(creation) from `tabStock Entry` where name in %s", (tuple(entries),))[0][0]
	return get_datetime(first) if first else None


def hours_since_submit(doc, now=None):
	at = submitted_at(doc)
	if not at:
		return None
	return time_diff_in_hours(now or now_datetime(), at)


def produced_batches(doc):
	"""[(row, item_code, warehouse, batch_no, stock_entry)] of the finished goods."""
	out = []
	for row in doc.pending_work_orders:
		se = row.get("stock_entry_reference")
		if not se:
			continue
		for d in frappe.get_all(
			"Stock Entry Detail",
			filters={"parent": se, "is_finished_item": 1},
			fields=["item_code", "t_warehouse", "batch_no", "serial_and_batch_bundle"],
		):
			batches = {d.batch_no} if d.batch_no else set()
			if d.serial_and_batch_bundle:
				batches |= set(frappe.get_all(
					"Serial and Batch Entry", filters={"parent": d.serial_and_batch_bundle}, pluck="batch_no"
				))
			for b in sorted(x for x in batches if x):
				out.append((row, d.item_code, d.t_warehouse, b, se))
	return out


def _later_movements(batch_no, own_entry):
	return frappe.db.sql(
		"""select distinct voucher_type, voucher_no from (
			select sle.voucher_type, sle.voucher_no from `tabStock Ledger Entry` sle
			inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sbe.batch_no = %(b)s and sle.is_cancelled = 0 and sle.voucher_no != %(se)s
			union all
			select voucher_type, voucher_no from `tabStock Ledger Entry`
			where batch_no = %(b)s and is_cancelled = 0 and voucher_no != %(se)s
		) t""",
		{"b": batch_no, "se": own_entry},
		as_dict=True,
	)


def _other_reservations(batch_no, doc):
	return frappe.db.sql(
		"""select distinct sre.name, sre.voucher_no from `tabStock Reservation Entry` sre
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
		where sbe.batch_no = %(b)s and sre.docstatus = 1
			and sre.status not in ('Cancelled', 'Delivered')
			and not (ifnull(sre.from_voucher_type, '') = %(dt)s and ifnull(sre.from_voucher_no, '') = %(dn)s)""",
		{"b": batch_no, "dt": DOCTYPE, "dn": doc.name},
		as_dict=True,
	)


def _draft_entries(batch_no):
	out = []
	for r in frappe.db.sql(
		"""select distinct sbb.voucher_type, sbb.voucher_no from `tabSerial and Batch Bundle` sbb
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sbb.name
		where sbe.batch_no = %s and sbb.docstatus = 0 and ifnull(sbb.voucher_no, '') != ''
			and sbb.is_cancelled = 0""",
		batch_no,
		as_dict=True,
	):
		if frappe.db.exists(r.voucher_type, r.voucher_no) and cint(
			frappe.db.get_value(r.voucher_type, r.voucher_no, "docstatus")
		) == 0:
			out.append(r)
	return out


def correction_blockers(doc):
	"""Reasons the order's production can't be taken back (empty when it can)."""
	reasons = []
	for row, item_code, warehouse, batch_no, se in produced_batches(doc):
		for m in _later_movements(batch_no, se):
			reasons.append(_("Row {0}: batch {1} has moved on: {2} {3}.").format(
				row.idx, batch_no, _(m.voucher_type), m.voucher_no))
		for r in _other_reservations(batch_no, doc):
			reasons.append(_("Row {0}: batch {1} is reserved to Sales Order {2} by {3}.").format(
				row.idx, batch_no, r.voucher_no, r.name))
		for r in _draft_entries(batch_no):
			reasons.append(_("Row {0}: batch {1} is on draft {2} {3}.").format(
				row.idx, batch_no, _(r.voucher_type), r.voucher_no))
	return reasons


def check_correction_allowed(doc, now=None):
	"""Throw when the order can no longer be corrected or cancelled."""
	if doc.flags.ignore_correction_window:
		return
	hours = hours_since_submit(doc, now=now)
	if hours is not None and hours > CORRECTION_HOURS + 1e-9:
		at = submitted_at(doc)
		frappe.throw(
			_("{0} was submitted on {1}, {2} hours ago. A Finish Work Order can be corrected or cancelled only within {3} hours of its submit.").format(
				doc.name, frappe.format(at, {"fieldtype": "Datetime"}), cint(hours), CORRECTION_HOURS),
			title=_("Correction time over"),
		)
	reasons = correction_blockers(doc)
	if reasons:
		frappe.throw(
			_("{0} can't be corrected or cancelled because the stock it made has been used:").format(doc.name)
			+ "<br>" + "<br>".join(reasons)
			+ "<br>" + _("Cancel or change those first."),
			title=_("Production already used"),
		)


@frappe.whitelist()
def get_correction_status(name):
	doc = frappe.get_doc(DOCTYPE, name)
	if doc.docstatus != 1:
		return {"allowed": False}
	hours = hours_since_submit(doc)
	left = None if hours is None else max(0.0, CORRECTION_HOURS - hours)
	return {
		"allowed": bool(frappe.has_permission(DOCTYPE, "submit", doc) and (left is None or left > 0)),
		"hours_left": flt(left, 1) if left is not None else None,
	}


@frappe.whitelist()
def correct_finish_work_order(name):
	"""Cancel the submitted order and return the name of its amended draft."""
	doc = frappe.get_doc(DOCTYPE, name)
	if doc.docstatus != 1:
		frappe.throw(_("Only a submitted Finish Work Order can be corrected."))
	if not frappe.has_permission(DOCTYPE, "submit", doc):
		frappe.throw(_("You are not allowed to correct {0}.").format(name), frappe.PermissionError)
	check_correction_allowed(doc)

	doc.flags.madhav_correction = True
	doc.flags.ignore_permissions = True
	doc.cancel()

	new = frappe.copy_doc(doc)
	new.docstatus = 0
	new.amended_from = doc.name
	for table in ("pending_work_orders", "raw_materials", "scrap_items"):
		for row in new.get(table) or []:
			row.docstatus = 0
	for row in new.pending_work_orders:
		row.stock_entry_reference = None
		if cint(row.make_it_unplanned):
			# on_cancel cancelled the row's Work Order; Save makes a new one.
			row.work_order = None
	new.flags.ignore_permissions = True
	new.insert()
	doc.add_comment("Info", _("Correction: amended as {0}.").format(new.name))
	return new.name
