"""Roll back rows of a submitted Finish Work Order (MAD-208, team feedback 17).

Team (17 Dec 2026), after Correct refused PEN-WO-00728 because one row's
batch had been delivered: "major problem is that if Finish work order is used
even of any single line item then it does not allow to correct the Finish
work order. so alternatively we can plan to roll back the production entry to
reduce the production of FG, Scrap and to reduce consumption of RM connected
with this Finish work order." (16 Dec: "correction up to the undelivered qty
would be better.") Harsh, 18 Dec: "We should go with what they are saying."

**Roll back rows** (button on a submitted Finish Work Order, within the same
72 hours as Correct) lists every row: the rows whose batch is untouched can be
ticked; the others show why not. For each ticked row it posts one ERPNext
**Disassemble** Stock Entry against the row's own Manufacture entry (ERPNext's
standard reversal of a manufacture, ``source_stock_entry``):

- the row's finished batch goes out of the warehouse it is in now (Quality
  Inspection, Finished Goods RD after QC, Rework, Restraight ...), at its own
  batch value, which is the value the production put in;
- the scrap / by-products that entry made go out of their warehouses;
- the raw material that entry consumed comes back: same batches, same source
  warehouses. It comes back at the value of what goes out, so the entry is
  balanced and nothing posts to profit and loss (all these warehouses post
  to Stock In Hand; the entry makes no GL entry). Scrap is not batch-wise:
  it goes out at the rate its production put it in (team feedback 18, 18 Dec:
  "the stock value recorded at the time of the rollback does not match the
  original"), so the raw material comes back at its own value too. Only if
  that scrap has been used since (no stock left at that rate) does it go out
  at its FIFO stock rate, and the raw material takes the difference;
- before that, the reservations of the batch are cancelled: the Finish Work
  Order's own, and the QC Stock Transfer's (a QC transfer often carries other
  batches, such as the delivered one in the team's case, so the transfer
  itself stays; only its reservation of this batch goes). Other reservations
  (Reservation Tool, Party Transfer ...) stop the roll back, as for Correct;
- the Work Order's produced qty, pieces and pending figures, and the order
  line's produced qty, go back as a cancel of the row does, so the Work
  Order is pending again and Fetch Pending Work Orders offers it for a new
  Finish Work Order with the right figures. An unplanned row's own Work Order
  is closed instead (a new unplanned row makes a new one).

The row shows "Rolled back by" (the Disassemble entry). It can't be rolled
back twice, Correct and Cancel refuse the order while a row is rolled back,
and the PO Sheet leaves the row out. Cancelling the Disassemble entry puts
everything back: the batch where it was, the raw material and scrap, the
reservations (made again from what was cancelled) and the Work Order figures.
It can be cancelled while the raw material it gave back is still there (once
a new Finish Work Order has used it, it can't).
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt

DOCTYPE = "Finish Work Order"
ROW_DOCTYPE = "Pending Work Orders"
DISASSEMBLE = "Disassemble"
QTY_EPSILON = 0.0005
# Stock Entry Long Text field that already keeps the reservations a Repack
# released ("Unreserve and use"); a roll back keeps its own log there.
LOG_FIELD = "custom_repack_released_reservations"


# ----------------------------------------------------------------------
# Lookups
# ----------------------------------------------------------------------


def fwo_row_of_production(stock_entry):
	"""(Finish Work Order, row) whose Manufacture entry is ``stock_entry``, or None."""
	if not stock_entry:
		return None
	r = frappe.db.sql(
		"""select pwo.parent, pwo.name from `tabPending Work Orders` pwo
		inner join `tabFinish Work Order` fwo on fwo.name = pwo.parent
		where pwo.stock_entry_reference = %s and pwo.parenttype = 'Finish Work Order'
			and fwo.docstatus = 1
		limit 1""",
		stock_entry,
	)
	return (r[0][0], r[0][1]) if r else None


def roll_back_entries(stock_entries):
	"""{Manufacture entry: submitted Disassemble entry that rolled it back}."""
	stock_entries = sorted({s for s in stock_entries or () if s})
	if not stock_entries:
		return {}
	return {
		r.source_stock_entry: r.name
		for r in frappe.get_all(
			"Stock Entry",
			filters={"purpose": DISASSEMBLE, "docstatus": 1, "source_stock_entry": ["in", stock_entries]},
			fields=["name", "source_stock_entry"],
			order_by="creation asc",
		)
	}


def roll_back_entry_of(stock_entry):
	return roll_back_entries([stock_entry]).get(stock_entry)


def rolled_back_rows(doc):
	"""{row name: Disassemble entry} of the order's rolled-back rows."""
	rows = doc.get("pending_work_orders") or []
	entries = roll_back_entries([r.get("stock_entry_reference") for r in rows])
	return {r.name: entries[r.stock_entry_reference] for r in rows if r.get("stock_entry_reference") in entries}


def rolled_back_qty_of_work_order(work_order):
	"""Finished qty that roll backs took off the Work Order's Manufacture entries."""
	if not work_order:
		return 0.0
	return flt(
		frappe.db.sql(
			"""select sum(sed.transfer_qty) from `tabStock Entry` d
			inner join `tabStock Entry Detail` sed on sed.parent = d.name and sed.is_finished_item = 1
			inner join `tabStock Entry` m on m.name = d.source_stock_entry
			where d.docstatus = 1 and d.purpose = 'Disassemble' and ifnull(d.work_order, '') = ''
				and m.docstatus = 1 and m.purpose = 'Manufacture' and m.work_order = %s""",
			work_order,
		)[0][0]
	)


def is_roll_back(se):
	"""A Disassemble entry against a Finish Work Order's Manufacture entry."""
	return (
		se.get("purpose") == DISASSEMBLE
		and bool(se.get("source_stock_entry"))
		and bool(fwo_row_of_production(se.source_stock_entry))
	)


def _finished_row(stock_entry):
	rows = frappe.get_all(
		"Stock Entry Detail",
		filters={"parent": stock_entry, "is_finished_item": 1},
		fields=["name", "item_code", "t_warehouse", "transfer_qty", "qty", "pieces", "batch_no",
			"serial_and_batch_bundle"],
		order_by="idx asc",
	)
	return rows[0] if rows else None


def _batches_of(detail):
	batches = {detail.batch_no} if detail.batch_no else set()
	if detail.serial_and_batch_bundle:
		batches |= set(frappe.get_all(
			"Serial and Batch Entry", filters={"parent": detail.serial_and_batch_bundle}, pluck="batch_no"))
	return sorted(b for b in batches if b)


def _batch_balance(item_code, batch_no):
	from madhav.madhav.report.po_sheet.bulk import batch_warehouse_balances

	return batch_warehouse_balances([batch_no]).get((item_code, batch_no), {})


def _batch_reservations(batch_no):
	return frappe.db.sql(
		"""select sre.name, sre.voucher_no, sre.from_voucher_type, sre.from_voucher_no,
			sre.from_voucher_detail_no, sre.warehouse,
			(select count(distinct x.batch_no) from `tabSerial and Batch Entry` x where x.parent = sre.name) batches
		from `tabStock Reservation Entry` sre
		where sre.docstatus = 1 and sre.status not in ('Cancelled', 'Delivered')
			and exists (select 1 from `tabSerial and Batch Entry` sbe
				where sbe.parent = sre.name and sbe.batch_no = %s)
		order by sre.name""",
		batch_no,
		as_dict=True,
	)


# ----------------------------------------------------------------------
# Which rows can be rolled back
# ----------------------------------------------------------------------


def row_plan(doc, row, rolled=None):
	"""What rolling back ``row`` takes, or why it can't be rolled back."""
	from madhav.madhav.doctype.finish_work_order.correction import (
		_draft_entries,
		_later_movements,
		_qc_transfer_of,
	)

	rolled = rolled if rolled is not None else rolled_back_rows(doc)
	out = frappe._dict(
		row=row.name, idx=row.idx, item_code=row.item, item_name=row.item_name,
		qty=flt(row.ready_qty), pieces=cint(flt(row.ready_pieces)), stock_entry=row.stock_entry_reference,
		batch=None, warehouse=None, reasons=[], reservations=[], transfers=[], notes=[],
	)
	se = row.get("stock_entry_reference")
	if not se or cint(frappe.db.get_value("Stock Entry", se, "docstatus")) != 1:
		out.reasons.append(_("Row {0}: it has no production entry.").format(row.idx))
		return out
	if row.name in rolled:
		out.reasons.append(_("Row {0}: already rolled back by Stock Entry {1}.").format(row.idx, rolled[row.name]))
		return out
	fg = _finished_row(se)
	batches = _batches_of(fg) if fg else []
	if not fg or len(batches) != 1:
		out.reasons.append(_("Row {0}: its production entry {1} has no single finished batch.").format(row.idx, se))
		return out
	batch = batches[0]
	out.update(batch=batch, qty=flt(fg.transfer_qty), pieces=cint(flt(fg.pieces)), item_code=fg.item_code)

	# Only Material Transfers (QC Stock Transfers, moves between own warehouses)
	# may have moved the batch since: they keep it whole and at its value.
	for m in _later_movements(batch, se):
		purpose = frappe.db.get_value(m.voucher_type, m.voucher_no, "purpose") if m.voucher_type == "Stock Entry" else None
		if purpose == "Material Transfer":
			st = _qc_transfer_of(m.voucher_no)
			out.transfers.append(st or m.voucher_no)
			continue
		out.reasons.append(_("Row {0}: batch {1} has moved on: {2} {3}.").format(
			row.idx, batch, _(m.voucher_type), m.voucher_no))
	if out.reasons:
		return out

	balance = _batch_balance(fg.item_code, batch)
	where = [w for w, q in balance.items() if flt(q) > QTY_EPSILON]
	total = sum(flt(q) for q in balance.values())
	if len(where) != 1 or abs(total - flt(fg.transfer_qty)) > QTY_EPSILON:
		out.reasons.append(_("Row {0}: batch {1} is not whole in one warehouse ({2}).").format(
			row.idx, batch, ", ".join(f"{w}: {flt(q, 3)}" for w, q in balance.items()) or _("no stock")))
		return out
	out.warehouse = where[0]

	for r in _batch_reservations(batch):
		ours = cint(r.batches) == 1 and (
			(r.from_voucher_type == DOCTYPE and r.from_voucher_no == doc.name and r.from_voucher_detail_no == row.name)
			or r.from_voucher_type == "Stock Transfer"
		)
		if ours:
			out.reservations.append(frappe._dict(name=r.name, sales_order=r.voucher_no))
		else:
			out.reasons.append(_("Row {0}: batch {1} is reserved to Sales Order {2} by {3}.").format(
				row.idx, batch, r.voucher_no, r.name))
	for r in _draft_entries(batch):
		out.reasons.append(_("Row {0}: batch {1} is on draft {2} {3}.").format(
			row.idx, batch, _(r.voucher_type), r.voucher_no))

	wo = row.get("work_order")
	if not wo or cint(frappe.db.get_value("Work Order", wo, "docstatus")) != 1:
		out.reasons.append(_("Row {0}: its Work Order {1} is not submitted.").format(row.idx, wo or "-"))
	elif not cint(row.make_it_unplanned) and frappe.db.get_value("Work Order", wo, "status") in ("Closed", "Stopped"):
		out.notes.append(_("Work Order {0} is {1}: Fetch Pending Work Orders won't offer it again.").format(
			wo, frappe.db.get_value("Work Order", wo, "status")))
	return out


def roll_back_plan(doc):
	rolled = rolled_back_rows(doc)
	return [row_plan(doc, row, rolled) for row in doc.pending_work_orders]


def _effects(p):
	lines = [_("{0} t, {1} pcs of batch {2} go out of {3}").format(flt(p.qty, 3), p.pieces, p.batch, p.warehouse)]
	for r in p.reservations:
		lines.append(_("reservation {0} (Sales Order {1}) is cancelled").format(r.name, r.sales_order))
	for d in frappe.get_all(
		"Stock Entry Detail", filters={"parent": p.stock_entry, "is_finished_item": 0},
		fields=["item_code", "s_warehouse", "t_warehouse", "transfer_qty"], order_by="idx asc",
	):
		if d.s_warehouse:
			lines.append(_("raw material {0}: {1} t back to {2}").format(d.item_code, flt(d.transfer_qty, 3), d.s_warehouse))
		else:
			lines.append(_("scrap {0}: {1} t out of {2}").format(d.item_code, flt(d.transfer_qty, 3), d.t_warehouse))
	return lines + list(p.notes)


def plan_signature(plans):
	return sorted(
		f"{p.row}:{p.batch}:{p.warehouse}:{','.join(sorted(r.name for r in p.reservations))}"
		for p in plans if not p.reasons
	)


def _check_access(doc):
	from madhav.madhav.doctype.finish_work_order.correction import check_correction_window

	if doc.docstatus != 1:
		frappe.throw(_("Only a submitted Finish Work Order can be rolled back."))
	if not frappe.has_permission(DOCTYPE, "submit", doc):
		frappe.throw(_("You are not allowed to roll back {0}.").format(doc.name), frappe.PermissionError)
	if not doc.flags.ignore_correction_window:
		check_correction_window(doc)


@frappe.whitelist()
def get_roll_back_plan(name):
	"""For the dialog: every row, with what rolling it back does or why it can't."""
	doc = frappe.get_doc(DOCTYPE, name)
	_check_access(doc)
	plans = roll_back_plan(doc)
	return {
		"rows": [
			{
				"row": p.row, "idx": p.idx, "item_code": p.item_code, "item_name": p.item_name,
				"batch": p.batch, "warehouse": p.warehouse, "qty": p.qty, "pieces": p.pieces,
				"allowed": not p.reasons, "reasons": p.reasons,
				"effects": _effects(p) if not p.reasons else [],
			}
			for p in plans
		],
		"signature": plan_signature(plans),
	}


# ----------------------------------------------------------------------
# Rolling back
# ----------------------------------------------------------------------


@frappe.whitelist()
def roll_back_rows(name, rows, confirmed=None):
	"""Roll back the chosen rows; returns the Disassemble entries made.

	``confirmed`` is the plan signature the dialog showed: if the rows' state
	has changed since, nothing is done. Everything runs in this one request."""
	doc = frappe.get_doc(DOCTYPE, name)
	_check_access(doc)
	if isinstance(rows, str):
		rows = json.loads(rows)
	rows = [r for r in (rows or []) if r]
	if not rows:
		frappe.throw(_("Tick the rows to roll back."))

	plans = {p.row: p for p in roll_back_plan(doc)}
	unknown = [r for r in rows if r not in plans]
	if unknown:
		frappe.throw(_("{0} has no row {1}.").format(name, ", ".join(unknown)))
	refused = [reason for r in rows for reason in plans[r].reasons]
	if refused:
		frappe.throw(
			_("These rows of {0} can't be rolled back:").format(name) + "<br>" + "<br>".join(refused),
			title=_("Can't roll back"),
		)
	if confirmed is not None:
		if isinstance(confirmed, str):
			confirmed = json.loads(confirmed)
		if sorted(confirmed) != plan_signature(plans.values()):
			frappe.throw(
				_("{0}: the rows have changed since you opened Roll back. Click Roll back rows again.").format(name),
				title=_("Changed since"),
			)

	made = []
	for p in sorted((plans[r] for r in rows), key=lambda x: x.idx):
		made.append((p, roll_back_row(doc, p)))

	doc.add_comment("Info", _("Rolled back:") + "<br>" + "<br>".join(
		_("Row #{0} {1} (batch {2}) by Stock Entry {3}").format(p.idx, p.item_code, p.batch, entry)
		for p, entry in made))
	frappe.msgprint(
		"<br>".join(_("Row #{0}: batch {1} rolled back by Stock Entry {2}.").format(p.idx, p.batch, entry)
			for p, entry in made)
		+ "<br>" + _("Make a new Finish Work Order with the right figures: Fetch Pending Work Orders offers these Work Orders again."),
		title=_("Rolled back"),
		indicator="green",
	)
	return [entry for _p, entry in made]


def roll_back_row(doc, p):
	"""Cancel the batch's reservations, then post the Disassemble entry."""
	from madhav.doc_events.delivery_note import _snapshot_sre

	released = []
	for r in p.reservations:
		sre = frappe.get_doc("Stock Reservation Entry", r.name)
		released.append(_snapshot_sre(sre))
		sre.flags.ignore_permissions = True
		sre.cancel()
		sre.add_comment("Info", _("Cancelled by the roll back of {0} row #{1}.").format(doc.name, p.idx))

	source = frappe.get_doc("Stock Entry", p.stock_entry)
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = DISASSEMBLE
	se.purpose = DISASSEMBLE
	se.company = source.company
	se.source_stock_entry = source.name
	# No Work Order on the entry: ERPNext would count it as Disassembled Qty
	# and keep Manufactured Qty. Madhav's Work Order takes it off
	# Manufactured Qty instead (override/work_order.py).
	se.from_bom = 1  # keeps For Quantity (ERPNext clears it without a BOM or Work Order)
	se.bom_no = source.bom_no
	se.fg_completed_qty = p.qty
	se.remarks = _("Roll back of Finish Work Order {0} row #{1} ({2}, batch {3}): production entry {4}.").format(
		doc.name, p.idx, p.item_code, p.batch, source.name)
	# ERPNext's own reversal rows: same items, batches and warehouses as the source.
	se._add_items_for_disassembly_from_stock_entry()
	by_detail = {d.name: d for d in source.items}
	for d in se.items:
		src = by_detail.get(d.ste_detail)
		if src:
			for f in ("cost_center", "branch", "pieces", "average_length", "section_weight", "assorted_length",
					"required_stock_in_pieces", "expense_account"):
				if d.meta.has_field(f) and src.get(f) is not None:
					d.set(f, src.get(f))
		if cint(d.is_finished_item):
			d.s_warehouse = p.warehouse  # where the batch is now
	if se.meta.has_field(LOG_FIELD):
		se.set(LOG_FIELD, json.dumps(
			{"roll_back": {"finish_work_order": doc.name, "row": p.row, "batch": p.batch, "released": released}},
			default=str))
	se.flags.madhav_fwo_roll_back = True
	se.flags.ignore_permissions = True
	se.insert()
	se.flags.madhav_fwo_roll_back = True
	se.submit()
	return se.name


# ----------------------------------------------------------------------
# Values: the entry balances, so nothing goes to profit and loss
# ----------------------------------------------------------------------


def set_roll_back_rates(se):
	"""Stock Entry set_basic_rate, for a roll back: the finished batch goes out
	at the value its production put in (the batch keeps it through transfers;
	ERPNext reads the batch only on submit), and the raw material comes back at
	the value of what goes out (finished batch + scrap at its stock rate)."""
	if not is_roll_back(se):
		return
	values = {
		r.voucher_detail_no: abs(flt(r.value))
		for r in frappe.db.sql(
			"""select voucher_detail_no, sum(stock_value_difference) value from `tabStock Ledger Entry`
			where voucher_type = 'Stock Entry' and voucher_no = %s and is_cancelled = 0
			group by voucher_detail_no""",
			se.source_stock_entry,
			as_dict=True,
		)
	}
	items = se.get("items") or []
	out_rows = [d for d in items if d.s_warehouse and not d.t_warehouse]
	in_rows = [d for d in items if d.t_warehouse and not d.s_warehouse]
	for d in out_rows:
		if not (values.get(d.ste_detail) and flt(d.transfer_qty)):
			continue
		rate = values[d.ste_detail] / flt(d.transfer_qty)
		if not cint(d.is_finished_item):
			rate = _scrap_lot_rate(se, d, rate)
			if rate is None:
				continue  # used since: it goes out at its stock rate (ERPNext's)
		d.basic_rate = rate
		d.basic_amount = flt(flt(d.transfer_qty) * d.basic_rate, d.precision("basic_amount"))
	# In paise, as the stock ledger keeps each row's value.
	total_out = round(sum(round(flt(d.transfer_qty) * flt(d.basic_rate), 2) for d in out_rows), 2)
	in_rows = [d for d in in_rows if flt(d.transfer_qty)]
	weights = [values.get(d.ste_detail) or 0 for d in in_rows]
	if not sum(weights):
		weights = [flt(d.transfer_qty) for d in in_rows]
	total_weight = sum(weights)
	if not total_weight:
		return
	amounts = [round(total_out * w / total_weight, 2) for w in weights]
	if amounts:
		amounts[-1] = round(total_out - sum(amounts[:-1]), 2)  # the last row takes the paise left
	for d, amount in zip(in_rows, amounts):
		d.set_basic_rate_manually = 1
		d.basic_rate = amount / flt(d.transfer_qty)
		d.basic_amount = flt(amount, d.precision("basic_amount"))


def _scrap_lot_rate(se, d, rate):
	"""The rate of the FIFO lot of the row's item, in its warehouse, that its production put in at ``rate``
	and that still holds ``d.transfer_qty``; None if there is none (used since). The lot's own rate, so
	that ERPNext's FIFO takes exactly that lot (it matches lots by rate)."""
	from erpnext.stock.stock_ledger import get_previous_sle

	if d.get("batch_no") or d.get("serial_and_batch_bundle") or not d.s_warehouse or not se.get("posting_date"):
		return None
	previous = get_previous_sle(
		{
			"item_code": d.item_code,
			"warehouse": d.s_warehouse,
			"posting_date": se.posting_date,
			"posting_time": se.posting_time,
		}
	)
	try:
		queue = json.loads((previous or {}).get("stock_queue") or "[]")
	except (TypeError, ValueError):
		return None
	lots = [
		flt(b[1]) for b in queue or []
		if isinstance(b, (list, tuple)) and len(b) == 2
		and abs(flt(b[1]) - flt(rate)) < 0.01 and flt(b[0]) + QTY_EPSILON >= flt(d.transfer_qty)
	]
	return min(lots, key=lambda r: abs(r - flt(rate))) if lots else None


def _scrap_left_at(se, d, rate):
	return _scrap_lot_rate(se, d, rate) is not None


def set_roll_back_outgoing_rates(se, sl_entries):
	"""Stock ledger rows of a roll back: a scrap row goes out at the rate set on
	it (its production's), as a purchase return does, instead of the FIFO rate."""
	if se.docstatus != 1 or not is_roll_back(se):
		return
	rows = {
		d.name: d for d in se.get("items") or []
		if d.s_warehouse and not d.t_warehouse and not cint(d.is_finished_item)
		and not d.get("batch_no") and not d.get("serial_and_batch_bundle") and flt(d.basic_rate) > 0
	}
	for sle in sl_entries:
		d = rows.get(sle.get("voucher_detail_no"))
		if d and flt(sle.get("actual_qty")) < 0:
			sle["outgoing_rate"] = flt(d.basic_rate)


# ----------------------------------------------------------------------
# Stock Entry hooks
# ----------------------------------------------------------------------


def refuse_manual_disassembly(doc, method=None):
	"""before_submit: a Finish Work Order's production is taken back only by
	Roll back rows, which also puts the Work Order and reservations right."""
	if doc.get("purpose") != DISASSEMBLE or doc.flags.get("madhav_fwo_roll_back"):
		return
	owner = fwo_row_of_production(doc.get("source_stock_entry"))
	if owner:
		frappe.throw(
			_("{0} is the production entry of Finish Work Order {1}. Use Roll back rows on {1} instead.").format(
				doc.source_stock_entry, owner[0]),
			title=_("Use Roll back rows"),
		)


def _log(se):
	try:
		return (json.loads(se.get(LOG_FIELD) or "{}") or {}).get("roll_back") or {}
	except (TypeError, ValueError, AttributeError):
		return {}


def _row_of(se):
	owner = fwo_row_of_production(se.source_stock_entry)
	if not owner:
		return None, None
	return owner[0], frappe.get_doc(ROW_DOCTYPE, owner[1])


def after_roll_back_submit(doc, method=None):
	"""on_submit: the Work Order and the order line no longer count the row."""
	if not is_roll_back(doc):
		return
	fwo, row = _row_of(doc)
	fg = _finished_row(doc.source_stock_entry)
	_take_off_work_order(row, flt(fg.transfer_qty) if fg else 0, cint(flt(fg.pieces)) if fg else 0)


def before_roll_back_cancel(doc, method=None):
	"""before_cancel: the raw material it gave back must still be there."""
	if not is_roll_back(doc):
		return
	from erpnext.stock.doctype.batch.batch import get_batch_qty

	used = []
	for d in doc.items:
		if not d.t_warehouse or cint(d.is_finished_item):
			continue
		given = {}
		if d.serial_and_batch_bundle:
			for e in frappe.get_all("Serial and Batch Entry", filters={"parent": d.serial_and_batch_bundle},
					fields=["batch_no", "qty"]):
				given[e.batch_no] = given.get(e.batch_no, 0) + abs(flt(e.qty))
		elif d.batch_no:
			given[d.batch_no] = flt(d.transfer_qty)
		for b, qty in given.items():
			left = flt(get_batch_qty(batch_no=b, warehouse=d.t_warehouse, item_code=d.item_code))
			if left + QTY_EPSILON < qty:
				used.append(_("{0} batch {1}: {2} given back to {3}, {4} left there").format(
					d.item_code, b, flt(qty, 3), d.t_warehouse, flt(left, 3)))
	if used:
		frappe.throw(
			_("{0} can't be cancelled: the raw material it gave back has been used since:").format(doc.name)
			+ "<br>" + "<br>".join(used),
			title=_("Raw material used"),
		)


def after_roll_back_cancel(doc, method=None):
	"""on_cancel: the batch is back; its reservations and the Work Order figures too."""
	if not is_roll_back(doc):
		return
	fwo, row = _row_of(doc)
	fg = _finished_row(doc.source_stock_entry)
	_put_back_on_work_order(row, flt(fg.transfer_qty) if fg else 0, cint(flt(fg.pieces)) if fg else 0)
	from madhav.madhav.utils.repack_batches import _recreate_from_snapshot

	for snap in _log(doc).get("released") or []:
		frappe.db.savepoint("madhav_roll_back_sre")
		try:
			_recreate_from_snapshot(snap, doc, entry_label=_("roll back"))
		except Exception as e:
			frappe.db.rollback(save_point="madhav_roll_back_sre")
			frappe.msgprint(
				_("Reservation {0} for {1} was not made again: {2}").format(
					snap.get("name"), snap.get("voucher_no"), frappe.utils.strip_html(str(e))),
				indicator="orange",
			)
	if fwo:
		frappe.get_doc(DOCTYPE, fwo).add_comment(
			"Info", _("Roll back {0} of row #{1} cancelled: the row's production is back.").format(doc.name, row.idx))


def _recompute_work_order(wo):
	wo.update_work_order_qty()
	wo.reload()


def _take_off_work_order(row, fg_qty, pieces):
	from madhav.madhav.doctype.finish_work_order.finish_work_order import (
		_recount_sales_order_line,
		restored_wo_qty_after_fwo_cancel,
		work_order_pending_qty,
	)

	if not row or not row.work_order or not frappe.db.exists("Work Order", row.work_order):
		return
	wo = frappe.get_doc("Work Order", row.work_order)
	if wo.docstatus != 1:
		return
	_recompute_work_order(wo)  # Manufactured Qty without the rolled-back row
	restored = restored_wo_qty_after_fwo_cancel(wo.qty, wo.produced_qty, row.qty)
	if flt(restored, 3) != flt(wo.qty, 3):
		wo.db_set("qty", restored)
		_recount_sales_order_line(wo.name)
	completed = max(flt(wo.completed_pcs) - pieces, 0)
	wo.db_set("completed_pcs", completed)
	wo.db_set("pending_pcs", max(flt(wo.pieces) - completed, 0))
	wo.db_set("pending_qty", work_order_pending_qty(wo.qty, wo.produced_qty))
	if cint(row.make_it_unplanned):
		# The row's own Work Order made only this row: a new unplanned row makes a new one.
		wo.db_set("status", "Closed")
	else:
		wo.update_status()
	wo.update_planned_qty()


def _put_back_on_work_order(row, fg_qty, pieces):
	from madhav.madhav.doctype.finish_work_order.finish_work_order import (
		ensure_work_order_covers_fg,
		work_order_pending_qty,
	)

	if not row or not row.work_order or not frappe.db.exists("Work Order", row.work_order):
		return
	wo = frappe.get_doc("Work Order", row.work_order)
	if wo.docstatus != 1:
		return
	if cint(row.make_it_unplanned) and wo.status == "Closed":
		wo.db_set("status", wo.get_status("In Process"))
	ensure_work_order_covers_fg(wo.name, fg_qty)  # as on the row's first submit
	wo.reload()
	_recompute_work_order(wo)
	completed = flt(wo.completed_pcs) + pieces
	wo.db_set("completed_pcs", completed)
	wo.db_set("pending_pcs", max(flt(wo.pieces) - completed, 0))
	wo.db_set("pending_qty", work_order_pending_qty(wo.qty, wo.produced_qty))
	wo.update_status()
	wo.update_planned_qty()
