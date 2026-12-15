"""Feedback 12 data clean-up (team answers of 10 Dec 2026), the part the one-off job link_past_invoices uses:
the shared helpers, MAD-203 and MAD-194 (copied from the notes folder tools/golive/fb12/steps.py, where they
were rehearsed on 11-12 Dec).

Each step:
- takes the document numbers of the team's list (fb12_lists.json, built by lists.py);
- re-checks every document against the database when it runs, and skips (with the reason)
  anything that changed since the list was made (live, 9 Dec 02:30);
- is idempotent: run twice, the second run finds everything done and changes nothing;
- returns {"before", "after", "done", "skipped", "docs"} for the before/after summary.

The steps never commit. The runner (run.py) decides: rehearsal on the local copy rolls back.

Booking of every issue-out (MAD-052, MAD-203), as the 20 Sep write-off was booked
(RDST26-00226 to 00236, erp@, 20 Sep): Material Issue from the batch's own warehouse,
expense account Stock Adjustment - MUPL (the company's stock adjustment account),
cost center Rolling Division - MUPL, branch Rolling Division, posted at run time
(never back-dated). Every warehouse on these lists is a Rolling Division one
(Finished Goods, Finished Goods RD, For Mill (EXTRA)); any other is skipped.
"""
import math
from collections import defaultdict

import frappe
from frappe.utils import cint, flt, now_datetime, nowdate, nowtime

EPS = 0.0005
COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FOR_MILL = "For Mill (EXTRA) - MUPL"
COST_CENTER = "Rolling Division - MUPL"
BRANCH = "Rolling Division"
RD_WAREHOUSES = {"Finished Goods - MUPL", "Finished Goods RD - MUPL", FOR_MILL}
KEEP_REPORTS = {"Pending Work order summaryy", "General Ledger R"}  # team: Keep


# ---------------------------------------------------------------- helpers

def result():
	return frappe._dict(before={}, after={}, done=0, skipped=[], docs=[])


def adjustment_account():
	return frappe.get_cached_value("Company", COMPANY, "stock_adjustment_account")


def weight(item_code, warehouse, batch_no):
	"""Weight of a batch in a warehouse, from the stock ledger (bundle rows)."""
	return flt(frappe.db.sql(
		"""select sum(sign(sle.actual_qty) * abs(sbe.qty)) from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and sbe.batch_no = %s""",
		(item_code, warehouse, batch_no))[0][0], 6)


def batch_total(batch_no):
	"""The batch in all warehouses. ERPNext checks this, not the warehouse balance: MUBT-14704
	holds 1.955 t in For Mill but -0.0003 t in FG RD (a delivery took 11.2403 of 11.24)."""
	return flt(frappe.db.sql(
		"""select sum(sign(sle.actual_qty) * abs(sbe.qty)) from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.is_cancelled = 0 and sbe.batch_no = %s""", batch_no)[0][0], 6)


def bars(item_code, warehouse, batch_no):
	"""Bars in Madhav's piece ledger; None when the batch has no piece ledger there."""
	n, s = frappe.db.sql(
		"""select count(*), sum(actual_qty) from `tabPiece Stock Ledger Entry`
		where item_code = %s and warehouse = %s and batch_no = %s and is_cancelled = 0""",
		(item_code, warehouse, batch_no))[0]
	return flt(s) if n else None


def reserved_on(warehouse, batch_no, exclude_orders=()):
	"""Open reserved weight on a batch, by Sales Order."""
	rows = frappe.db.sql(
		"""select sre.voucher_no, sum(sbe.qty - ifnull(sbe.delivered_qty, 0)) from `tabStock Reservation Entry` sre
		join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name and sbe.parenttype = 'Stock Reservation Entry'
		where sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')
			and sre.warehouse = %s and sbe.batch_no = %s group by sre.voucher_no""",
		(warehouse, batch_no))
	return {o: flt(q, 6) for o, q in rows if o not in exclude_orders and flt(q) > EPS}


def for_mill_total():
	return flt(frappe.db.sql("select sum(actual_qty) from tabBin where warehouse = %s", FOR_MILL)[0][0], 3)


def batch_dims(batch_no):
	b = frappe.db.get_value("Batch", batch_no, ["average_length", "section_weight", "pieces"], as_dict=True)
	return b or frappe._dict()


def open_sres(filters):
	return frappe.get_all(
		"Stock Reservation Entry",
		filters=dict(filters, docstatus=1, status=["not in", ["Delivered", "Cancelled"]]),
		fields=["name", "voucher_no", "voucher_detail_no", "item_code", "warehouse", "reserved_qty",
			"delivered_qty", "reservation_based_on", "creation"],
		order_by="item_code, warehouse, creation",  # same order as SO Close (no deadlocks)
	)


def open_entries(sre_name):
	out = []
	for e in frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
		fields=["name", "batch_no", "qty", "delivered_qty", "pieces"], order_by="idx desc",
	):
		open_qty = flt(e.qty) - flt(e.delivered_qty)
		if e.batch_no and open_qty > EPS:
			e.open_qty = flt(open_qty, 6)
			e.open_pieces = cint(round(flt(e.pieces) * open_qty / flt(e.qty))) if flt(e.qty) else 0
			out.append(e)
	return out


def release_whole_reservation(sre):
	"""Release what is not delivered on one reservation, as SO Close does: nothing delivered ->
	cancel it; partly delivered -> trim it to what was delivered. Returns the release record."""
	from madhav.doc_events.delivery_note import _release_leftover_on_sre
	from madhav.madhav.utils.close_sales_order import _delivered_part
	from madhav.madhav.utils.reservation_release_log import cancelled_reservation_record

	if flt(sre.delivered_qty) <= EPS:
		rec = cancelled_reservation_record(sre.name)
		doc = frappe.get_doc("Stock Reservation Entry", sre.name)
		doc.flags.ignore_permissions = True
		doc.cancel()
		return rec
	return _release_leftover_on_sre(sre.name, keep=_delivered_part(sre.name))


def release_batch_on_order(sales_order, warehouse, batch_no):
	"""Release one batch's open part on an order's reservations (the other batch rows stay)."""
	from madhav.doc_events.delivery_note import _release_leftover_on_sre
	from madhav.madhav.utils.reservation_release_log import cancelled_reservation_record

	records = []
	for s in open_sres({"voucher_type": "Sales Order", "voucher_no": sales_order, "warehouse": warehouse}):
		ents = frappe.get_all("Serial and Batch Entry", filters={"parent": s.name, "parenttype": "Stock Reservation Entry"},
			fields=["name", "batch_no", "qty", "delivered_qty"])
		if not any(e.batch_no == batch_no and flt(e.qty) - flt(e.delivered_qty) > EPS for e in ents):
			continue
		others_open = [e for e in ents if e.batch_no != batch_no and flt(e.qty) - flt(e.delivered_qty) > EPS]
		if not others_open and flt(s.delivered_qty) <= EPS:
			records.append(cancelled_reservation_record(s.name))
			doc = frappe.get_doc("Stock Reservation Entry", s.name)
			doc.flags.ignore_permissions = True
			doc.cancel()
		else:
			records.append(_release_leftover_on_sre(s.name, keep={e.name: (flt(e.qty), None) for e in others_open}))
	log_cleanup(records, "Sales Order", sales_order)
	comment("Sales Order", sales_order, f"MAD-194 clean-up: batch {batch_no} has no bar left; its leftover weight "
		"was released from this order and removed from stock (team answer 10 Dec).")
	return records


def log_cleanup(records, source_doctype, source_name):
	from madhav.madhav.utils.reservation_release_log import CLEANUP, log_releases

	return log_releases([r for r in records if r], source_doctype, source_name, CLEANUP)


def comment(doctype, name, text):
	frappe.get_doc({
		"doctype": "Comment", "comment_type": "Info", "reference_doctype": doctype,
		"reference_name": name, "content": text,
	}).insert(ignore_permissions=True)


def stock_entry(purpose, rows, remarks, to_warehouse=None, sales_order=None):
	"""Material Issue / Material Transfer of whole or part batches, at run time."""
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = purpose
	se.purpose = purpose
	se.company = COMPANY
	se.set_posting_time = 1
	se.posting_date = nowdate()
	se.posting_time = nowtime()
	se.remarks = remarks
	if se.meta.has_field("branch"):
		se.branch = BRANCH
	if sales_order and se.meta.has_field("sales_order_no"):
		se.sales_order_no = sales_order
	if to_warehouse:
		se.to_warehouse = to_warehouse
	for r in rows:
		dims = batch_dims(r.batch_no)
		row = {
			"item_code": r.item_code, "qty": flt(r.qty, 3), "s_warehouse": r.warehouse,
			"batch_no": r.batch_no, "use_serial_batch_fields": 1, "pieces": cint(r.pieces),
			"average_length": flt(dims.average_length), "section_weight": flt(dims.section_weight),
			"cost_center": COST_CENTER, "branch": BRANCH,
		}
		if purpose == "Material Issue":
			row["expense_account"] = adjustment_account()
		else:
			row["t_warehouse"] = to_warehouse
		se.append("items", row)
	se.flags.ignore_permissions = True
	se.insert(ignore_permissions=True)
	se.submit()
	return se.name


def down3(q):
	"""Stock Entry quantities have 3 decimals; a batch can hold more (a deliver-as-qty split leaves
	e.g. 1.2347 t). Round down, never up, or ERPNext refuses a negative batch (MUBT-14704)."""
	return math.floor(flt(q, 6) * 1000 + 1e-6) / 1000


def issue_row(item_code, warehouse, batch_no, qty, pieces_of_qty, exclude_orders=()):
	"""What can be issued of a batch now: never more than it holds, never what another open order
	holds. Whole batch -> all its bars; part -> bars pro rata. Returns (row, reason_if_skipped)."""
	if warehouse not in RD_WAREHOUSES:
		return None, f"warehouse {warehouse} is not a Rolling Division one"
	have = weight(item_code, warehouse, batch_no)
	held = sum(reserved_on(warehouse, batch_no, exclude_orders).values())
	free = flt(min(have, batch_total(batch_no)) - held, 6)
	if have <= EPS:
		return None, "no stock left in the warehouse"
	if free <= EPS:
		return None, f"held by another open order ({flt(held, 3)} t)"
	q = min(flt(qty), free)
	n = bars(item_code, warehouse, batch_no)
	if q >= have - EPS:
		q, pieces = min(have, free), max(cint(n or 0), 0)  # the whole batch: its bars go too
	else:
		pieces = cint(round(pieces_of_qty * q / flt(qty))) if flt(qty) else 0
		if n is not None:
			pieces = min(pieces, max(cint(n), 0))
	q = down3(q)
	if q <= 0:
		return None, f"less than 1 kg free ({flt(free, 6)} t)"
	return frappe._dict(item_code=item_code, warehouse=warehouse, batch_no=batch_no,
		qty=q, pieces=pieces), None



# ---------------------------------------------------------------- MAD-203

def mad203(lists):
	"""Issue out what the 8 Dec close transfers moved into For Mill (EXTRA), only what is still
	there; a batch that moved out of For Mill since, or is reserved again, is skipped.
	One Material Issue per transfer."""
	r = result()
	listed = defaultdict(float)
	for b in lists["MAD-203 batches"]:
		listed[(b["stock_entry"], b["batch_no"])] += flt(b["moved"])
	r.before = {"For Mill (EXTRA) total (t)": for_mill_total()}
	issued = 0.0
	for x in lists["MAD-203"]:
		se_name = x["name"]
		se = frappe.db.get_value("Stock Entry", se_name, ["docstatus", "posting_date", "posting_time", "purpose"], as_dict=True)
		if not se or se.docstatus != 1 or se.purpose != "Material Transfer":
			r.skipped.append((se_name, "transfer not found or not submitted"))
			continue
		if frappe.db.exists("Stock Entry", {"docstatus": 1, "remarks": ["like", f"MAD-203: %{se_name} %"]}):
			r.skipped.append((se_name, "already issued out"))
			continue
		moved = frappe.db.sql(
			"""select d.item_code, sbe.batch_no, sum(abs(sbe.qty)) qty, sum(d.pieces) pieces
			from `tabStock Entry Detail` d join `tabSerial and Batch Entry` sbe on sbe.parent = d.serial_and_batch_bundle
			where d.parent = %s and d.t_warehouse = %s group by d.item_code, sbe.batch_no""",
			(se_name, FOR_MILL), as_dict=True)
		at = f"{se.posting_date} {se.posting_time}"
		rows = []
		for m in moved:
			if abs(flt(m.qty) - listed.get((se_name, m.batch_no), -1)) > 0.001:
				r.skipped.append((f"{se_name} {m.batch_no}", "not on the team's list as moved"))
				continue
			used = frappe.db.sql(
				"""select sle.voucher_no from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and sbe.batch_no = %s
					and sle.actual_qty < 0 and sle.posting_datetime > %s limit 1""",
				(m.item_code, FOR_MILL, m.batch_no, at))
			if used:
				r.skipped.append((f"{se_name} {m.batch_no}", f"used since ({used[0][0]})"))
				continue
			again = reserved_on(FOR_MILL, m.batch_no)
			if again:
				r.skipped.append((f"{se_name} {m.batch_no}", "reserved again: " + ", ".join(again)))
				continue
			row, why = issue_row(m.item_code, FOR_MILL, m.batch_no, m.qty, cint(m.pieces))
			if row:
				rows.append(row)
			else:
				r.skipped.append((f"{se_name} {m.batch_no}", why))
		if not rows:
			continue
		name = stock_entry("Material Issue", rows,
			f"MAD-203: {se_name} moved this to For Mill when Sales Order {x['Sales Order']} was closed on 8 Dec; "
			"it is not in the yard (team answer 10 Dec): issued out.")
		issued += sum(x.qty for x in rows)
		r.docs.append(name)
		r.done += 1
	r.after = {"For Mill (EXTRA) total (t)": for_mill_total(),
		"issued out (t)": flt(issued, 3)}
	return r



# ---------------------------------------------------------------- MAD-194

def mad194(lists):
	"""Remove the leftover weight of batches with 0 bars: one Stock Reconciliation to 0, as the
	MAD-059 removal does (Stock Adjustment account, batch dimensions kept)."""
	r = result()
	rows, before, released = [], 0.0, []
	for x in lists["MAD-194"]:
		b, wh = x["name"], x["Warehouse"]
		item = frappe.db.get_value("Batch", b, "item") or x["Item"]
		w = weight(item, wh, b)
		before += max(w, 0)
		n = bars(item, wh, b)
		if w <= EPS:
			r.skipped.append((b, "already 0"))
		elif n is not None and n > 0.0001:
			r.skipped.append((b, f"has {n:g} bars again"))
		elif abs(w - flt(x["Leftover (t)"])) > 0.001:
			r.skipped.append((b, f"changed: {flt(w, 3)} t now, {x['Leftover (t)']} t on the list"))
		elif wh not in RD_WAREHOUSES:
			r.skipped.append((b, f"warehouse {wh}"))
		else:
			# 0 bars, so no bar is left to deliver: a reservation still holding the weight is released
			# first (that batch's row only), as a note releases it today when it takes the last bar.
			for o in reserved_on(wh, b):
				release_batch_on_order(o, wh, b)
				released.append(b)
			rows.append(frappe._dict(item_code=item, warehouse=wh, batch_no=b, weight=w))
	r.before = {"leftover on the listed batches (t)": flt(before, 3)}
	# A reconciliation to 0 takes the weight rounded to 3 decimals. When that is more than the batch
	# holds (0.0047117 t -> 0.005, MUBT-16396; the same cause as MAD-206), ERPNext refuses a negative
	# batch. Those go out by a Material Issue of the weight rounded down instead (same account); the
	# crumb left is under half a kilo, shown as 0.000.
	sr_rows, issue_rows = [], []
	for x in rows:
		cap = min(x.weight, batch_total(x.batch_no))
		if flt(x.weight, 3) <= cap + 1e-9:
			sr_rows.append(x)
		elif down3(cap) > 0:
			issue_rows.append(frappe._dict(item_code=x.item_code, warehouse=x.warehouse, batch_no=x.batch_no,
				qty=down3(cap), pieces=0, weight=x.weight))
		else:
			r.skipped.append((x.batch_no, f"crumb under 1 kg ({flt(x.weight, 6)} t)"))
	if issue_rows:
		r.docs.append(stock_entry("Material Issue", issue_rows,
			"MAD-194: leftover weight of batches with 0 bars removed (team answer 10 Dec)."))
	rows = sr_rows + issue_rows
	# ERPNext submits a reconciliation of more than 100 rows in a background job (after commit):
	# keep each one at 100 rows so it is posted here, inside the step.
	for i in range(0, len(sr_rows), 100):
		part = sr_rows[i:i + 100]
		sr = frappe.new_doc("Stock Reconciliation")
		sr.company = COMPANY
		sr.purpose = "Stock Reconciliation"
		sr.set_posting_time = 1
		sr.posting_date = nowdate()
		sr.posting_time = nowtime()
		sr.expense_account = adjustment_account()
		sr.cost_center = COST_CENTER
		if sr.meta.has_field("branch"):
			sr.branch = BRANCH
		for x in part:
			bd = frappe.db.get_value("Batch", x.batch_no, ["pieces", "average_length", "assorted_length", "section_weight"],
				as_dict=True) or frappe._dict()
			sr.append("items", {
				"item_code": x.item_code, "warehouse": x.warehouse, "use_serial_batch_fields": 1,
				"batch_no": x.batch_no, "qty": 0, "valuation_rate": 0, "reconcile_all_serial_batch": 0,
				"pieces": cint(bd.pieces), "length": flt(bd.average_length), "average_length": flt(bd.average_length),
				"assorted_length": bd.assorted_length, "section_weight": flt(bd.section_weight),
			})
		sr.flags.ignore_permissions = True
		sr.insert(ignore_permissions=True)
		sr.submit()
		if frappe.db.get_value("Stock Reconciliation", sr.name, "docstatus") != 1:
			frappe.throw(f"{sr.name} was not submitted")
		r.docs.append(sr.name)
	r.done = len(rows)
	left = sum(max(weight(frappe.db.get_value("Batch", x["name"], "item") or x["Item"], x["Warehouse"], x["name"]), 0)
		for x in lists["MAD-194"])
	r.after = {"leftover on the listed batches (t)": flt(left, 3), "removed (t)": flt(sum(x.weight for x in rows), 3),
		"batches whose reservation was released first": len(set(released))}
	return r
