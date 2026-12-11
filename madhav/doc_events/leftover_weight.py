"""Automatic removal of leftover weight (team answer 4.8 and sheet 7 Q8; built 5 Dec 2026).

When a Delivery Note takes the last bars of a batch, the batch can still hold
some weight: the bars weighed less than the weight booked into the batch. No
bar is left to deliver it, so it stayed in stock for ever (121 batches on
4 Dec). It is now taken out by a Stock Reconciliation that sets the batch to 0,
posted 10 seconds after the note: the mirror of the top-up a note posts 10
seconds before when the bars weigh more.

Rules (answer-4-8-leftover-weight.md, section 4b; account confirmed by the team):
- only items kept in pieces (FINISH GOODS, CHANNEL), and only a batch whose
  piece ledger in the note's warehouse is at 0 bars after the note;
- only if the weight left is at most the delivery tolerance (3 %, Stock
  Settings) of the weight that came into the batch in that warehouse; more
  than that is likely a wrong piece count, so it stays on the Leftover Weight
  Audit as "Leftover pending" for stores to check. No limit on a batch a
  Finish Work Order made that went out on a Deliver-as-Qty-off row (team
  feedback 12, MAD-188 / MAD-198: production books the actual weight, a
  section-weight order is billed the section weight, "and in Last if PCS
  reduced to Nil then system will automatically create the stock
  reconciliation"; section_weight_billing.py);
- only weight no reservation holds (the note's release of a fully delivered
  line runs first), and only when nothing moved the batch after the note;
- Stock Adjustment account (company default), cost center and branch of the
  note;
- cancelling the note cancels the removal first (kept, cancelled, for audit).
  A return needs nothing: returned bars come back with their own weight.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime

EPS = 0.0005
NOTE_FIELD = "madhav_leftover_of_delivery_note"

ABOVE_LIMIT = "above_limit"
RESERVED = "reserved"
MOVED_LATER = "moved_later"
OFF_GRID = "off_grid"


def remove_leftover_weight(doc):
	"""Delivery Note on_submit, after the stock and the bars are posted."""
	if getattr(doc, "docstatus", None) != 1 or cint(getattr(doc, "is_return", 0)):
		return None
	if not frappe.get_meta("Stock Reconciliation").has_field(NOTE_FIELD):
		return None
	removable, held = leftover_batches(doc)
	if held:
		doc.flags.madhav_leftover_held = held
	if not removable:
		return None
	sr = _post_removal(doc, removable)
	frappe.msgprint(
		_("Leftover weight with no bar behind it was taken out of stock by {0}: {1}").format(
			frappe.get_desk_link("Stock Reconciliation", sr.name),
			", ".join(f"{r.batch_no} {flt(r.weight, 3)} t" for r in removable),
		),
		indicator="blue",
		alert=True,
	)
	return sr.name


def cancel_leftover_removal(doc):
	"""Delivery Note before_cancel: cancel the removal before the stock comes back.

	Also a later note's removal on one of this note's batches: ERPNext refuses
	to move a batch before a Stock Reconciliation on it ("Since the stock
	reconciliation exists for future dates, cancel it first"), and once this
	note's bars are back the weight is no longer a leftover.
	"""
	if not frappe.get_meta("Stock Reconciliation").has_field(NOTE_FIELD):
		return []
	names = frappe.get_all(
		"Stock Reconciliation", filters={NOTE_FIELD: doc.name, "docstatus": 1}, pluck="name"
	)
	if not cint(doc.get("is_return")):
		names += [n for n in later_removals_on_batches(doc) if n not in names]
	for name in names:
		sr = frappe.get_doc("Stock Reconciliation", name)
		sr.flags.ignore_permissions = True
		sr.cancel()
		if sr.get(NOTE_FIELD) != doc.name:
			sr.add_comment("Info", cancelled_with_text(doc.name))
	return names


CANCELLED_WITH = "Cancelled with Delivery Note "


def cancelled_with_text(note):
	return CANCELLED_WITH + note + _(", an earlier note on the same batch: its bars are back in stock.")


def later_removals_on_batches(doc):
	keys = batches_on_note(doc)
	if not keys:
		return []
	at = _note_datetime(doc)
	found = []
	for item_code, warehouse, batch_no in keys:
		found += frappe.db.sql_list(
			f"""select distinct sr.name from `tabStock Reconciliation` sr
			inner join `tabStock Reconciliation Item` sri on sri.parent = sr.name
			where sr.docstatus = 1 and ifnull(sr.{NOTE_FIELD}, '') not in ('', %s)
				and sri.item_code = %s and sri.warehouse = %s and sri.batch_no = %s
				and timestamp(sr.posting_date, sr.posting_time) >= %s""",
			(doc.name, item_code, warehouse, batch_no, at),
		)
	return list(dict.fromkeys(found))


def leftover_batches(doc):
	"""(removable, held) batch rows of this submitted note."""
	limit = limit_percent()
	removable, held = [], []
	section_weight_keys = set(batches_on_note(doc, section_weight_rows_only=True))
	for item_code, warehouse, batch_no in batches_on_note(doc):
		if not cint(frappe.get_cached_value("Item", item_code, "required_stock_in_pieces")):
			continue
		bars = bar_balance(item_code, warehouse, batch_no)
		if bars is None or bars > 0.0001:
			continue
		weight = batch_weight(item_code, warehouse, batch_no)
		if weight <= EPS:
			continue
		row = frappe._dict(item_code=item_code, warehouse=warehouse, batch_no=batch_no, weight=weight)
		row.came_in = weight_in(item_code, warehouse, batch_no)
		row.percent = flt(weight * 100 / row.came_in, 2) if row.came_in > EPS else None
		no_limit = (item_code, warehouse, batch_no) in section_weight_keys and made_by_finish_work_order(
			item_code, batch_no
		)
		if row.percent is None or (row.percent > limit + 1e-9 and not no_limit):
			held.append(row.update(reason=ABOVE_LIMIT))
		elif reserved_on_batch(warehouse, batch_no) > EPS:
			held.append(row.update(reason=RESERVED))
		elif moved_after(doc, item_code, warehouse, batch_no):
			held.append(row.update(reason=MOVED_LATER))
		elif flt(weight, 3) > weight + 1e-9:
			# Team feedback 12, MAD-206: ERPNext reconciles at 3 decimals, so
			# 0.004712 t would be taken as 0.005 t and the batch would go below
			# 0, which stops the note's Submit. Such a weight stays pending.
			held.append(row.update(reason=OFF_GRID))
		else:
			removable.append(row)
	return removable, held


def limit_percent():
	from madhav.doc_events.delivery_note import _delivery_tolerance_percent

	return flt(_delivery_tolerance_percent())


def made_by_finish_work_order(item_code, batch_no):
	"""True when a submitted Finish Work Order's manufacture entry brought the
	batch in (at its actual weight since team feedback 12)."""
	return bool(frappe.db.sql(
		"""select sle.name from `tabStock Ledger Entry` sle
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		inner join `tabPending Work Orders` pwo on pwo.stock_entry_reference = sle.voucher_no
			and pwo.docstatus = 1 and pwo.parenttype = 'Finish Work Order'
		where sle.is_cancelled = 0 and sle.actual_qty > 0 and sle.voucher_type = 'Stock Entry'
			and sle.item_code = %s and sbe.batch_no = %s
		limit 1""",
		(item_code, batch_no),
	))


def batches_on_note(doc, section_weight_rows_only=False):
	keys = []
	for row in doc.items:
		if not row.item_code or not row.warehouse:
			continue
		if section_weight_rows_only and cint(row.get("custom_deliver_as_qty")):
			continue
		batches = []
		if row.get("serial_and_batch_bundle"):
			batches = frappe.get_all(
				"Serial and Batch Entry",
				filters={"parent": row.serial_and_batch_bundle, "parenttype": "Serial and Batch Bundle"},
				pluck="batch_no",
				order_by="idx asc",
			)
		if row.get("batch_no"):
			batches.append(row.batch_no)
		for batch_no in batches:
			key = (row.item_code, row.warehouse, batch_no)
			if batch_no and key not in keys:
				keys.append(key)
	return keys


def bar_balance(item_code, warehouse, batch_no):
	"""Bars in the piece ledger; None when the batch has no piece ledger there."""
	row = frappe.db.sql(
		"""select count(*), sum(actual_qty) from `tabPiece Stock Ledger Entry`
		where item_code = %s and warehouse = %s and batch_no = %s and is_cancelled = 0""",
		(item_code, warehouse, batch_no),
	)[0]
	return flt(row[1]) if row[0] else None


def batch_weight(item_code, warehouse, batch_no):
	return flt(frappe.db.sql(
		"""select sum(sign(sle.actual_qty) * abs(sbe.qty))
		from `tabStock Ledger Entry` sle
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and sbe.batch_no = %s""",
		(item_code, warehouse, batch_no),
	)[0][0])


def weight_in(item_code, warehouse, batch_no):
	"""Weight that came into the batch in this warehouse (receipts, transfers in, top-ups)."""
	return flt(frappe.db.sql(
		"""select sum(abs(sbe.qty))
		from `tabStock Ledger Entry` sle
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.is_cancelled = 0 and sle.actual_qty > 0 and sle.item_code = %s
			and sle.warehouse = %s and sbe.batch_no = %s""",
		(item_code, warehouse, batch_no),
	)[0][0])


def reserved_on_batch(warehouse, batch_no):
	return flt(frappe.db.sql(
		"""select sum(sbe.qty - ifnull(sbe.delivered_qty, 0))
		from `tabStock Reservation Entry` sre
		inner join `tabSerial and Batch Entry` sbe
			on sbe.parent = sre.name and sbe.parenttype = 'Stock Reservation Entry'
		where sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')
			and sre.warehouse = %s and sbe.batch_no = %s""",
		(warehouse, batch_no),
	)[0][0])


def moved_after(doc, item_code, warehouse, batch_no):
	"""A back-dated note: the batch moved after it, so its balance then is not now's."""
	return bool(frappe.db.sql(
		"""select sle.name from `tabStock Ledger Entry` sle
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and sbe.batch_no = %s
			and sle.voucher_no != %s and sle.posting_datetime > %s
		limit 1""",
		(item_code, warehouse, batch_no, doc.name, _note_datetime(doc)),
	))


def _note_datetime(doc):
	posting = frappe.db.get_value("Delivery Note", doc.name, ["posting_date", "posting_time"], as_dict=True)
	posting = posting or frappe._dict(posting_date=doc.posting_date, posting_time=doc.posting_time)
	return get_datetime(f"{posting.posting_date} {posting.posting_time}")


def removal_datetime(doc):
	"""10 seconds after the note, on the note's own day."""
	at = _note_datetime(doc)
	after = add_to_date(at, seconds=10)
	if after.date() != at.date():
		after = at.replace(hour=23, minute=59, second=59)
	return after.replace(microsecond=0)


def _note_dimension(doc, field):
	value = doc.get(field) if doc.meta.has_field(field) else None
	if not value:
		value = next((r.get(field) for r in doc.items if r.get(field)), None)
	return value


def _post_removal(doc, rows):
	at = removal_datetime(doc)
	sr = frappe.new_doc("Stock Reconciliation")
	sr.company = doc.company
	sr.purpose = "Stock Reconciliation"
	sr.set_posting_time = 1
	sr.posting_date = at.date()
	sr.posting_time = at.strftime("%H:%M:%S")
	sr.expense_account = frappe.get_cached_value("Company", doc.company, "stock_adjustment_account")
	sr.set(NOTE_FIELD, doc.name)
	for field in ("cost_center", "branch"):
		if sr.meta.has_field(field):
			sr.set(field, _note_dimension(doc, field))
	for r in rows:
		# The site Server Script "Update Batch details" copies these onto the
		# Batch: pass the batch's own values so its length is kept.
		batch = frappe.db.get_value(
			"Batch", r.batch_no, ["pieces", "average_length", "assorted_length", "section_weight"], as_dict=True
		) or frappe._dict()
		sr.append("items", {
			"item_code": r.item_code,
			"warehouse": r.warehouse,
			"use_serial_batch_fields": 1,
			"batch_no": r.batch_no,
			"qty": 0,
			"valuation_rate": 0,
			"reconcile_all_serial_batch": 0,
			"pieces": cint(batch.pieces),
			"length": flt(batch.average_length),
			"average_length": flt(batch.average_length),
			"assorted_length": batch.assorted_length,
			"section_weight": flt(batch.section_weight),
		})
	sr.flags.ignore_permissions = True
	sr.insert(ignore_permissions=True)
	sr.submit()
	return sr
