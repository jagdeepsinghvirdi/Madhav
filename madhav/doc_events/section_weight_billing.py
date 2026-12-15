"""Section-weight billing of the mill's own production (team feedback 12, 10 Dec 2026).

MAD-188 / MAD-198: "At the time of production we should allow to book the
actual weight for RM proper consumption, either it is Section weight or it is
Actual weight billing. At the Time of Billing In case of Delivery as Qty is
marked in order (Actual weight orders) billing will be on actual weight and in
case of section weight billing it will be billed on section weight and in Last
if PCS reduced to Nil then system will automatically create the stock
reconciliation."

A Finish Work Order now puts the actual (scale) weight into stock. On a
Delivery Note row with Deliver as Qty off, each batch a Finish Work Order made
is billed at its section weight: bars x the batch's length x the batch's
section weight / 1000, at 3 decimals (the stock precision; MAD-206). Other
batches, and Deliver-as-Qty rows (billed at Invoice Qty), are not touched.

- A heavier batch gives less than it holds: the weight left once its last bar
  is gone is removed by the leftover removal (leftover_weight.py), with no
  3 % limit for such a batch.
- A lighter batch is short only on the note that takes its last bars: the
  note tops it up by a Stock Reconciliation 10 seconds before it, as a
  Deliver-as-Qty note does (create_stock_reconciliation). The top-up carries
  delivery_note_ref, so cancelling the note cancels it, and the reservations
  it had to release come back from the note's snapshot.

Batches put into stock at section weight before this change bill the same
weight they hold: a share within a gram of the section weight is left as it
is, so they bill and clear as before.
"""

import math

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime, nowtime

PRECISION = 3
UNIT = 10 ** -PRECISION
SHORTFALL_ATTR = "_madhav_section_weight_shortfall"
BILLED_ATTR = "_madhav_section_weight_billed"


def section_weight_qty(pieces, length, section_weight):
	"""Bars x length (m) x section weight (kg/m) / 1000, in tonnes at 3 decimals."""
	pieces, length, section_weight = cint(pieces), flt(length), flt(section_weight)
	if pieces <= 0 or length <= 0 or section_weight <= 0:
		return None
	return flt(pieces * length * section_weight / 1000, PRECISION)


def row_bills_section_weight(doc, row):
	"""A Sales Order row of a note going out, Deliver as Qty off, with a bundle."""
	return bool(
		not cint(doc.get("is_return"))
		and not cint(row.get("custom_deliver_as_qty"))
		and row.get("so_detail")
		and row.get("serial_and_batch_bundle")
		and row.get("item_code")
	)


def _ceil_to_grid(value):
	return flt(math.ceil(flt(value) / UNIT - 1e-6) * UNIT, PRECISION)


def bill_section_weight(doc, row, already_claimed=None):
	"""Before submit: bill the row's Finish Work Order batches at section weight.

	Rewrites the row's draft bundle entries (bars unchanged) and the row Qty.
	Returns {batch_no: shortfall} for batches that hold less than they bill
	(also kept on the row for top_up_section_weight_rows), or None.
	"""
	from madhav.doc_events.leftover_weight import batch_weight, made_by_finish_work_order

	if not row_bills_section_weight(doc, row):
		return None
	bundle = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
	entries = [e for e in bundle.entries if e.batch_no]
	if not entries:
		return None
	warehouse = row.warehouse or bundle.warehouse
	claimed = already_claimed or {}

	changed, shortfalls = False, {}
	for entry in entries:
		if not made_by_finish_work_order(row.item_code, entry.batch_no):
			continue
		batch = frappe.db.get_value(
			"Batch", entry.batch_no, ["average_length", "section_weight"], as_dict=True
		) or frappe._dict()
		target = section_weight_qty(
			entry.pieces,
			flt(batch.average_length) or flt(entry.get("length")),
			flt(batch.section_weight) or flt(entry.get("section_weight")),
		)
		# Within a gram: rounding of a part of a batch put in at section weight
		# (before team feedback 12); keep the share as it was.
		if target is None or abs(target - abs(flt(entry.qty))) <= UNIT + 1e-9:
			continue
		holds = batch_weight(row.item_code, warehouse, entry.batch_no) - flt(
			claimed.get((row.item_code, warehouse, entry.batch_no))
		)
		if target > holds + UNIT / 2:
			shortfalls[entry.batch_no] = _ceil_to_grid(target - max(holds, 0))
		entry.qty = -target
		changed = True

	if not changed:
		return None
	total = flt(sum(abs(flt(e.qty)) for e in bundle.entries), PRECISION)
	bundle.total_qty = -total
	bundle.flags.ignore_validate = True
	bundle.flags.ignore_links = True
	bundle.save(ignore_permissions=True)

	row.qty = total
	row.stock_qty = total * flt(row.conversion_factor or 1)
	setattr(row, BILLED_ATTR, True)
	setattr(row, SHORTFALL_ATTR, shortfalls or None)
	return shortfalls or None


def top_up_section_weight_rows(doc):
	"""Before submit, after the note's own Deliver-as-Qty reconciliation: the
	note's Total Invoice Qty / Total as per Invoice Qty follow the billed Qty,
	and one Stock Reconciliation 10 s before the note tops up the short
	batches. Returns its name, or None."""
	from madhav.doc_events.delivery_note import (
		_release_shortfall_batch_reservations,
		set_invoice_qty_totals,
	)
	from madhav.doc_events.leftover_weight import batch_weight

	if any(getattr(row, BILLED_ATTR, False) for row in doc.items):
		# Set in validate from the reserved weight; the team bills from them.
		set_invoice_qty_totals(doc)

	short = [(row, getattr(row, SHORTFALL_ATTR, None)) for row in doc.items]
	short = [(row, s) for row, s in short if s]
	if not short:
		return None

	# The note's own time at this Submit (ERPNext sets it afresh when the
	# posting time isn't fixed), not the last saved draft's.
	posting_date = doc.posting_date or frappe.db.get_value("Delivery Note", doc.name, "posting_date")
	posting_time = doc.posting_time or frappe.db.get_value("Delivery Note", doc.name, "posting_time") or nowtime()
	before = add_to_date(get_datetime(f"{posting_date} {posting_time}"), seconds=-10)

	sr = frappe.new_doc("Stock Reconciliation")
	sr.purpose = "Stock Reconciliation"
	sr.company = doc.company
	sr.set_posting_time = 1
	sr.posting_date = before.date()
	sr.posting_time = before.strftime("%H:%M:%S")
	for field in ("cost_center", "branch"):
		if sr.meta.has_field(field) and doc.meta.has_field(field):
			sr.set(field, doc.get(field))

	for row, shortfalls in short:
		warehouse = row.warehouse or frappe.db.get_value(
			"Serial and Batch Bundle", row.serial_and_batch_bundle, "warehouse"
		)
		pieces = {
			e.batch_no: cint(e.pieces)
			for e in frappe.get_all(
				"Serial and Batch Entry",
				filters={"parent": row.serial_and_batch_bundle, "parenttype": "Serial and Batch Bundle"},
				fields=["batch_no", "pieces"],
			)
		}
		for batch_no, difference in shortfalls.items():
			batch = frappe.db.get_value(
				"Batch", batch_no, ["average_length", "section_weight"], as_dict=True
			) or frappe._dict()
			holds = batch_weight(row.item_code, warehouse, batch_no)
			sr.append("items", {
				"item_code": row.item_code,
				"warehouse": warehouse,
				"use_serial_batch_fields": 1,
				"batch_no": batch_no,
				# Madhav's validate sets qty = current qty + difference_qty.
				"qty": flt(holds + difference, PRECISION),
				"difference_qty": difference,
				"reconcile_all_serial_batch": 0,
				"delivery_note_qty": flt(row.qty),
				"valuation_rate": flt(row.incoming_rate) or flt(row.rate) or 1,
				"current_rate": flt(row.incoming_rate),
				"pieces": pieces.get(batch_no, 0),
				"length": flt(batch.average_length),
				"average_length": flt(batch.average_length),
				"section_weight": flt(batch.section_weight),
				"delivery_note_ref": doc.name,
				"serial_and_batch_bundle": None,
			})

	sr.flags.ignore_permissions = True
	sr.insert(ignore_permissions=True)
	# Same valuation as the Deliver-as-Qty top-up: the batch's value is kept and
	# spread over the topped-up weight.
	for item in sr.items:
		if flt(item.qty) and flt(item.current_qty) and flt(item.current_valuation_rate):
			item.valuation_rate = flt(item.current_qty) * flt(item.current_valuation_rate) / flt(item.qty)
		elif flt(item.qty) and not flt(item.valuation_rate):
			item.valuation_rate = (
				flt(item.current_valuation_rate)
				or flt(frappe.get_cached_value("Item", item.item_code, "valuation_rate"))
				or 1
			)
		item.amount = flt(item.qty) * flt(item.valuation_rate)
	sr.save(ignore_permissions=True)

	# The batch's own reservation (the bars this note ships) blocks the
	# reconciliation; release it as the Deliver-as-Qty top-up does (snapshot on
	# the note, restored when the note is cancelled).
	_release_shortfall_batch_reservations(doc, sr.items)
	sr.submit()

	frappe.msgprint(
		_("Billed at section weight; batches short of it were topped up by {0}: {1}").format(
			frappe.get_desk_link("Stock Reconciliation", sr.name),
			", ".join(f"{i.batch_no} +{flt(i.difference_qty, 3)} t" for i in sr.items),
		),
		indicator="blue",
		alert=True,
	)
	return sr.name
