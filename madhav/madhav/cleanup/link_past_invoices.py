"""One-off clean-up: link past direct invoices to the stock they sold, then write off what is left
(Harsh, 16 Dec 2026: "link as many invoices as possible to the raw material; for the rest book to stock
adjustment for 52 and 203; 194 as planned"). Rehearsed on the local copy of live on 16 Dec
(notes folder tools/golive/fb14/link_invoices.py): 1,132 notes, 15,319 t, Rs 80.6 cr to Cost of Goods Sold.

Steps, in this order (each one can be run again: it skips what is already done):
  A. MAD-052, release: the closed orders on the team's list give up their reservations (as SO Close does),
     so their batches can be delivered. What each order held is kept in the state file for step C.
  B. Link: every submitted invoice since 1 Apr 2026 that sold a stock item with Update Stock off and no
     Delivery Note gets a Delivery Note made from it (Sales Invoice > Create > Delivery Note), dated the run
     day, taking that item's oldest free batches (the invoice's own batch first, if it names one) in the
     selling unit's finished-goods warehouses. The note books the cost to Cost of Goods Sold and counts as
     billed. Stock reserved for an open order is never taken. Scrap and by-products are left to MAD-178.
     Debit notes (a rate difference on an earlier invoice) and credit-note series send no goods: never linked.
  C. MAD-052, issue: what the closed orders held and B did not use goes out by Material Issue to Stock
     Adjustment.
  D. MAD-203 and E. MAD-194, as rehearsed (fb12_steps).

Run on a site (System Manager), after a backup:
  madhav.madhav.cleanup.link_past_invoices.preview   counts only, changes nothing
  madhav.madhav.cleanup.link_past_invoices.start     queues run() on the long queue
  madhav.madhav.cleanup.link_past_invoices.status    the state file: progress, totals, failures
"""
import collections
import json
import os
import time

import frappe
from frappe.utils import cint, flt, now_datetime, nowdate, nowtime

from madhav.madhav.cleanup import fb12_steps as steps

SINCE = "2026-04-01"
SERIES = "DNL/26-27/.####"
SKIP_GROUPS = ("SCRAP", "BY PRODUCT")
UNIT_WAREHOUSES = {
	# the finished-goods warehouses each GSTIN sells from (this year's notes and stock invoices)
	"03AACCM7698B1ZI": ["Finished Goods RD - MUPL", "Finished Goods - MUPL", "For Mill (EXTRA) - MUPL",
		"Finished Good (GI) U2 - MUPL", "Finished Good (GI) U1 - MUPL"],
	"03AACCM7698B2ZH": ["Finished Good (GI) U3 - MUPL"],
}
COGS = "Cost of Goods Sold - MUPL"
JOB_ID = "madhav_link_past_invoices"


# ---------------------------------------------------------------- state

def _lists():
	with open(os.path.join(os.path.dirname(__file__), "fb12_lists.json")) as f:
		return json.load(f)


def _state_path():
	return frappe.get_site_path("private", "files", "link_past_invoices_state.json")


def load_state():
	p = _state_path()
	if os.path.exists(p):
		with open(p) as f:
			return json.load(f)
	return {}


def save_state(state):
	state["updated"] = str(now_datetime())
	with open(_state_path(), "w") as f:
		json.dump(state, f, indent=1, default=str)


def money():
	g = lambda acct: flt(frappe.db.sql(
		"""select sum(debit - credit) from `tabGL Entry` where is_cancelled = 0 and account = %s
		and posting_date >= %s""", (acct, SINCE))[0][0]) / 1e7
	return {
		"stock value (cr)": round(flt(frappe.db.sql(
			"select sum(stock_value_difference) from `tabStock Ledger Entry` where is_cancelled = 0")[0][0]) / 1e7, 2),
		"Cost of Goods Sold since Apr (cr)": round(g(COGS), 2),
		"Stock Adjustment since Apr (cr)": round(g(steps.adjustment_account()), 2),
	}


def add_series():
	opts = (frappe.get_meta("Delivery Note").get_field("naming_series").options or "").split("\n")
	if SERIES not in opts:
		from frappe.custom.doctype.property_setter.property_setter import make_property_setter

		make_property_setter("Delivery Note", "naming_series", "options", "\n".join(opts + [SERIES]), "Text",
			validate_fields_for_doctype=False)
		frappe.clear_cache(doctype="Delivery Note")


# ---------------------------------------------------------------- A. release the closed orders

def release_closed_orders(lists, commit):
	held, skipped = {}, []
	for x in lists["MAD-052"]:
		so = x["name"]
		status = frappe.db.get_value("Sales Order", so, "status")
		sres = steps.open_sres({"voucher_type": "Sales Order", "voucher_no": so})
		now = flt(sum(flt(s.reserved_qty) - flt(s.delivered_qty) for s in sres), 3)
		if status not in ("Closed", "Completed"):
			skipped.append([so, f"order is {status} now"])
			continue
		if not sres:
			skipped.append([so, "nothing reserved any more"])
			continue
		if abs(now - flt(x["Still reserved (t)"])) > 0.001:
			skipped.append([so, f"changed: {now} t now, {x['Still reserved (t)']} t on the list"])
			continue
		if any(s.reservation_based_on != "Serial and Batch" for s in sres):
			skipped.append([so, "a reservation is not batch-wise"])
			continue
		want = collections.defaultdict(lambda: [0.0, 0])
		for s in sres:
			for e in steps.open_entries(s.name):
				k = (s.item_code, s.warehouse, e.batch_no)
				want[k][0] += e.open_qty
				want[k][1] += e.open_pieces
		steps.log_cleanup([steps.release_whole_reservation(s) for s in sres], "Sales Order", so)
		held[so] = {"now": now, "rows": [[i, w, b, q, p] for (i, w, b), (q, p) in sorted(want.items())]}
		if commit:
			frappe.db.commit()
	return held, skipped


# ---------------------------------------------------------------- B. link

def candidates(invoices=None):
	cond = "and si.name in %(invoices)s" if invoices else ""
	rows = frappe.db.sql(
		f"""select si.name invoice, si.posting_date, si.customer, si.company_gstin, sii.name si_detail, sii.idx,
			sii.item_code, i.item_group, sii.stock_qty, sii.batch_no
		from `tabSales Invoice Item` sii
		join `tabSales Invoice` si on si.name = sii.parent
		join tabItem i on i.name = sii.item_code
		where si.docstatus = 1 and si.is_return = 0 and si.posting_date >= %(since)s and si.update_stock = 0
			and ifnull(si.is_debit_note, 0) = 0 and si.naming_series not like 'CN%%'
			and i.is_stock_item = 1 and ifnull(sii.delivery_note, '') = '' and sii.stock_qty > 0
			and not exists (select 1 from `tabDelivery Note Item` d where d.si_detail = sii.name and d.docstatus = 1)
			{cond}
		order by si.posting_date, si.name, sii.idx""",
		{"since": SINCE, "invoices": tuple(invoices or ())}, as_dict=True)
	by_inv = collections.OrderedDict()
	for r in rows:
		by_inv.setdefault(r.invoice, []).append(r)
	return by_inv


def pool(item_code, gstin, first_batch=None):
	"""Batches of the item in the unit's warehouses, oldest first: [(batch, warehouse)]. The invoice's own
	batch, if it names one, goes first."""
	rows = [(b, w) for b, w in frappe.db.sql(
		"""select sbe.batch_no, sle.warehouse from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		join tabBatch b on b.name = sbe.batch_no
		where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse in %s and b.disabled = 0
		group by sbe.batch_no, sle.warehouse, b.creation
		having sum(sign(sle.actual_qty) * abs(sbe.qty)) > 0.0005 order by b.creation""",
		(item_code, tuple(UNIT_WAREHOUSES[gstin])))]
	if first_batch:
		rows.sort(key=lambda x: x[0] != first_batch)
	return rows


def below_zero_somewhere(batch_no):
	return bool(frappe.db.sql(
		"""select 1 from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.is_cancelled = 0 and sbe.batch_no = %s group by sle.warehouse
		having sum(sign(sle.actual_qty) * abs(sbe.qty)) < -0.000001 limit 1""", batch_no))


def allocate(row, taken):
	"""Take the row's quantity from the oldest free batches. Returns [(batch, warehouse, qty, pieces)].
	`taken` is what earlier rows of the same (unsaved) note already took: {(item, batch, warehouse): [qty, pieces]}.
	A batch with weight but no bar left is skipped: that is MAD-194's leftover (step E)."""
	need = flt(row.stock_qty, 6)
	out = []
	for b, w in pool(row.item_code, row.company_gstin, row.get("batch_no")):
		if need <= steps.EPS:
			break
		t_q, t_p = taken.get((row.item_code, b, w), (0.0, 0))
		if below_zero_somewhere(b):
			continue  # ERPNext refuses any move of a batch that is below zero in a warehouse (MUBT-14704)
		n = steps.bars(row.item_code, w, b)
		if n is not None:
			n = n - t_p
			if n <= 0.0001:
				continue
		have = flt(steps.weight(row.item_code, w, b) - t_q, 6)
		held = sum(steps.reserved_on(w, b).values())
		free = flt(min(have, steps.batch_total(b) - t_q) - held, 6)
		# never below the warehouse balance, nor into stock reserved at warehouse level
		bin_ = frappe.db.get_value("Bin", {"item_code": row.item_code, "warehouse": w},
			["actual_qty", "reserved_stock"], as_dict=True) or frappe._dict()
		in_wh = flt(bin_.actual_qty) - flt(bin_.reserved_stock) - sum(
			v[0] for (i, bb, ww), v in taken.items() if i == row.item_code and ww == w)
		free = min(free, flt(in_wh, 6))
		if free <= steps.EPS:
			continue
		q = steps.down3(min(need, free))
		if q <= 0:
			continue
		if q >= have - steps.EPS:
			pieces = max(cint(n or 0), 0)
		else:
			pieces = min(cint(round(flt(n) * q / have)), max(cint(n or 0), 0)) if n else 0
		out.append((b, w, q, pieces))
		taken[(row.item_code, b, w)] = [t_q + q, t_p + pieces]
		need = flt(need - q, 6)
	return out


def link_invoice(invoice, rows):
	"""Make, insert and submit the Delivery Note for one invoice. Returns (note, allocations) or None."""
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note
	from frappe.contacts.doctype.address.address import get_default_address

	allocs, taken = {}, {}
	for r in rows:
		if r.item_group in SKIP_GROUPS or r.company_gstin not in UNIT_WAREHOUSES:
			continue
		a = allocate(r, taken)
		if a:
			allocs[r.si_detail] = (r, a)
	if not allocs:
		return None
	dn = make_delivery_note(invoice)
	templates = {d.si_detail: d.as_dict() for d in dn.items}
	dn.set("items", [])
	for si_detail, (r, a) in allocs.items():
		t = templates.get(si_detail)
		if not t:
			continue
		cf = flt(t.conversion_factor) or 1
		for b, w, q, pieces in a:
			d = {k: v for k, v in t.items() if k not in ("name", "idx", "parent", "docstatus", "creation",
				"modified", "serial_and_batch_bundle", "batch_no", "serial_no")}
			d.update({"qty": flt(q / cf, 6), "stock_qty": q, "warehouse": w, "batch_no": b,
				"use_serial_batch_fields": 1, "pieces": pieces})
			dn.append("items", d)
	if not dn.items:
		return None
	# An invoice whose address belongs to another customer is refused on the note: use the customer's own.
	for f in ("customer_address", "shipping_address_name"):
		a = dn.get(f)
		if a and not frappe.db.exists("Dynamic Link", {"parent": a, "link_doctype": "Customer", "link_name": dn.customer}):
			dn.set(f, get_default_address("Customer", dn.customer))
	dn.naming_series = SERIES
	dn.set_posting_time = 1
	dn.posting_date = nowdate()
	dn.posting_time = nowtime()
	dn.flags.ignore_permissions = True
	dn.insert(ignore_permissions=True)
	dn.submit()
	# The invoice shows its note (Connections, and the row's Delivery Note) only through its own row fields.
	for d in dn.items:
		if d.si_detail and not frappe.db.get_value("Sales Invoice Item", d.si_detail, "delivery_note"):
			frappe.db.set_value("Sales Invoice Item", d.si_detail, {"delivery_note": dn.name, "dn_detail": d.name},
				update_modified=False)
	dn.add_comment("Comment", f"Linked to {invoice}, which was invoiced without a Delivery Note: this note books "
		"the cost of the steel it sold, on the clean-up date (Harsh, 16 Dec 2026).")
	return dn, allocs


def link_all(state, commit, limit=0, invoices=None):
	by_inv = candidates(invoices)
	names = list(by_inv)[:limit] if limit else list(by_inv)
	b = state.setdefault("B", {"invoices": len(by_inv), "notes": 0, "full": 0, "part": 0, "no stock": 0,
		"t linked": 0.0, "cost": 0.0, "failed": [], "links": []})
	for i, inv in enumerate(names, 1):
		rows = by_inv[inv]
		frappe.db.savepoint("link_past_invoice")
		try:
			res = link_invoice(inv, rows)
		except Exception as e:
			frappe.db.rollback(save_point="link_past_invoice")
			b["failed"].append([inv, f"{type(e).__name__}: {frappe.utils.strip_html(str(e))[:200]}"])
			frappe.local.message_log = []
			continue
		frappe.local.message_log = []
		if not res:
			b["no stock"] += 1
			continue
		dn, allocs = res
		cost = flt(frappe.db.sql("""select sum(debit - credit) from `tabGL Entry` where voucher_no = %s
			and account = %s and is_cancelled = 0""", (dn.name, COGS))[0][0])
		linked = sum(q for _, (r, a) in allocs.items() for _, _, q, _ in a)
		invoiced = sum(flt(r.stock_qty) for r in rows)
		b["notes"] += 1
		b["full" if linked >= invoiced - 0.001 else "part"] += 1
		b["t linked"] = flt(b["t linked"] + linked, 3)
		b["cost"] = flt(b["cost"] + cost, 2)
		b["links"].append([inv, dn.name, flt(invoiced, 3), flt(linked, 3), flt(cost, 2)])
		if commit:
			frappe.db.commit()
			if i % 50 == 0:
				save_state(state)
	return b


# ---------------------------------------------------------------- C. issue what the closed orders still hold

def issue_closed_orders(held, commit):
	issued, docs = 0.0, []
	for so, h in held.items():
		if frappe.db.exists("Stock Entry", {"docstatus": 1, "remarks": ["like", f"MAD-052: %{so} %"]}):
			continue
		rows = []
		for item, wh, b, q, p in h["rows"]:
			row, _why = steps.issue_row(item, wh, b, q, p)
			if row:
				rows.append(row)
		se = None
		if rows:
			se = steps.stock_entry("Material Issue", rows,
				f"MAD-052: reserved steel of closed Sales Order {so} is not in the yard and was not linked to an "
				"invoice: reservation released and issued out.", sales_order=so)
			docs.append(se)
			issued += sum(r.qty for r in rows)
		steps.comment("Sales Order", so, f"MAD-052 clean-up: {h['now']} t unreserved; "
			f"{flt(sum(r.qty for r in rows), 3)} t issued out" + (f" by {se}" if se else "")
			+ "; the rest went on Delivery Notes linked to past invoices.")
		if commit:
			frappe.db.commit()
	return flt(issued, 3), docs


# ---------------------------------------------------------------- run

def run(commit=True, limit=0, only_link=False):
	"""The whole clean-up. commit=False is for tests and rehearsals (the caller rolls back)."""
	frappe.set_user("Administrator")
	state = load_state() if commit else {}
	if state.get("done"):
		return state
	state.setdefault("started", str(now_datetime()))
	state.setdefault("before", money())
	add_series()
	lists = _lists()
	if not only_link and "A" not in state:
		held, skipped = release_closed_orders(lists, commit)
		state["A"] = {"held": held, "skipped": skipped,
			"t released": flt(sum(h["now"] for h in held.values()), 3)}
		if commit:
			save_state(state)
	link_all(state, commit, limit=limit)
	state["after B"] = money()
	if commit:
		save_state(state)
	if not only_link:
		issued, docs = issue_closed_orders(state["A"]["held"], commit)
		state["C"] = {"t issued": issued, "docs": docs}
		for key, fn in (("D", steps.mad203), ("E", steps.mad194)):
			r = fn(lists)
			state[key] = {"done": r.done, "docs": r.docs, "before": r.before, "after": r.after,
				"skipped": len(r.skipped)}
			if commit:
				frappe.db.commit()
				save_state(state)
	state["after"] = money()
	if limit:  # a trial (demo): the full run is still to come
		state["trial"] = {"limit": limit, "only_link": only_link}
		if commit:
			save_state(state)
		return state
	state["done"] = True
	state["finished"] = str(now_datetime())
	if commit:
		save_state(state)
	return state


@frappe.whitelist()
def preview():
	"""What the job would work on today. Changes nothing."""
	frappe.only_for("System Manager")
	by_inv = candidates()
	return {
		"invoices": len(by_inv),
		"rows": sum(len(v) for v in by_inv.values()),
		"t invoiced": flt(sum(flt(r.stock_qty) for v in by_inv.values() for r in v), 3),
		"money now": money(),
		"state": {k: v for k, v in load_state().items() if k not in ("A", "B")},
	}


@frappe.whitelist()
def start(limit=0, only_link=0):
	"""Queue the clean-up on the long queue (once). Take a backup first. limit / only_link: a trial on demo
	(the first `limit` invoices, step B only)."""
	frappe.only_for("System Manager")
	if load_state().get("done"):
		frappe.throw("The clean-up has already run on this site.")
	frappe.enqueue("madhav.madhav.cleanup.link_past_invoices.run", queue="long", timeout=6 * 3600,
		job_id=JOB_ID, deduplicate=True, limit=cint(limit), only_link=bool(cint(only_link)))
	return "queued"


@frappe.whitelist()
def status():
	"""Progress and totals from the state file (links and held rows left out)."""
	frappe.only_for("System Manager")
	s = load_state()
	if "B" in s:
		s["B"] = {k: (v if k != "links" else len(v)) for k, v in s["B"].items()}
	if "A" in s:
		s["A"] = {k: (v if k != "held" else len(v)) for k, v in s["A"].items()}
	return s
