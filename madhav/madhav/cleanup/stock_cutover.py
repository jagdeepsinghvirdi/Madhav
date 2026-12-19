"""One-off: the 21 Dec 2026 stock count cut-over (MAD-084 / 232 / 178, team feedback 19).

Chander Shekhar, 19 Dec 2026 23:36 IST: "Please upload and issue all attached Finished Goods, Raw Material, and
Scrap stocks. Please also ensure all pending entries across all stages are cleared: Pending Production Plans,
Pending Work Orders, Pending Finished Work Orders, QC Pending Clearances." The count is in fb19_count.json
(built from the team's two files by tools/golive/fb19/make_count.py; nothing in it is corrected).

Steps, in this order. Each one can be run again: it skips what is already done.
  1. pending: close the open Work Orders (ERPNext's Close, as the form's button and as on 15 Dec) and set the
     open Production Plans to Closed. Status only.
  2. repost (only with repost=True): a batch item whose running balance differs from its batches (seen 19 Dec
     on RM000145 / RM000047 in Raw Material RD, since September) is reposted from the day it went wrong.
     Without it, that difference stays on the item after step 4 (listed in the check).
  3. release: open reservations in the warehouses are released, as SO Close does (logged).
  4. issue out: everything in the warehouses goes out by Material Issue (batch by batch, with its bars), booked
     to the chosen account, at the posting date and time of the run.
  5. upload: the counted finished goods and raw material come in through Stock Upload (its own preview reserves
     the rows that name an order); scrap (not a batch item) by a Material Receipt. Same account.
  6. check: what each warehouse holds now against the count.

Choices are arguments of start() and are kept in the state file: the account, the rate of finished goods
("erp": the item's valuation rate now, else the file's rate; "file": the file's 58,750), the warehouses.
Raw material and scrap always take the item's valuation rate now (the file gives none).

Whitelisted for System Manager: preview(), start(...), status(). Take a backup first.
"""
import json
import os
import time
from collections import defaultdict

import frappe
from frappe.utils import cint, flt, now_datetime, nowdate, nowtime

from madhav.madhav.cleanup import fb12_steps as steps

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
COST_CENTER = "Rolling Division - MUPL"
BRANCH = "Rolling Division"
FOR_MILL = "For Mill (EXTRA) - MUPL"
WAREHOUSES = (
	"Finished Goods RD - MUPL", "Quality Inspection RD - MUPL", FOR_MILL, "Rejected - MUPL", "Rework - MUPL",
	"Restraight - MUPL", "Raw Material RD - MUPL", "Scrap RD - MUPL",
)
OPEN_WO = ("Not Started", "In Process", "Stopped")
OPEN_PP = ("Not Started", "In Process", "Material Requested", "Submitted")
ROWS_PER_ENTRY = 150
EPS = 0.0005
JOB_ID = "madhav_stock_cutover"
STEPS = ("pending", "repost", "release", "issue", "upload", "check")


# ---------------------------------------------------------------- state and input

def count():
	with open(os.path.join(os.path.dirname(__file__), "fb19_count.json")) as f:
		return json.load(f)


def _state_path():
	return frappe.get_site_path("private", "files", "stock_cutover_state.json")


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


def stock(warehouses=None):
	"""{warehouse: [t, Rs]} from the Bins."""
	warehouses = warehouses or WAREHOUSES
	out = {w: [0.0, 0.0] for w in warehouses}
	for w, q, v in frappe.db.sql(
		"""select warehouse, sum(actual_qty), sum(stock_value) from tabBin where warehouse in %s group by warehouse""",
		[tuple(warehouses)],
	):
		out[w] = [flt(q, 3), flt(v, 2)]
	return out


def moved_since(since, warehouses=None):
	"""Stock moves in the warehouses posted or made after the count (the count no longer matches them)."""
	warehouses = warehouses or WAREHOUSES
	return frappe.db.sql(
		"""select voucher_type, voucher_no, warehouse, sum(actual_qty) qty, max(creation) made
		from `tabStock Ledger Entry` where is_cancelled = 0 and warehouse in %s
			and (timestamp(posting_date, posting_time) > %s or creation > %s)
		group by voucher_type, voucher_no, warehouse order by made""",
		[tuple(warehouses), since, since], as_dict=True,
	)


# ---------------------------------------------------------------- 1. pending plans and Work Orders

def open_work_orders():
	return frappe.get_all("Work Order", filters={"company": COMPANY, "docstatus": 1, "status": ["in", OPEN_WO]},
		fields=["name", "status", "qty", "produced_qty", "sales_order", "production_item"], order_by="name")


def open_plans():
	return frappe.get_all("Production Plan", filters={"company": COMPANY, "docstatus": 1, "status": ["in", OPEN_PP]},
		pluck="name", order_by="name")


def close_pending(commit):
	from erpnext.manufacturing.doctype.work_order.work_order import close_work_order

	done, failed = [], {}
	for wo in open_work_orders():
		try:
			close_work_order(wo.name, "Closed")
			done.append(wo.name)
			if commit:
				frappe.db.commit()
		except Exception as e:
			frappe.db.rollback()
			frappe.clear_messages()
			failed[wo.name] = str(e)[:300]
	plans = []
	for name in open_plans():
		pp = frappe.get_doc("Production Plan", name)
		pp.set_status(close=True)
		plans.append(name)
	if commit:
		frappe.db.commit()
	return {"work orders closed": done, "work orders failed": failed, "plans closed": len(plans)}


# ---------------------------------------------------------------- 2. running balance against the ledger

def balance_mismatches(warehouses=None):
	"""Batch items whose running balance (the Bin) is not what their batches hold together. Seen 19 Dec:
	RM000145 (Bin 1,148.4 t, batches 889.3 t) and RM000047 (1,245.3 / 1,226.2) in Raw Material RD; their ledger
	rows of 10 and 29 Sep carry a balance of 0. Step 4 empties every batch, so this difference is what stays on
	the item. Non-batch items are not compared: a Stock Reconciliation row sets their balance without a
	quantity."""
	out = []
	for w in warehouses or WAREHOUSES:
		held = defaultdict(float)
		for item, _batch, q in batch_balances(w):
			held[item] += q
		for item, q in frappe.db.sql(
			"""select b.item_code, b.actual_qty from tabBin b join tabItem i on i.name = b.item_code
			where b.warehouse = %s and i.has_batch_no = 1""", w):
			if abs(flt(q) - held.get(item, 0)) > EPS:
				out.append(frappe._dict(item_code=item, warehouse=w, actual_qty=flt(q, 3), batches=flt(held.get(item, 0), 3)))
	return out


def first_wrong_day(item_code, warehouse):
	"""The posting date of the first ledger row whose balance is not the batches' running total."""
	run = 0.0
	for d, q, after in frappe.db.sql(
		"""select s.posting_date, ifnull((select sum(sign(s.actual_qty) * abs(e.qty)) from `tabSerial and Batch Entry` e
			where e.parent = s.serial_and_batch_bundle), s.actual_qty), s.qty_after_transaction
		from `tabStock Ledger Entry` s where s.is_cancelled = 0 and s.item_code = %s and s.warehouse = %s
		order by s.posting_date, s.posting_time, s.creation""", (item_code, warehouse)):
		run += flt(q)
		if abs(run - flt(after)) > EPS:
			return d
	return None


def repost_mismatches(commit):
	"""Only when asked (run(..., repost=True)): it revalues every entry of the item since that day, and the
	finished goods made from it. Harsh decides (fb19 decisions)."""
	from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import repost

	out = {}
	for r in balance_mismatches():
		first = first_wrong_day(r.item_code, r.warehouse)
		riv = frappe.get_doc({
			"doctype": "Repost Item Valuation", "based_on": "Item and Warehouse", "item_code": r.item_code,
			"warehouse": r.warehouse, "posting_date": first, "posting_time": "00:00:00", "company": COMPANY,
			"allow_negative_stock": 1,
		})
		riv.flags.ignore_permissions = True
		riv.insert()
		riv.submit()
		if commit:
			frappe.db.commit()
		repost(frappe.get_doc("Repost Item Valuation", riv.name))
		if commit:
			frappe.db.commit()
		after = flt(frappe.db.get_value("Bin", {"item_code": r.item_code, "warehouse": r.warehouse}, "actual_qty"), 3)
		out[f"{r.item_code} @ {r.warehouse}"] = {"bin before": flt(r.actual_qty, 3), "batches": flt(r.batches, 3),
			"from": str(first),
			"bin after": after, "repost": riv.name,
			"status": frappe.db.get_value("Repost Item Valuation", riv.name, "status")}
	return out


# ---------------------------------------------------------------- 3. reservations

def release_reservations(commit):
	records, names = [], []
	for sre in steps.open_sres({"warehouse": ["in", WAREHOUSES]}):
		records.append(steps.release_whole_reservation(sre))
		names.append(sre.name)
	if records:
		steps.log_cleanup(records, "Stock Upload", "21 Dec stock count")
	if commit:
		frappe.db.commit()
	return {"released": names}


# ---------------------------------------------------------------- 4. issue out

def batch_balances(warehouse):
	"""[(item, batch, t)] of every batch with a balance in the warehouse, below zero too (ERPNext's own batch list
	leaves those out: on 19 Dec RM000178 had -9.77 t and RM000027 -28.88 t in Raw Material RD, so issuing only the
	positive batches took the item below zero)."""
	return [(i, b, flt(q, 6)) for i, b, q in frappe.db.sql(
		"""select s.item_code, e.batch_no, sum(sign(s.actual_qty) * abs(e.qty)) q
		from `tabStock Ledger Entry` s join `tabSerial and Batch Entry` e on e.parent = s.serial_and_batch_bundle
		where s.is_cancelled = 0 and s.warehouse = %(w)s and ifnull(e.batch_no, '') != ''
		group by s.item_code, e.batch_no having abs(q) > %(eps)s
		union all
		select s.item_code, s.batch_no, sum(s.actual_qty) q from `tabStock Ledger Entry` s
		where s.is_cancelled = 0 and s.warehouse = %(w)s and ifnull(s.serial_and_batch_bundle, '') = ''
			and ifnull(s.batch_no, '') != ''
		group by s.item_code, s.batch_no having abs(q) > %(eps)s""",
		{"w": warehouse, "eps": EPS},
	)]


def issue_rows(warehouse):
	"""What the warehouse holds: Material Issue rows (each batch with its weight and bars; non-batch items),
	rows to bring a batch that is below zero up to 0 first, and what is left (crumbs, non-batch below zero)."""
	rows, up, left = [], [], []
	for item, batch, q in batch_balances(warehouse):
		if q < 0:
			up.append(frappe._dict(item_code=item, warehouse=warehouse, batch_no=batch, qty=flt(-q, 3), pieces=0))
			continue
		cap = steps.down3(min(q, steps.batch_total(batch)))
		if cap <= 0:
			left.append((batch, q))
			continue
		n = steps.bars(item, warehouse, batch)
		rows.append(frappe._dict(item_code=item, warehouse=warehouse, batch_no=batch, qty=cap,
			pieces=max(cint(n or 0), 0)))
	for item, q in frappe.db.sql(
		"""select b.item_code, b.actual_qty from tabBin b join tabItem i on i.name = b.item_code
		where b.warehouse = %s and i.has_batch_no = 0 and abs(b.actual_qty) > %s""", (warehouse, EPS)):
		if flt(q) > 0:
			rows.append(frappe._dict(item_code=item, warehouse=warehouse, batch_no=None, qty=steps.down3(q), pieces=0))
		else:
			up.append(frappe._dict(item_code=item, warehouse=warehouse, batch_no=None, qty=flt(-flt(q), 3), pieces=0))
	return rows, up, left


def _entry(purpose, account, posting, remarks):
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = se.purpose = purpose
	se.company = COMPANY
	se.set_posting_time = 1
	se.posting_date, se.posting_time = posting
	se.remarks = remarks
	se.cost_center = COST_CENTER  # not a Stock Entry field in every version; rows carry it too
	if se.meta.has_field("branch"):
		se.branch = BRANCH
	return se


def _row(se, r, account, incoming=False, rate=None):
	dims = steps.batch_dims(r.batch_no) if r.get("batch_no") else frappe._dict()
	row = {
		"item_code": r.item_code, "qty": flt(r.qty, 3), "use_serial_batch_fields": 1, "pieces": cint(r.get("pieces")),
		"average_length": flt(dims.average_length), "section_weight": flt(dims.section_weight),
		"cost_center": COST_CENTER, "branch": BRANCH, "expense_account": account,
	}
	if incoming:
		row.update(t_warehouse=r.warehouse, basic_rate=flt(rate), batch_no=r.get("batch_no"))
	else:
		row.update(s_warehouse=r.warehouse, batch_no=r.get("batch_no"))
	se.append("items", row)


def issue_out(state, account, posting, commit):
	done = state.setdefault("issue", {})
	for wh in WAREHOUSES:
		if done.get(wh, {}).get("done"):
			continue
		rows, up, left = issue_rows(wh)
		docs = list(done.get(wh, {}).get("docs", []))
		if up and not done.get(wh, {}).get("brought up to 0"):
			# Below zero (a batch, or a non-batch item such as RMA00001): up to 0 first, at the item's rate. The count
			# does not have it, so it ends at 0 like the rest.
			se = _entry("Material Receipt", account, posting, f"21 Dec stock count: {wh} below zero brought to 0.")
			for r in up:
				_row(se, r, account, incoming=True, rate=item_rate(r.item_code, wh))
			se.flags.ignore_permissions = True
			se.insert()
			se.submit()
			docs.append(se.name)
			done[wh] = {"docs": docs, "done": False, "brought up to 0": [[r.item_code, r.batch_no, r.qty] for r in up]}
			if commit:
				frappe.db.commit()
				save_state(state)
		qty = 0.0
		for i in range(0, len(rows), ROWS_PER_ENTRY):
			se = _entry("Material Issue", account, posting, f"21 Dec stock count: all stock of {wh} out (team count of 19 Dec).")
			for r in rows[i:i + ROWS_PER_ENTRY]:
				_row(se, r, account)
			se.flags.ignore_permissions = True
			se.insert()
			se.submit()
			docs.append(se.name)
			qty += sum(flt(r.qty) for r in rows[i:i + ROWS_PER_ENTRY])
			done[wh] = dict(done.get(wh, {}), docs=docs, done=False)
			if commit:
				frappe.db.commit()
				save_state(state)
		done[wh] = dict(done.get(wh, {}), docs=docs, done=True, rows=len(rows), left=left)
		done[wh]["t out"] = flt(qty, 3)
		if commit:
			save_state(state)
	return done


# ---------------------------------------------------------------- 5. upload

def item_rate(item_code, warehouse):
	"""The item's valuation rate now: in that warehouse, else in any warehouse with stock, else its last incoming
	rate. 0 when the ERP has none."""
	r = flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "valuation_rate"))
	if r > 0:
		return r
	r = flt(frappe.db.sql(
		"""select sum(stock_value) / sum(actual_qty) from tabBin where item_code = %s and actual_qty > 0
		and stock_value > 0""", item_code)[0][0])
	if r > 0:
		return r
	return flt(frappe.db.get_value("Stock Ledger Entry",
		{"item_code": item_code, "is_cancelled": 0, "actual_qty": [">", 0], "incoming_rate": [">", 0]},
		"incoming_rate", order_by="posting_date desc, posting_time desc, creation desc"))


def rates(fg_rate):
	"""{(item, warehouse): rate} for every counted row, taken before anything goes out."""
	c = count()
	out = {}
	for r in c["fg"]:
		erp = item_rate(r["item_code"], r["warehouse"]) if fg_rate == "erp" else 0
		out[f"{r['item_code']}|{r['warehouse']}"] = flt(erp or r["rate"], 2)
	for r in c["rm"] + c["scrap"]:
		out[f"{r['item_code']}|{r['warehouse']}"] = flt(item_rate(r["item_code"], r["warehouse"]), 2)
	return out


def _upload(rows, account, posting, rate_of, label):
	up = frappe.new_doc("Stock Upload")
	up.company = COMPANY
	up.posting_date = posting[0]
	up.branch = BRANCH
	up.cost_center = COST_CENTER
	up.difference_account = account
	for r in rows:
		row = {k: r.get(k) for k in ("customer", "po_no", "sales_order", "item_code", "item_name", "length",
			"assorted_length", "pieces", "qty", "warehouse")}
		row["rate"] = rate_of[f"{r['item_code']}|{r['warehouse']}"]
		row["length"] = flt(row.get("length"), 3)
		row["pieces"] = cint(row.get("pieces"))
		up.append("items", row)
	up.flags.ignore_permissions = True
	up.insert()
	up._submit()  # in this job already: no second background job
	frappe.db.set_value("Stock Entry", up.stock_entry, "remarks",
		f"Stock Upload {up.name}: 21 Dec stock count, {label} (team count of 19 Dec).", update_modified=False)
	return up


def upload(state, account, posting, commit):
	done = state.setdefault("upload", {})
	c = count()
	rate_of = state["rates"]
	for key, rows in (("fg", c["fg"]), ("rm", c["rm"])):
		if done.get(key):
			continue
		up = _upload(rows, account, posting, rate_of, "finished goods" if key == "fg" else "raw material")
		done[key] = {"stock upload": up.name, "stock entry": up.stock_entry, "t": flt(up.total_qty, 3),
			"reserved t": flt(up.reserve_qty, 3), "for mill t": flt(up.for_mill_qty, 3), "error rows": up.error_rows}
		if commit:
			frappe.db.commit()
			save_state(state)
	if not done.get("scrap") and c["scrap"]:
		se = _entry("Material Receipt", account, posting, "21 Dec stock count: scrap as counted (team count of 19 Dec).")
		for r in c["scrap"]:
			_row(se, frappe._dict(r), account, incoming=True, rate=rate_of[f"{r['item_code']}|{r['warehouse']}"])
		se.flags.ignore_permissions = True
		se.insert()
		se.submit()
		done["scrap"] = {"stock entry": se.name, "t": flt(sum(r["qty"] for r in c["scrap"]), 3)}
		if commit:
			frappe.db.commit()
			save_state(state)
	return done


# ---------------------------------------------------------------- 6. check

def expected():
	c = count()
	out = defaultdict(float)
	for r in c["rm"] + c["scrap"]:
		out[r["warehouse"]] += r["qty"]
	up = (load_state().get("upload") or {}).get("fg") or {}
	fg_for_mill = 0.0
	for r in c["fg"]:
		out[r["warehouse"]] += r["qty"]
	if up.get("stock upload") and frappe.db.exists("Stock Upload", up["stock upload"]):
		# rows of a closed order go to For Mill instead of their own warehouse
		for d in frappe.get_all("Stock Upload Item", filters={"parent": up["stock upload"]},
				fields=["warehouse", "for_mill_qty"]):
			if flt(d.for_mill_qty) > EPS and d.warehouse != FOR_MILL:
				out[d.warehouse] -= flt(d.for_mill_qty)
				fg_for_mill += flt(d.for_mill_qty)
		out[FOR_MILL] += fg_for_mill
	return {w: flt(out.get(w, 0), 3) for w in WAREHOUSES}


def check():
	now = stock()
	exp = expected()
	return {w: {"count": exp[w], "erp": now[w][0], "value": now[w][1], "ok": abs(exp[w] - now[w][0]) <= 0.01}
		for w in WAREHOUSES}


def money(since):
	return {acct: flt(frappe.db.sql(
		"""select sum(debit - credit) from `tabGL Entry` where is_cancelled = 0 and account = %s
		and creation >= %s""", (acct, since))[0][0], 2)
		for acct in ("Stock In Hand - MUPL", "Cost of Goods Sold - MUPL", steps.adjustment_account())}


# ---------------------------------------------------------------- run

def run(account, fg_rate="erp", commit=True, only=None, repost=False):
	"""The whole cut-over. commit=False is for tests and rehearsals (the caller rolls back).
	only: a list of step names, to run part of it (tests)."""
	if fg_rate not in ("erp", "file"):
		frappe.throw("fg_rate must be 'erp' or 'file'")
	if not frappe.db.exists("Account", {"name": account, "company": COMPANY, "is_group": 0}):
		frappe.throw(f"Account {account} not found")
	frappe.set_user("Administrator")
	frappe.flags.mute_emails = True
	state = load_state() if commit else {}
	if state.get("done"):
		return state
	if state and (state.get("account"), state.get("fg_rate")) != (account, fg_rate):
		frappe.throw(f"Already started with account {state.get('account')} and fg_rate {state.get('fg_rate')}")
	state.setdefault("started", str(now_datetime()))
	state.update(account=account, fg_rate=fg_rate)
	state.setdefault("posting", [nowdate(), nowtime()])
	posting = tuple(state["posting"])
	state.setdefault("before", stock())
	todo = only or STEPS
	if "rates" not in state:
		state["rates"] = rates(fg_rate)  # before anything goes out
	if commit:
		save_state(state)

	timing = state.setdefault("seconds", {})

	def timed(step, fn):
		t = time.time()
		out = fn()
		timing[step] = round(timing.get(step, 0) + time.time() - t, 1)
		return out

	if "pending" in todo and "pending" not in state:
		state["pending"] = timed("pending", lambda: close_pending(commit))
	if repost and "repost" in todo and "repost" not in state:
		state["repost"] = timed("repost", lambda: repost_mismatches(commit))
	if "release" in todo and "release" not in state:
		state["release"] = timed("release", lambda: release_reservations(commit))
	if commit:
		save_state(state)
	if "issue" in todo:
		timed("issue", lambda: issue_out(state, account, posting, commit))
		state["after issue"] = stock()
	if "upload" in todo:
		timed("upload", lambda: upload(state, account, posting, commit))
	if "check" in todo:
		state["check"] = check()
		state["running balance differs from batches"] = [dict(x) for x in balance_mismatches()]
		state["gl since start"] = money(state["started"])
		state["after"] = stock()
		if not only:
			state["done"] = True
			state["finished"] = str(now_datetime())
	if commit:
		save_state(state)
	return state


@frappe.whitelist()
def preview(fg_rate="erp"):
	"""What the job would do today. Changes nothing."""
	frappe.only_for("System Manager")
	c = count()
	r = rates(fg_rate)
	value_in = sum(flt(x["qty"]) * flt(r[f"{x['item_code']}|{x['warehouse']}"]) for x in c["fg"] + c["rm"] + c["scrap"])
	now = stock()
	issue = {}
	for w in WAREHOUSES:
		rows, up, left = issue_rows(w)
		issue[w] = {"rows": len(rows), "t": flt(sum(x.qty for x in rows), 3),
			"brought up to 0 first": [[x.item_code, x.batch_no, x.qty] for x in up], "left": left}
	no_rate = sorted({k for k, v in r.items() if not v})
	return {
		"stock now": now,
		"value out (Rs)": flt(sum(v for _, v in now.values()), 2),
		"value in (Rs)": flt(value_in, 2),
		"items without a rate": no_rate,
		"issue out": issue,
		"open work orders": len(open_work_orders()),
		"open production plans": len(open_plans()),
		"open reservations": len(steps.open_sres({"warehouse": ["in", WAREHOUSES]})),
		"running balance differs from batches": [dict(x) for x in balance_mismatches()],
		"moved since the count": [dict(x) for x in moved_since(c["counted_as_of"])][:200],
		"state": {k: v for k, v in load_state().items() if k != "rates"},
	}


@frappe.whitelist()
def start(account, fg_rate="erp", repost=0):
	"""Queue the cut-over on the long queue (once). Take a backup first."""
	frappe.only_for("System Manager")
	if load_state().get("done"):
		frappe.throw("The cut-over has already run on this site.")
	frappe.enqueue("madhav.madhav.cleanup.stock_cutover.run", queue="long", timeout=6 * 3600,
		job_id=JOB_ID, deduplicate=True, account=account, fg_rate=fg_rate, repost=bool(cint(repost)))
	return "queued"


@frappe.whitelist()
def status():
	frappe.only_for("System Manager")
	s = load_state()
	s.pop("rates", None)
	return s
