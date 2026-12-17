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

Correct after QC (MAD-208, Harsh 15 Dec 2026). Team: "If any delivery note is
created or any QC is done then it does not allow to modify the entry." Most
production goes to Quality Inspection RD first; a Stock Transfer out of it
(QC) moves the batch on and reserves it for the order line. Correct now takes
that QC step back too (``correction_plan``):

- a Stock Transfer that moves one of the order's batches out of the QC
  warehouse the order made it into is cancelled, with the reservations it
  made (its own cancel does that), so the batch is back in Quality
  Inspection; the corrected batch goes through QC again;
- the order's batches are taken off draft Delivery Notes (the rows are
  removed; the notes are named to the user);
- still refused, naming the document: a submitted Delivery Note or any other
  later entry, a reservation that is not the QC transfer's, a QC transfer
  that also moves batches this order did not make, a draft note that would
  be left with no rows, any other draft entry.

The confirm step lists what will be cancelled or changed; everything runs in
one request, so if any step fails nothing is cancelled or changed. A plain
Cancel does not take QC back: it is refused as before.
"""

import json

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
		"""select distinct sre.name, sre.voucher_no, sre.from_voucher_type, sre.from_voucher_no
		from `tabStock Reservation Entry` sre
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


def _rolled_back_reasons(doc):
	"""MAD-208 (team feedback 17): rows taken back by Roll back rows. Correct and
	Cancel would have to cancel their production entries, which the roll back
	entry has already taken out."""
	from madhav.madhav.doctype.finish_work_order.roll_back import rolled_back_rows

	rolled = rolled_back_rows(doc)
	reasons = [
		_("Row {0} was rolled back by Stock Entry {1}: cancel {1} first, or roll back the other rows as well.").format(
			row.idx, rolled[row.name])
		for row in doc.get("pending_work_orders") or [] if row.name in rolled
	]
	return rolled, reasons


def correction_blockers(doc):
	"""Reasons the order's production can't be taken back (empty when it can)."""
	rolled, reasons = _rolled_back_reasons(doc)
	for row, item_code, warehouse, batch_no, se in produced_batches(doc):
		if row.name in rolled:
			continue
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


# ----------------------------------------------------------------------
# Correct after QC (MAD-208, Harsh 15 Dec 2026)
# ----------------------------------------------------------------------

QC_TRANSFER = "Stock Transfer"
NOTE = "Delivery Note"


def _qc_transfer_of(stock_entry):
	"""The submitted Stock Transfer whose Material Transfer is ``stock_entry``."""
	name = frappe.db.get_value(QC_TRANSFER, {"stock_entry": stock_entry, "docstatus": 1}, "name")
	if not name and frappe.get_meta("Stock Entry").has_field("stock_transfer"):
		st = frappe.db.get_value("Stock Entry", stock_entry, "stock_transfer")
		if st and cint(frappe.db.get_value(QC_TRANSFER, st, "docstatus")) == 1:
			name = st
	return name


def _transfer_rows(st):
	header = frappe.db.get_value(QC_TRANSFER, st, ["source_warehouse", "target_warehouse"], as_dict=True)
	rows = frappe.get_all(
		"Stock Transfer Item",
		filters={"parent": st, "parenttype": QC_TRANSFER},
		fields=["idx", "batch", "item_code", "qty", "source_warehouse", "target_warehouse"],
		order_by="idx",
	)
	for r in rows:
		r.source_warehouse = r.source_warehouse or header.source_warehouse
		r.target_warehouse = r.target_warehouse or header.target_warehouse
	return rows


def _bundle_batches(bundle):
	return set(frappe.get_all("Serial and Batch Entry", filters={"parent": bundle}, pluck="batch_no")) - {None, ""}


def _draft_note_rows(batch_no):
	"""[(note, row name or None, bundle or None)] of draft Delivery Notes that
	take the batch: by the row's bundle, a leftover bundle of the note, or the
	row's batch field."""
	out = frappe.db.sql(
		"""select distinct sbb.voucher_no note, sbb.voucher_detail_no row_name, sbb.name bundle
		from `tabSerial and Batch Bundle` sbb
		inner join `tabSerial and Batch Entry` sbe on sbe.parent = sbb.name
		inner join `tabDelivery Note` dn on dn.name = sbb.voucher_no and dn.docstatus = 0
		where sbe.batch_no = %(b)s and sbb.docstatus = 0 and sbb.voucher_type = 'Delivery Note'
			and sbb.is_cancelled = 0""",
		{"b": batch_no},
		as_dict=True,
	)
	out += frappe.db.sql(
		"""select dni.parent note, dni.name row_name, null bundle from `tabDelivery Note Item` dni
		inner join `tabDelivery Note` dn on dn.name = dni.parent and dn.docstatus = 0
		where dni.batch_no = %(b)s""",
		{"b": batch_no},
		as_dict=True,
	)
	return out


def correction_plan(doc):
	"""What Correct has to take back before it cancels the order.

	Returns ``{"blockers": [...], "qc_transfers": [...], "draft_notes": [...],
	"leftover_bundles": [...]}``: blockers stop the correction; otherwise the
	QC transfers are cancelled (with their reservations) and the rows are
	removed from the draft notes."""
	from madhav.madhav.utils.qc_line import is_qc_warehouse

	rolled, blockers = _rolled_back_reasons(doc)
	made = [m for m in produced_batches(doc) if m[0].name not in rolled]
	ours = {m[3] for m in made}
	transfers = {}  # name -> {"batches": set()}
	refused_transfers = set()

	# 1. Later movements: only a QC transfer out of the QC warehouse is taken back.
	for row, item_code, warehouse, batch_no, se in made:
		qc_wh = warehouse if is_qc_warehouse(warehouse) else None
		for m in _later_movements(batch_no, se):
			st = qc_wh and m.voucher_type == "Stock Entry" and _qc_transfer_of(m.voucher_no)
			if st:
				rows = [r for r in _transfer_rows(st) if r.batch == batch_no]
				if rows and all(r.source_warehouse == qc_wh for r in rows):
					transfers.setdefault(st, {"batches": set()})["batches"].add(batch_no)
					continue
			if st:
				blockers.append(_("Row {0}: batch {1} has moved on: Stock Transfer {2} ({3} {4}), not out of {5}.").format(
					row.idx, batch_no, st, _(m.voucher_type), m.voucher_no, qc_wh))
				continue
			blockers.append(_("Row {0}: batch {1} has moved on: {2} {3}.").format(
				row.idx, batch_no, _(m.voucher_type), m.voucher_no))

	# 2. A QC transfer that also moves other batches is not cancelled.
	plan_transfers = []
	for st in sorted(transfers, key=lambda n: frappe.db.get_value(QC_TRANSFER, n, "creation"), reverse=True):
		rows = _transfer_rows(st)
		others = sorted({r.batch or _("(no batch)") for r in rows if r.batch not in ours})
		if others:
			refused_transfers.add(st)
			blockers.append(_(
				"Stock Transfer {0} (QC) also moves batch {1}, which this order did not make. "
				"Correct does not cancel other batches' QC: cancel or change {0} yourself first."
			).format(st, ", ".join(others)))
			continue
		plan_transfers.append({
			"name": st,
			"stock_entry": frappe.db.get_value(QC_TRANSFER, st, "stock_entry"),
			"batches": sorted(transfers[st]["batches"]),
			"targets": sorted({r.target_warehouse for r in rows if r.target_warehouse}),
			"reservations": frappe.get_all(
				"Stock Reservation Entry",
				filters={"from_voucher_type": QC_TRANSFER, "from_voucher_no": st, "docstatus": 1},
				pluck="name", order_by="name",
			),
		})
	taken_back = {t["name"] for t in plan_transfers}

	# 3. Reservations: only those the QC transfers made go with them.
	for row, item_code, warehouse, batch_no, se in made:
		for r in _other_reservations(batch_no, doc):
			if r.from_voucher_type == QC_TRANSFER and (r.from_voucher_no in taken_back or r.from_voucher_no in refused_transfers):
				continue
			blockers.append(_("Row {0}: batch {1} is reserved to Sales Order {2} by {3}.").format(
				row.idx, batch_no, r.voucher_no, r.name))

	# 4. Drafts: the batch's rows come off draft Delivery Notes; other drafts stop it.
	notes, leftover = {}, set()
	for row, item_code, warehouse, batch_no, se in made:
		for r in _draft_entries(batch_no):
			if r.voucher_type != NOTE:
				blockers.append(_("Row {0}: batch {1} is on draft {2} {3}.").format(
					row.idx, batch_no, _(r.voucher_type), r.voucher_no))
		for r in _draft_note_rows(batch_no):
			note = notes.setdefault(r.note, {})
			item = frappe.db.get_value(
				"Delivery Note Item", {"name": r.row_name, "parent": r.note},
				["name", "idx", "item_code", "batch_no", "serial_and_batch_bundle"], as_dict=True,
			) if r.row_name else None
			if r.bundle and (not item or item.serial_and_batch_bundle != r.bundle):
				if r.row_name and frappe.db.exists("Packed Item", {"name": r.row_name, "parent": r.note}):
					blockers.append(_("Row {0}: batch {1} is on a packed item of draft Delivery Note {2}.").format(
						row.idx, batch_no, r.note))
				else:
					leftover.add(r.bundle)  # a bundle no row of the note uses any more
				continue
			if not item:
				continue
			batches = _bundle_batches(item.serial_and_batch_bundle) if item.serial_and_batch_bundle else set()
			if item.batch_no:
				batches.add(item.batch_no)
			if batches - ours:
				blockers.append(_(
					"Draft Delivery Note {0} row #{1} takes batch {2} together with batch {3}, which this order did not make: "
					"change that row first."
				).format(r.note, item.idx, batch_no, ", ".join(sorted(batches - ours))))
				continue
			note[item.name] = {"row": item.name, "idx": item.idx, "item_code": item.item_code,
				"batches": sorted(batches), "bundle": item.serial_and_batch_bundle}
	plan_notes = []
	for name in sorted(notes):
		rows = sorted(notes[name].values(), key=lambda x: x["idx"])
		if not rows:
			continue
		if len(rows) >= frappe.db.count("Delivery Note Item", {"parent": name, "parenttype": NOTE}):
			blockers.append(_(
				"Draft Delivery Note {0} has only this order's batches; Correct would leave it with no rows. "
				"Delete the draft, or add its other rows, first."
			).format(name))
			continue
		plan_notes.append({"name": name, "rows": rows})

	return frappe._dict(
		blockers=list(dict.fromkeys(blockers)),
		qc_transfers=plan_transfers,
		draft_notes=plan_notes,
		leftover_bundles=sorted(leftover),
	)


def plan_signature(plan):
	"""What the user confirmed: the documents Correct cancels or changes."""
	return sorted(
		[f"{QC_TRANSFER}:{t['name']}" for t in plan.qc_transfers]
		+ [f"{NOTE}:{n['name']}:{r['row']}" for n in plan.draft_notes for r in n["rows"]]
	)


def plan_summary(plan):
	"""Lines for the user: what Correct cancels or changes."""
	lines = []
	for t in plan.qc_transfers:
		res = ""
		if t["reservations"]:
			res = (_(", and its reservation {0}") if len(t["reservations"]) == 1
				else _(", and its reservations {0}")).format(", ".join(t["reservations"]))
		lines.append(_("Cancel QC Stock Transfer {0} (batch {1} back to Quality Inspection{2})").format(
			t["name"], ", ".join(t["batches"]), res))
	for n in plan.draft_notes:
		lines.append(_("Draft Delivery Note {0}: remove {1}").format(
			n["name"], ", ".join(_("row #{0} {1} (batch {2})").format(r["idx"], r["item_code"], ", ".join(r["batches"]))
				for r in n["rows"])))
	return lines


def take_back(doc, plan):
	"""Change the draft notes, then cancel the QC transfers (newest first)."""
	for n in plan.draft_notes:
		note = frappe.get_doc(NOTE, n["name"])
		gone = {r["row"] for r in n["rows"]}
		note.set("items", [d for d in note.items if d.name not in gone])
		for i, d in enumerate(note.items, 1):
			d.idx = i
		note.flags.ignore_permissions = True
		note.save()
		for r in n["rows"]:
			if r["bundle"] and cint(frappe.db.get_value("Serial and Batch Bundle", r["bundle"], "docstatus")) == 0:
				frappe.delete_doc("Serial and Batch Bundle", r["bundle"], ignore_permissions=True, force=True)
		note.add_comment("Info", _("Correction of {0}: removed {1}.").format(
			doc.name, ", ".join(_("row #{0} {1} (batch {2})").format(r["idx"], r["item_code"], ", ".join(r["batches"]))
				for r in n["rows"])))
	for bundle in plan.leftover_bundles:
		if cint(frappe.db.get_value("Serial and Batch Bundle", bundle, "docstatus")) == 0:
			frappe.delete_doc("Serial and Batch Bundle", bundle, ignore_permissions=True, force=True)
	for t in plan.qc_transfers:
		st = frappe.get_doc(QC_TRANSFER, t["name"])
		st.flags.ignore_permissions = True
		st.cancel()
		st.add_comment("Info", _("Cancelled by the correction of {0}.").format(doc.name))


def check_correction_window(doc, now=None):
	"""Throw when the order's 72 hours are over."""
	hours = hours_since_submit(doc, now=now)
	if hours is not None and hours > CORRECTION_HOURS + 1e-9:
		at = submitted_at(doc)
		frappe.throw(
			_("{0} was submitted on {1}, {2} hours ago. A Finish Work Order can be corrected or cancelled only within {3} hours of its submit.").format(
				doc.name, frappe.format(at, {"fieldtype": "Datetime"}), cint(hours), CORRECTION_HOURS),
			title=_("Correction time over"),
		)


def check_correction_allowed(doc, now=None):
	"""Throw when the order can no longer be corrected or cancelled."""
	if doc.flags.ignore_correction_window:
		return
	check_correction_window(doc, now=now)
	reasons = correction_blockers(doc)
	if reasons and not correction_plan(doc).blockers:
		# Only the QC step (or a draft Delivery Note) holds the batches: Correct takes those back
		# first, plain Cancel does not (MAD-208 wording, 15 Dec 2026).
		frappe.throw(
			_("{0} can't be cancelled directly, because its batches have gone on:").format(doc.name)
			+ "<br>" + "<br>".join(reasons)
			+ "<br>" + _("Use <b>Correct</b> instead: it takes back the QC step first, then cancels it and opens a copy to fix."),
			title=_("Use Correct"),
		)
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
def get_correction_plan(name):
	"""For the confirm step: what Correct will cancel or change, or why it can't."""
	doc = frappe.get_doc(DOCTYPE, name)
	if doc.docstatus != 1:
		frappe.throw(_("Only a submitted Finish Work Order can be corrected."))
	if not frappe.has_permission(DOCTYPE, "submit", doc):
		frappe.throw(_("You are not allowed to correct {0}.").format(name), frappe.PermissionError)
	check_correction_window(doc)
	plan = correction_plan(doc)
	return {
		"blockers": plan.blockers,
		"changes": plan_summary(plan),
		"signature": plan_signature(plan),
	}


def _throw_blockers(doc, blockers):
	frappe.throw(
		_("{0} can't be corrected because the stock it made has been used:").format(doc.name)
		+ "<br>" + "<br>".join(blockers)
		+ "<br>" + _("Cancel or change those first."),
		title=_("Production already used"),
	)


@frappe.whitelist()
def correct_finish_work_order(name, confirmed=None):
	"""Cancel the submitted order and return the name of its amended draft.

	Takes back the QC step first (``correction_plan``). ``confirmed`` is the
	plan signature the user saw in the confirm step: if the plan has changed
	since, nothing is done. Everything runs in this one request."""
	doc = frappe.get_doc(DOCTYPE, name)
	if doc.docstatus != 1:
		frappe.throw(_("Only a submitted Finish Work Order can be corrected."))
	if not frappe.has_permission(DOCTYPE, "submit", doc):
		frappe.throw(_("You are not allowed to correct {0}.").format(name), frappe.PermissionError)
	if not doc.flags.ignore_correction_window:
		check_correction_window(doc)

	plan = correction_plan(doc)
	if plan.blockers:
		_throw_blockers(doc, plan.blockers)
	if confirmed is not None:
		if isinstance(confirmed, str):
			confirmed = json.loads(confirmed)
		if sorted(confirmed) != plan_signature(plan):
			frappe.throw(
				_("{0}: what Correct has to cancel or change is different from when you opened it. Click Correct again.").format(name),
				title=_("Changed since"),
			)
	changes = plan_summary(plan)
	take_back(doc, plan)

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
	doc.add_comment("Info", _("Correction: amended as {0}.").format(new.name)
		+ ("<br>" + "<br>".join(changes) if changes else ""))
	if changes:
		frappe.msgprint(
			"<br>".join(changes) + "<br>" + _("The corrected batch goes to Quality Inspection again.")
			if plan.qc_transfers else "<br>".join(changes),
			title=_("Correct: also done"),
			indicator="blue",
		)
	return new.name
