# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Leftover Weight Audit (team answer 4.8, 1 Dec 2026: "we need report of such
transactions for audit").

Kinds of row:
- Weight added by Delivery Note: the Stock Reconciliation a Deliver-as-Qty
  note posts when the bars weigh more than the batch holds.
- Leftover weight removed: the Stock Reconciliation a note posts when it took
  the last bars of a batch and up to 3 % of the batch's weight was left
  (from 5 Dec 2026); "Leftover removal cancelled" when the note was cancelled.
- Reservation released: weight a Delivery Note freed from a reservation once
  every reserved bar of the batch was delivered; "(order closed)" for what
  closing an order released. From the Reservation Release Log (5 Dec 2026 on)
  and, before it, the note's release comment.
- Reservation restored (note cancelled): the same weight put back when that
  note was cancelled (negative), from 2 Dec 2026 on.
- Leftover pending: batches with 0 bars that still hold weight, today, with
  why the ERP did not remove it (above 3 %, still reserved, older than the
  automatic removal). It is listed here for stores to check.

The date filters apply to all but Leftover pending, which is always as of now.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, getdate

ADDED = "Weight added by Delivery Note"
REMOVED = "Leftover weight removed"
REMOVAL_CANCELLED = "Leftover removal cancelled (note cancelled)"
RELEASED = "Reservation released"
RELEASED_CLOSED = "Reservation released (order closed)"
RESTORED = "Reservation restored (note cancelled)"
PENDING = "Leftover pending"
EPS = 0.0005


def execute(filters=None):
	filters = frappe._dict(filters or {})
	data = []
	if filters.get("event") in (None, "", ADDED):
		data += weight_added(filters)
	if filters.get("event") in (None, "", REMOVED, REMOVAL_CANCELLED):
		events = (REMOVED, REMOVAL_CANCELLED) if not filters.get("event") else (filters.event,)
		data += weight_removed(filters, events)
	if filters.get("event") in (None, "", RELEASED, RELEASED_CLOSED, RESTORED):
		events = (RELEASED, RELEASED_CLOSED, RESTORED) if not filters.get("event") else (filters.event,)
		data += reservations_released(filters, events)
	if filters.get("event") in (None, "", PENDING):
		data += leftover_pending(filters)
	data.sort(key=lambda r: (str(r.get("posting_date") or ""), r.get("event") or ""), reverse=True)
	return get_columns(), data


def get_columns():
	return [
		{"label": _("Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 95},
		{"label": _("Event"), "fieldname": "event", "fieldtype": "Data", "width": 190},
		{"label": _("Voucher Type"), "fieldname": "voucher_type", "fieldtype": "Data", "width": 150},
		{"label": _("Voucher"), "fieldname": "voucher_no", "fieldtype": "Dynamic Link", "options": "voucher_type", "width": 150},
		{"label": _("Delivery Note"), "fieldname": "delivery_note", "fieldtype": "Link", "options": "Delivery Note", "width": 130},
		{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order", "width": 125},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 110},
		{"label": _("Item"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 100},
		{"label": _("Batch"), "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 115},
		{"label": _("Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 160},
		{"label": _("Weight Before (t)"), "fieldname": "weight_before", "fieldtype": "Float", "precision": 3, "width": 115},
		{"label": _("Weight Change (t)"), "fieldname": "weight_change", "fieldtype": "Float", "precision": 3, "width": 120},
		{"label": _("Reservation Released (t)"), "fieldname": "released_qty", "fieldtype": "Float", "precision": 3, "width": 150},
		{"label": _("Leftover (t)"), "fieldname": "leftover_qty", "fieldtype": "Float", "precision": 3, "width": 95},
		{"label": _("Bars"), "fieldname": "bars", "fieldtype": "Float", "precision": 0, "width": 60},
		{"label": _("User"), "fieldname": "user", "fieldtype": "Link", "options": "User", "width": 170},
		{"label": _("Note"), "fieldname": "note", "fieldtype": "Data", "width": 260},
	]


def _date_conditions(filters, column):
	conditions, values = [], {}
	if filters.get("from_date"):
		conditions.append(f"{column} >= %(from_date)s")
		values["from_date"] = filters.from_date
	if filters.get("to_date"):
		conditions.append(f"{column} <= %(to_date)s")
		values["to_date"] = filters.to_date
	return conditions, values


def _keep(row, filters):
	for field in ("warehouse", "item_code", "batch_no", "delivery_note"):
		if filters.get(field) and row.get(field) != filters.get(field):
			return False
	return True


def _bundle_batch(bundle):
	if not bundle:
		return None
	return frappe.db.get_value("Serial and Batch Entry", {"parent": bundle}, "batch_no", order_by="idx asc")


def _dn_order(delivery_note, item_code, batch_no):
	"""The order of the note's row that took this batch (a note can carry the
	same item for two orders); the item's first row when no row names the batch."""
	if not delivery_note:
		return None
	order = frappe.db.sql(
		"""select dni.against_sales_order from `tabDelivery Note Item` dni
		left join `tabSerial and Batch Entry` sbe on sbe.parent = dni.serial_and_batch_bundle
		where dni.parent = %s and dni.item_code = %s and (sbe.batch_no = %s or dni.batch_no = %s)
		order by dni.idx limit 1""",
		(delivery_note, item_code, batch_no, batch_no),
	)
	if order:
		return order[0][0]
	return frappe.db.get_value(
		"Delivery Note Item", {"parent": delivery_note, "item_code": item_code}, "against_sales_order")


def weight_added(filters):
	conditions, values = _date_conditions(filters, "sr.posting_date")
	conditions += ["sr.docstatus = 1", "ifnull(sri.delivery_note_ref, '') != ''"]
	rows = frappe.db.sql(
		f"""
		select sr.posting_date, sr.name as voucher_no, sr.owner as user, sri.delivery_note_ref as delivery_note,
			sri.item_code, sri.batch_no, sri.serial_and_batch_bundle, sri.warehouse,
			sri.current_qty as weight_before, sri.qty - sri.current_qty as weight_change
		from `tabStock Reconciliation Item` sri
		inner join `tabStock Reconciliation` sr on sr.name = sri.parent
		where {" and ".join(conditions)}
		""",
		values,
		as_dict=True,
	)
	out = []
	for r in rows:
		r.event, r.voucher_type = ADDED, "Stock Reconciliation"
		r.batch_no = r.batch_no or _bundle_batch(r.serial_and_batch_bundle)
		r.sales_order = _dn_order(r.delivery_note, r.item_code, r.batch_no)
		r.customer = frappe.db.get_value("Delivery Note", r.delivery_note, "customer")
		if _keep(r, filters):
			out.append(r)
	return out


def weight_removed(filters, events=(REMOVED, REMOVAL_CANCELLED)):
	"""Removal vouchers of Delivery Notes (cancelled ones give both rows)."""
	from madhav.doc_events.leftover_weight import NOTE_FIELD

	if not frappe.get_meta("Stock Reconciliation").has_field(NOTE_FIELD):
		return []
	rows = frappe.db.sql(
		f"""
		select sr.posting_date, date(sr.modified) as cancelled_date, sr.docstatus, sr.name as voucher_no,
			sr.owner as user, sr.modified_by, sr.{NOTE_FIELD} as delivery_note,
			sri.item_code, sri.batch_no, sri.warehouse, sri.current_qty as weight_before
		from `tabStock Reconciliation Item` sri
		inner join `tabStock Reconciliation` sr on sr.name = sri.parent
		where sr.docstatus in (1, 2) and ifnull(sr.{NOTE_FIELD}, '') != ''
		""",
		as_dict=True,
	)
	out = []
	for r in rows:
		base = dict(
			voucher_type="Stock Reconciliation", voucher_no=r.voucher_no, delivery_note=r.delivery_note,
			item_code=r.item_code, batch_no=r.batch_no, warehouse=r.warehouse, weight_before=flt(r.weight_before),
			customer=frappe.db.get_value("Delivery Note", r.delivery_note, "customer"),
			sales_order=_dn_order(r.delivery_note, r.item_code, r.batch_no),
		)
		found = []
		if REMOVED in events:
			found.append(frappe._dict(base, event=REMOVED, posting_date=r.posting_date,
				weight_change=-flt(r.weight_before, 3), user=r.user))
		if r.docstatus == 2 and REMOVAL_CANCELLED in events:
			found.append(frappe._dict(base, event=REMOVAL_CANCELLED, posting_date=r.cancelled_date,
				weight_change=flt(r.weight_before, 3), user=r.modified_by,
				note=_cancelled_with(r.voucher_no)))
		out += [x for x in found if _in_dates(x.posting_date, filters) and _keep(x, filters)]
	return out


def _cancelled_with(sr_name):
	"""A removal cancelled by an earlier note's cancel says which note."""
	from madhav.doc_events.leftover_weight import CANCELLED_WITH

	return frappe.db.get_value(
		"Comment",
		{"reference_doctype": "Stock Reconciliation", "reference_name": sr_name,
			"content": ["like", CANCELLED_WITH + "%"]},
		"content",
	)


def _in_dates(date, filters):
	date = str(date or "")
	if filters.get("from_date") and date < str(filters.from_date):
		return False
	if filters.get("to_date") and date > str(filters.to_date):
		return False
	return True


def reservations_released(filters, events=(RELEASED, RELEASED_CLOSED, RESTORED)):
	"""Releases from the Reservation Release Log, and before it the release
	comments of Delivery Notes. A cancelled note's record is kept (since
	2 Dec 2026) and gives both the release and its restore."""
	out, logged_notes = released_from_log(filters, events)
	return out + released_from_comments(filters, events, logged_notes)


def released_from_log(filters, events):
	from madhav.madhav.utils.reservation_release_log import DOCTYPE, ORDER_CLOSED

	if not frappe.db.table_exists(DOCTYPE):
		return [], set()
	logs = frappe.get_all(DOCTYPE, fields=[
		"name", "release_date", "reason", "status", "source_doctype", "source_name", "sales_order",
		"stock_reservation_entry", "item_code", "batch_no", "warehouse", "reserved_before", "released",
		"owner", "restored_by", "restored_on"])
	out, logged_notes = [], set()
	for g in logs:
		note = g.source_name if g.source_doctype == "Delivery Note" else None
		if note:
			logged_notes.add(note)
		base = dict(
			voucher_type="Stock Reservation Entry", voucher_no=g.stock_reservation_entry,
			delivery_note=note, sales_order=g.sales_order,
			customer=frappe.db.get_value("Sales Order", g.sales_order, "customer") if g.sales_order else None,
			item_code=g.item_code, batch_no=g.batch_no, warehouse=g.warehouse,
			weight_before=flt(g.reserved_before), note=_(g.reason),
		)
		event = RELEASED_CLOSED if g.reason == ORDER_CLOSED else RELEASED
		rows = []
		if event in events:
			rows.append(frappe._dict(base, event=event, posting_date=getdate(g.release_date),
				released_qty=flt(g.released, 3), user=g.owner))
		if g.status == "Restored" and RESTORED in events:
			rows.append(frappe._dict(base, event=RESTORED, posting_date=getdate(g.restored_on),
				released_qty=-flt(g.released, 3), user=g.restored_by))
		out += [r for r in rows if _in_dates(r.posting_date, filters) and _keep(r, filters)]
	return out, logged_notes


def released_from_comments(filters, events, logged_notes=()):
	from madhav.doc_events.delivery_note import RELEASED_SRE_COMMENT_PREFIX, RESTORED_SRE_COMMENT_PREFIX

	comments = frappe.db.sql(
		"""select c.reference_name, c.content, date(c.creation) as posting_date,
			date(c.modified) as restored_date, c.owner, c.modified_by
		from `tabComment` c
		where c.reference_doctype = 'Delivery Note'
			and (c.content like %(released)s or c.content like %(restored)s)""",
		{"released": RELEASED_SRE_COMMENT_PREFIX + "%", "restored": RESTORED_SRE_COMMENT_PREFIX + "%"},
		as_dict=True,
	)
	out = []
	for c in comments:
		if c.reference_name in logged_notes:
			continue
		restored = c.content.startswith(RESTORED_SRE_COMMENT_PREFIX)
		prefix = RESTORED_SRE_COMMENT_PREFIX if restored else RELEASED_SRE_COMMENT_PREFIX
		try:
			records = json.loads(c.content[len(prefix):])
		except ValueError:
			continue
		for rec in records:
			sre = frappe.db.get_value(
				"Stock Reservation Entry", rec.get("sre"),
				["item_code", "warehouse", "voucher_no"], as_dict=True)
			if not sre:
				continue
			for entry in rec.get("entries") or []:
				batch_no = entry.get("batch_no")
				released = entry.get("released")
				if batch_no is None or released is None:
					# Records written before 2 Dec 2026: read the reservation now.
					now = frappe.db.get_value("Serial and Batch Entry", entry.get("name"), ["batch_no", "qty"], as_dict=True)
					if not now:
						continue
					batch_no = batch_no or now.batch_no
					if released is None:
						released = flt(entry.get("qty")) - flt(now.qty)
				if flt(released) <= EPS:
					continue
				base = dict(
					voucher_type="Stock Reservation Entry", voucher_no=rec.get("sre"),
					delivery_note=c.reference_name, sales_order=sre.voucher_no,
					customer=frappe.db.get_value("Sales Order", sre.voucher_no, "customer"),
					item_code=sre.item_code, batch_no=batch_no, warehouse=sre.warehouse,
					weight_before=flt(entry.get("qty")),
				)
				rows = []
				if RELEASED in events:
					rows.append(frappe._dict(base, event=RELEASED, posting_date=c.posting_date,
						released_qty=flt(released, 3), user=c.owner))
				if restored and RESTORED in events:
					rows.append(frappe._dict(base, event=RESTORED, posting_date=c.restored_date,
						released_qty=-flt(released, 3), user=c.modified_by))
				out += [r for r in rows if _in_dates(r.posting_date, filters) and _keep(r, filters)]
	return out


def leftover_pending(filters):
	"""Batch-warehouses whose piece ledger is at 0 bars while the stock ledger
	still holds weight. Only batches with a piece ledger can be judged."""
	conditions, values = ["psle.is_cancelled = 0"], {}
	for field, column in (("warehouse", "psle.warehouse"), ("item_code", "psle.item_code"), ("batch_no", "psle.batch_no")):
		if filters.get(field):
			conditions.append(f"{column} = %({field})s")
			values[field] = filters.get(field)
	zero_bars = frappe.db.sql(
		f"""select psle.item_code, psle.warehouse, psle.batch_no, sum(psle.actual_qty) as bars,
			max(psle.posting_date) as posting_date
		from `tabPiece Stock Ledger Entry` psle
		where {" and ".join(conditions)} and ifnull(psle.batch_no, '') != ''
		group by psle.item_code, psle.warehouse, psle.batch_no
		having sum(psle.actual_qty) <= 0.0001""",
		values,
		as_dict=True,
	)
	out = []
	for z in zero_bars:
		weight = flt(frappe.db.sql(
			"""select sum(sign(sle.actual_qty) * abs(sbe.qty))
			from `tabStock Ledger Entry` sle
			inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and sbe.batch_no = %s""",
			(z.item_code, z.warehouse, z.batch_no),
		)[0][0])
		if weight <= EPS:
			continue
		last = frappe.db.get_value(
			"Piece Stock Ledger Entry",
			{"item_code": z.item_code, "warehouse": z.warehouse, "batch_no": z.batch_no, "is_cancelled": 0},
			["voucher_type", "voucher_no"], order_by="posting_date desc, posting_time desc, creation desc", as_dict=True,
		) or frappe._dict()
		row = frappe._dict(
			event=PENDING, posting_date=z.posting_date, voucher_type=last.voucher_type, voucher_no=last.voucher_no,
			delivery_note=last.voucher_no if last.voucher_type == "Delivery Note" else None,
			item_code=z.item_code, batch_no=z.batch_no, warehouse=z.warehouse,
			leftover_qty=flt(weight, 3), bars=flt(z.bars),
		)
		if row.delivery_note:
			row.sales_order = _dn_order(row.delivery_note, row.item_code, row.batch_no)
			row.customer = frappe.db.get_value("Delivery Note", row.delivery_note, "customer")
		if _keep(row, filters):
			row.note = _why_pending(row, weight)
			out.append(row)
	return out


def _why_pending(row, weight):
	"""Why the automatic removal did not take this weight out."""
	from madhav.doc_events import leftover_weight as lw

	if lw.reserved_on_batch(row.warehouse, row.batch_no) > EPS:
		return _("Still reserved: release or deliver the reservation first")
	came_in = lw.weight_in(row.item_code, row.warehouse, row.batch_no)
	limit = lw.limit_percent()
	if came_in <= EPS:
		return _("No receipt of this batch in this warehouse")
	percent = flt(weight * 100 / came_in, 1)
	if percent > limit:
		return _("{0} % of the {1} t that came in, above {2} %: check the bar count").format(
			percent, flt(came_in, 3), flt(limit))
	return _("{0} % of the weight that came in. Not removed automatically: the last bars left "
		"before 5 Dec 2026, or not by a Delivery Note").format(percent)
