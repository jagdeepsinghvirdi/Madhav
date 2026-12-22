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

The same job does the TRADING stock (scope="trading", team feedback 21: "we can issue out the existing trading
stock"; the count comes as a Stock Upload file): Finished Goods - MUPL, items of item group TRADING (and its
sub-groups) only; anything else there is left and listed. Steps release, issue, upload, check; no pending plans,
no repost. The count file is read at run time (count_file: a File URL such as /private/files/x.xlsx, or a path
on the server when run from Python). Without it the job issues out and stops; run it again with the file to
upload. Its own state file (stock_cutover_trading_state.json), its own job id.

Team feedback 22 (22 Dec 2026), the count itself: closing stock of 20 Dec, 287 rows, part of it in Finished
Goods RD - MUPL (reserved for orders) and part in For Mill (EXTRA). So the count may name those two warehouses
as well; trading stock already there is kept and the count comes on top. What was received after the count
(Purchase Receipts dated after TRADING_COUNTED_ON) is not in it: those batches stay where they are
(kept_batches). fg_rate "file" takes the file's own rate column, "erp" the item's valuation rate.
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

# Trading (22 Dec 2026). Trading Delivery Notes, invoices and Purchase Receipts into this warehouse all carry
# branch Rolling Division and cost centre Rolling Division - MUPL (Nov-Dec 2026), so the job books the same.
TRADING_WAREHOUSE = "Finished Goods - MUPL"
TRADING_GROUP = "TRADING"
TRADING_COST_CENTER = COST_CENTER
TRADING_BRANCH = BRANCH
TRADING_STEPS = ("release", "issue", "upload", "check")
TRADING_COUNT_WAREHOUSES = ("Finished Goods RD - MUPL", FOR_MILL)  # the count may name these too
TRADING_COUNTED_ON = "2026-12-20"  # closing stock of this day: later receipts are not in the count
UPLOAD_ROWS = 1000  # rows per Stock Upload (it takes at most 2,000)


# ---------------------------------------------------------------- scope: Rolling (21 Dec) or trading

def item_group_tree(group):
	"""The group and every group under it."""
	lft, rgt = frappe.db.get_value("Item Group", group, ["lft", "rgt"]) or (None, None)
	if lft is None:
		frappe.throw(f"Item Group {group} not found")
	return tuple(frappe.get_all("Item Group", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name"))


def get_scope(scope=None):
	"""What a run covers. "rolling": the 21 Dec cut-over, every item in WAREHOUSES. "trading": items of the
	TRADING groups in Finished Goods - MUPL. A dict is taken as it is (tests)."""
	if isinstance(scope, dict):
		return frappe._dict(scope)
	if scope in (None, "", "rolling"):
		return frappe._dict(name="rolling", warehouses=tuple(WAREHOUSES), item_groups=None,
			cost_center=COST_CENTER, branch=BRANCH, state_file="stock_cutover_state.json", job_id=JOB_ID,
			steps=STEPS, label="21 Dec stock count", what="stock", source="team count of 19 Dec",
			count_source="team count of 19 Dec")
	if scope == "trading":
		return frappe._dict(name="trading", warehouses=(TRADING_WAREHOUSE,), item_groups=item_group_tree(TRADING_GROUP),
			cost_center=TRADING_COST_CENTER, branch=TRADING_BRANCH, state_file="stock_cutover_trading_state.json",
			job_id=JOB_ID + "_trading", steps=TRADING_STEPS, label="Trading stock count", what="trading stock",
			source="team feedback 21: issue out the trading stock", count_source="team's trading count",
			count_warehouses=TRADING_COUNT_WAREHOUSES, keep_received_after=TRADING_COUNTED_ON)
	frappe.throw(f"Unknown scope {scope}: 'rolling' or 'trading'")


def count_warehouses(s):
	"""Warehouses the count may name beside the scope's own: they are not issued out."""
	return tuple(w for w in (s.get("count_warehouses") or (FOR_MILL,)) if w not in s.warehouses)


def kept_batches(scope=None):
	"""{batch: first receipt date} of the scope's batches first bought after the count: not in it, so not issued
	out (team feedback 22: 222.81 t received on 21 and 22 Dec, RDPROS26-00524 to 00528)."""
	s = get_scope(scope)
	if not s.get("keep_received_after"):
		return {}
	return {b: str(d) for b, d in frappe.db.sql(
		"""select e.batch_no, min(s.posting_date) first from `tabStock Ledger Entry` s
		join `tabSerial and Batch Entry` e on e.parent = s.serial_and_batch_bundle
		where s.is_cancelled = 0 and s.warehouse in %(w)s and s.actual_qty > 0
			and s.voucher_type in ('Purchase Receipt', 'Purchase Invoice')""" + _in_groups(s.item_groups, "s.item_code") + """
		group by e.batch_no having first > %(d)s""",
		{"w": tuple(s.warehouses), "groups": tuple(s.item_groups or ()), "d": s.keep_received_after})}


def kept_stock(warehouse, scope=None):
	"""t of the kept batches in the warehouse."""
	s = get_scope(scope)
	keep = kept_batches(s)
	return flt(sum(q for _, b, q in batch_balances(warehouse, s.item_groups) if b in keep), 3) if keep else 0.0


def _in_groups(groups, column):
	"""SQL condition: the item is in one of the groups (no groups: any item). Takes %(groups)s."""
	if not groups:
		return ""
	return f" and {column} in (select name from tabItem where item_group in %(groups)s)"


# ---------------------------------------------------------------- state and input

def count():
	with open(os.path.join(os.path.dirname(__file__), "fb19_count.json")) as f:
		return json.load(f)


def _state_path(scope=None):
	return frappe.get_site_path("private", "files", get_scope(scope).state_file)


def load_state(scope=None):
	p = _state_path(scope)
	if os.path.exists(p):
		with open(p) as f:
			return json.load(f)
	return {}


def save_state(state, scope=None):
	state["updated"] = str(now_datetime())
	with open(_state_path(scope), "w") as f:
		json.dump(state, f, indent=1, default=str)


def stock(warehouses=None, item_groups=None):
	"""{warehouse: [t, Rs]} from the Bins (only items of item_groups when given)."""
	warehouses = warehouses or WAREHOUSES
	out = {w: [0.0, 0.0] for w in warehouses}
	for w, q, v in frappe.db.sql(
		"""select warehouse, sum(actual_qty), sum(stock_value) from tabBin where warehouse in %(w)s"""
		+ _in_groups(item_groups, "item_code") + """ group by warehouse""",
		{"w": tuple(warehouses), "groups": tuple(item_groups or ())},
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

def balance_mismatches(warehouses=None, item_groups=None):
	"""Batch items whose running balance (the Bin) is not what their batches hold together. Seen 19 Dec:
	RM000145 (Bin 1,148.4 t, batches 889.3 t) and RM000047 (1,245.3 / 1,226.2) in Raw Material RD; their ledger
	rows of 10 and 29 Sep carry a balance of 0. Step 4 empties every batch, so this difference is what stays on
	the item. Non-batch items are not compared: a Stock Reconciliation row sets their balance without a
	quantity."""
	out = []
	for w in warehouses or WAREHOUSES:
		held = defaultdict(float)
		for item, _batch, q in batch_balances(w, item_groups):
			held[item] += q
		for item, q in frappe.db.sql(
			"""select b.item_code, b.actual_qty from tabBin b join tabItem i on i.name = b.item_code
			where b.warehouse = %(w)s and i.has_batch_no = 1""" + _in_groups(item_groups, "b.item_code"),
			{"w": w, "groups": tuple(item_groups or ())}):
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

def open_reservations(scope=None):
	"""Open reservations on the scope's stock (its warehouses; its item groups when it has them)."""
	s = get_scope(scope)
	sres = steps.open_sres({"warehouse": ["in", s.warehouses]})
	if s.item_groups and sres:
		mine = set(frappe.get_all("Item", filters={"name": ["in", list({r.item_code for r in sres})],
			"item_group": ["in", s.item_groups]}, pluck="name"))
		sres = [r for r in sres if r.item_code in mine]
	keep = kept_batches(s)
	if keep and sres:
		batches = defaultdict(set)
		for d in frappe.get_all("Serial and Batch Entry", filters={"parent": ["in", [r.name for r in sres]],
				"parenttype": "Stock Reservation Entry"}, fields=["parent", "batch_no"]):
			batches[d.parent].add(d.batch_no)
		sres = [r for r in sres if not batches[r.name] or not batches[r.name] <= set(keep)]
	return sres


def release_reservations(commit, scope=None):
	s = get_scope(scope)
	records, names = [], []
	for sre in open_reservations(s):
		records.append(steps.release_whole_reservation(sre))
		names.append(sre.name)
	if records:
		steps.log_cleanup(records, "Stock Upload", s.label)
	if commit:
		frappe.db.commit()
	return {"released": names}


# ---------------------------------------------------------------- 4. issue out

def batch_balances(warehouse, item_groups=None):
	"""[(item, batch, t)] of every batch with a balance in the warehouse, below zero too (ERPNext's own batch list
	leaves those out: on 19 Dec RM000178 had -9.77 t and RM000027 -28.88 t in Raw Material RD, so issuing only the
	positive batches took the item below zero)."""
	return [(i, b, flt(q, 6)) for i, b, q in frappe.db.sql(
		"""select s.item_code, e.batch_no, sum(sign(s.actual_qty) * abs(e.qty)) q
		from `tabStock Ledger Entry` s join `tabSerial and Batch Entry` e on e.parent = s.serial_and_batch_bundle
		where s.is_cancelled = 0 and s.warehouse = %(w)s and ifnull(e.batch_no, '') != ''""" + _in_groups(item_groups, "s.item_code") + """
		group by s.item_code, e.batch_no having abs(q) > %(eps)s
		union all
		select s.item_code, s.batch_no, sum(s.actual_qty) q from `tabStock Ledger Entry` s
		where s.is_cancelled = 0 and s.warehouse = %(w)s and ifnull(s.serial_and_batch_bundle, '') = ''
			and ifnull(s.batch_no, '') != ''""" + _in_groups(item_groups, "s.item_code") + """
		group by s.item_code, s.batch_no having abs(q) > %(eps)s""",
		{"w": warehouse, "eps": EPS, "groups": tuple(item_groups or ())},
	)]


def issue_rows(warehouse, item_groups=None, keep=()):
	"""What the warehouse holds: Material Issue rows (each batch with its weight and bars; non-batch items),
	rows to bring a batch that is below zero up to 0 first, and what is left (crumbs, non-batch below zero).
	Batches in keep are not touched."""
	rows, up, left = [], [], []
	for item, batch, q in batch_balances(warehouse, item_groups):
		if batch in keep:
			continue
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
		where b.warehouse = %(w)s and i.has_batch_no = 0 and abs(b.actual_qty) > %(eps)s"""
		+ _in_groups(item_groups, "b.item_code"), {"w": warehouse, "eps": EPS, "groups": tuple(item_groups or ())}):
		if flt(q) > 0:
			rows.append(frappe._dict(item_code=item, warehouse=warehouse, batch_no=None, qty=steps.down3(q), pieces=0))
		else:
			up.append(frappe._dict(item_code=item, warehouse=warehouse, batch_no=None, qty=flt(-flt(q), 3), pieces=0))
	return rows, up, left


def _entry(purpose, account, posting, remarks, scope=None):
	s = get_scope(scope)
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = se.purpose = purpose
	se.company = COMPANY
	se.set_posting_time = 1
	se.posting_date, se.posting_time = posting
	se.remarks = remarks
	se.cost_center = s.cost_center  # not a Stock Entry field in every version; rows carry it too
	if se.meta.has_field("branch"):
		se.branch = s.branch
	return se


def _row(se, r, account, incoming=False, rate=None, scope=None):
	s = get_scope(scope)
	dims = steps.batch_dims(r.batch_no) if r.get("batch_no") else frappe._dict()
	row = {
		"item_code": r.item_code, "qty": flt(r.qty, 3), "use_serial_batch_fields": 1, "pieces": cint(r.get("pieces")),
		"average_length": flt(dims.average_length), "section_weight": flt(dims.section_weight),
		"cost_center": s.cost_center, "branch": s.branch, "expense_account": account,
	}
	if incoming:
		row.update(t_warehouse=r.warehouse, basic_rate=flt(rate), batch_no=r.get("batch_no"))
	else:
		row.update(s_warehouse=r.warehouse, batch_no=r.get("batch_no"))
	se.append("items", row)


def issue_out(state, account, posting, commit, scope=None):
	s = get_scope(scope)
	done = state.setdefault("issue", {})
	for wh in s.warehouses:
		if done.get(wh, {}).get("done"):
			continue
		rows, up, left = issue_rows(wh, s.item_groups, kept_batches(s))
		docs = list(done.get(wh, {}).get("docs", []))
		if up and not done.get(wh, {}).get("brought up to 0"):
			# Below zero (a batch, or a non-batch item such as RMA00001): up to 0 first, at the item's rate. The count
			# does not have it, so it ends at 0 like the rest.
			se = _entry("Material Receipt", account, posting, f"{s.label}: {wh} below zero brought to 0.", s)
			for r in up:
				_row(se, r, account, incoming=True, rate=item_rate(r.item_code, wh), scope=s)
			se.flags.ignore_permissions = True
			se.insert()
			se.submit()
			docs.append(se.name)
			done[wh] = {"docs": docs, "done": False, "brought up to 0": [[r.item_code, r.batch_no, r.qty] for r in up]}
			if commit:
				frappe.db.commit()
				save_state(state, s)
		qty = 0.0
		for i in range(0, len(rows), ROWS_PER_ENTRY):
			se = _entry("Material Issue", account, posting, f"{s.label}: all {s.what} of {wh} out ({s.source}).", s)
			for r in rows[i:i + ROWS_PER_ENTRY]:
				_row(se, r, account, scope=s)
			se.flags.ignore_permissions = True
			se.insert()
			se.submit()
			docs.append(se.name)
			qty += sum(flt(r.qty) for r in rows[i:i + ROWS_PER_ENTRY])
			done[wh] = dict(done.get(wh, {}), docs=docs, done=False)
			if commit:
				frappe.db.commit()
				save_state(state, s)
		done[wh] = dict(done.get(wh, {}), docs=docs, done=True, rows=len(rows), left=left)
		done[wh]["t out"] = flt(qty, 3)
		if commit:
			save_state(state, s)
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


def _upload(rows, account, posting, rate_of, label, scope=None):
	s = get_scope(scope)
	up = frappe.new_doc("Stock Upload")
	up.company = COMPANY
	up.posting_date = posting[0]
	up.branch = s.branch
	up.cost_center = s.cost_center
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
		f"Stock Upload {up.name}: {s.label}, {label} ({s.count_source}).", update_modified=False)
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


# ---------------------------------------------------------------- trading: the count file

def scope_rates(scope=None):
	"""{item|warehouse: rate} of every scope item held in the scope's warehouses, taken before anything goes out."""
	s = get_scope(scope)
	out = {}
	for item, w in frappe.db.sql(
		"""select item_code, warehouse from tabBin where warehouse in %(w)s and abs(actual_qty) > %(eps)s"""
		+ _in_groups(s.item_groups, "item_code"),
		{"w": tuple(s.warehouses), "eps": EPS, "groups": tuple(s.item_groups or ())}):
		out[f"{item}|{w}"] = flt(item_rate(item, w), 2)
	return out


def read_count(source):
	"""Rows of a Stock Upload file (.xlsx / .csv), as Stock Upload reads it. source: a File URL
	(/private/files/...) or, from Python only, a path on the server."""
	from madhav.madhav.doctype.stock_upload.stock_upload import parse_rows, read_sheet

	source = str(source or "").strip()
	if not source:
		frappe.throw("No count file given")
	if source.startswith(("/private/files/", "/files/")):
		return parse_rows(read_sheet(source))
	if not os.path.isfile(source):
		frappe.throw(f"Count file {source} not found")
	if source.lower().endswith(".csv"):
		from frappe.utils.csvutils import read_csv_content

		with open(source, "rb") as f:
			return parse_rows(read_csv_content(f.read()))
	if source.lower().endswith(".xlsx"):
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		return parse_rows(read_xlsx_file_from_attached_file(filepath=source))
	frappe.throw("The count file must be .xlsx or .csv")


def _attached_only(source):
	"""Whitelisted calls take a File URL only, not a path on the server."""
	if source and not str(source).startswith(("/private/files/", "/files/")):
		frappe.throw("Give the count file as an attached File URL (/private/files/...)")


def prepare_count(rows, scope=None, rate_map=None, fg_rate="erp"):
	"""Check the count rows and give each its warehouse and rate. Returns (rows, errors, warnings).

	Rows: a blank warehouse is the scope's first warehouse; any other warehouse than the scope's and its count
	warehouses is refused (its stock was not issued out, the count would come on top). An item outside the scope's
	groups is refused for the same reason. Rate: the ERP's (taken before the issue-out), else the file's; with
	fg_rate "file" the other way round. A round/flat item
	ticked "Sold by Weight Only" may come with tonnes only (no length, no pieces); any other batch item without
	them is only warned about. Non-batch items come in by a Material Receipt, batch items by Stock Upload."""
	s = get_scope(scope)
	rate_map = rate_map or {}
	from madhav.madhav.utils import weight_only

	allowed = set(s.warehouses) | set(count_warehouses(s))
	groups = set(s.item_groups or ())
	out, errors, warnings = [], [], []
	for n, r in enumerate(rows, 1):
		r = dict(r)
		r["line"] = n
		code = r.get("item_code")
		item = frappe.db.get_value("Item", code, ["item_group", "has_batch_no", "create_new_batch", "disabled",
			"item_name"], as_dict=True) if code else None
		r["warehouse"] = r.get("warehouse") or s.warehouses[0]
		err = None
		if not item:
			err = f"item {code} not found"
		elif groups and item.item_group not in groups:
			err = f"{code} is in item group {item.item_group}, not {', '.join(sorted(groups))}"
		elif flt(r.get("qty")) <= 0:
			err = "quantity must be more than 0"
		elif r["warehouse"] not in allowed:
			err = f"warehouse {r['warehouse']} is not {' or '.join(sorted(allowed))}"
		elif item.has_batch_no and not item.create_new_batch:
			err = f"{code} does not make its batches by itself (Automatically Create New Batch is off)"
		elif r.get("sales_order") and not frappe.db.exists("Sales Order", r["sales_order"]):
			err = f"Sales Order {r['sales_order']} not found"
		if err:
			errors.append(f"row {n}: {err}")
			continue
		r["item_name"] = r.get("item_name") or item.item_name
		r["batch"] = bool(item.has_batch_no)
		r["weight_only"] = weight_only.is_weight_only(code)
		erp = flt(rate_map.get(f"{code}|{r['warehouse']}")) or flt(rate_map.get(f"{code}|{s.warehouses[0]}")) \
			or flt(item_rate(code, r["warehouse"]), 2)
		if fg_rate == "file" and flt(r.get("rate")):
			erp = 0
		r["rate"] = flt(erp or r.get("rate"), 2)
		r["rate_from"] = "erp" if erp else "file"
		if r["rate"] <= 0:
			errors.append(f"row {n}: no rate for {code} (none in the ERP, none in the file)")
			continue
		if item.disabled:
			warnings.append(f"row {n}: {code} is disabled")
		if r["batch"] and not r["weight_only"] and not (flt(r.get("length")) and cint(r.get("pieces"))):
			warnings.append(f"row {n}: {code} has no length or pieces (not a Sold by Weight Only item)")
		if not r["batch"] and r.get("sales_order"):
			warnings.append(f"row {n}: {code} is not kept in batches, comes in free (no reservation)")
		out.append(r)
	return out, errors, warnings


def count_summary(rows):
	return {"rows": len(rows), "t": flt(sum(flt(r["qty"]) for r in rows), 3),
		"value in (Rs)": flt(sum(flt(r["qty"]) * flt(r["rate"]) for r in rows), 2),
		"rows with an order": sum(1 for r in rows if r.get("sales_order")),
		"weight only rows without length": sum(1 for r in rows if r.get("weight_only") and not flt(r.get("length"))),
		"non-batch rows": sum(1 for r in rows if not r.get("batch")),
		"rate from the file": sorted({r["item_code"] for r in rows if r.get("rate_from") == "file"})}


def upload_count(state, account, posting, commit, scope=None):
	"""Batch items through Stock Upload (UPLOAD_ROWS a time; rows with an order are reserved as the upload does),
	non-batch items by one Material Receipt. Each part is kept in the state, so a run again goes on from there."""
	s = get_scope(scope)
	done = state.setdefault("upload", {})
	rows = state["count"]["rows"]
	batch = [r for r in rows if r["batch"]]
	rate_of = {f"{r['item_code']}|{r['warehouse']}": r["rate"] for r in rows}
	parts = done.setdefault("parts", [])
	for i, start_at in enumerate(range(0, len(batch), UPLOAD_ROWS)):
		if i < len(parts):
			continue
		chunk = batch[start_at:start_at + UPLOAD_ROWS]
		up = _upload(chunk, account, posting, rate_of, f"rows {start_at + 1}-{start_at + len(chunk)}", s)
		parts.append({"stock upload": up.name, "stock entry": up.stock_entry, "t": flt(up.total_qty, 3),
			"reserved t": flt(up.reserve_qty, 3), "for mill t": flt(up.for_mill_qty, 3), "error rows": up.error_rows})
		if commit:
			frappe.db.commit()
			save_state(state, s)
	loose = [r for r in rows if not r["batch"]]
	if loose and not done.get("non-batch"):
		se = _entry("Material Receipt", account, posting, f"{s.label}: items without batches as counted ({s.count_source}).", s)
		for r in loose:
			_row(se, frappe._dict(r, batch_no=None, pieces=0), account, incoming=True, rate=r["rate"], scope=s)
		se.flags.ignore_permissions = True
		se.insert()
		se.submit()
		done["non-batch"] = {"stock entry": se.name, "t": flt(sum(flt(r["qty"]) for r in loose), 3)}
		if commit:
			frappe.db.commit()
			save_state(state, s)
	done["done"] = True
	return done


def check_count(state, scope=None):
	"""Each warehouse's stock of scope items against the count. Rows that Stock Upload sent to For Mill (an order
	that cannot take them) are counted there; the count's other warehouses also keep what they held before (they are
	not issued out), and the scope's own keep what was received after the count."""
	s = get_scope(scope)
	exp = defaultdict(float)
	for r in state["count"]["rows"]:
		exp[r["warehouse"]] += flt(r["qty"])
	for part in (state.get("upload") or {}).get("parts", []):
		for d in frappe.get_all("Stock Upload Item", filters={"parent": part["stock upload"]},
				fields=["warehouse", "for_mill_qty"]):
			if flt(d.for_mill_qty) > EPS and d.warehouse != FOR_MILL:
				exp[d.warehouse] -= flt(d.for_mill_qty)
				exp[FOR_MILL] += flt(d.for_mill_qty)
	whs = tuple(s.warehouses) + count_warehouses(s)
	before = state.get("before") or {}
	now = stock(whs, s.item_groups)
	out = {}
	for w in whs:
		base = kept_stock(w, s) if w in s.warehouses else flt((before.get(w) or [0])[0])
		want = flt(base + exp.get(w, 0), 3)
		out[w] = {"count": want, "erp": now[w][0], "value": now[w][1], "ok": abs(want - now[w][0]) <= 0.01}
	return out


def money_of(vouchers):
	"""GL of the job's own documents, per account (other documents posted meanwhile are left out)."""
	if not vouchers:
		return {}
	return {a: flt(v, 2) for a, v in frappe.db.sql(
		"""select account, sum(debit - credit) from `tabGL Entry` where is_cancelled = 0 and voucher_no in %s
		group by account""", [tuple(vouchers)])}


def job_vouchers(state):
	out = []
	for w in (state.get("issue") or {}).values():
		out += w.get("docs", [])
	up = state.get("upload") or {}
	out += [p["stock entry"] for p in up.get("parts", []) if p.get("stock entry")]
	if (up.get("non-batch") or {}).get("stock entry"):
		out.append(up["non-batch"]["stock entry"])
	return out


def left_out(scope=None):
	"""What the scope's warehouses hold outside its item groups: left as it is."""
	s = get_scope(scope)
	if not s.item_groups:
		return []
	return [dict(item_code=i, item_group=g, t=flt(q, 3), value=flt(v, 2)) for i, g, q, v in frappe.db.sql(
		"""select b.item_code, i.item_group, b.actual_qty, b.stock_value from tabBin b join tabItem i on i.name = b.item_code
		where b.warehouse in %(w)s and abs(b.actual_qty) > %(eps)s and i.item_group not in %(groups)s
		order by b.item_code""", {"w": tuple(s.warehouses), "eps": EPS, "groups": tuple(s.item_groups)})]


def open_drafts(scope=None):
	"""Draft Delivery Notes (and draft invoices that update stock) taking scope stock from its warehouses: after the
	issue-out they find no stock there. Listed, not touched."""
	s = get_scope(scope)
	out = []
	for dt, child, extra in (("Delivery Note", "Delivery Note Item", ""),
			("Sales Invoice", "Sales Invoice Item", " and p.update_stock = 1")):
		out += [dict(doctype=dt, name=n, customer=c, rows=r, t=flt(q, 3), modified=str(m)) for n, c, r, q, m in frappe.db.sql(
			f"""select p.name, p.customer, count(*), sum(i.stock_qty), p.modified from `tab{dt}` p join `tab{child}` i
			on i.parent = p.name where p.docstatus = 0 and i.warehouse in %(w)s{extra}"""
			+ _in_groups(s.item_groups, "i.item_code") + """ group by p.name order by p.name""",
			{"w": tuple(s.warehouses), "groups": tuple(s.item_groups or ())})]
	return out


# ---------------------------------------------------------------- run

def run(account, fg_rate="erp", commit=True, only=None, repost=False, scope=None, count_file=None):
	"""The whole cut-over. commit=False is for tests and rehearsals (the caller rolls back).
	only: a list of step names, to run part of it (tests).
	scope "trading": count_file is the team's count (Stock Upload format). Without it the job releases and issues
	out, then stops; run it again with the file to upload and check."""
	s = get_scope(scope)
	if fg_rate not in ("erp", "file"):
		frappe.throw("fg_rate must be 'erp' or 'file'")
	if not frappe.db.exists("Account", {"name": account, "company": COMPANY, "is_group": 0}):
		frappe.throw(f"Account {account} not found")
	frappe.set_user("Administrator")
	frappe.flags.mute_emails = True
	state = load_state(s) if commit else {}
	if state.get("done"):
		return state
	if state and (state.get("account"), state.get("fg_rate")) != (account, fg_rate):
		frappe.throw(f"Already started with account {state.get('account')} and fg_rate {state.get('fg_rate')}")
	trading = s.name == "trading"
	state.setdefault("started", str(now_datetime()))
	state.update(account=account, fg_rate=fg_rate, scope=s.name)
	state.setdefault("posting", [nowdate(), nowtime()])
	posting = tuple(state["posting"])
	if trading:
		state.setdefault("before", stock(tuple(s.warehouses) + count_warehouses(s), s.item_groups))
		state.setdefault("kept, received after the count", kept_batches(s))
		state.setdefault("left out", left_out(s))
		state.setdefault("open drafts", open_drafts(s))
	else:
		state.setdefault("before", stock())
	todo = only or s.steps
	if "rates" not in state:
		state["rates"] = scope_rates(s) if trading else rates(fg_rate)  # before anything goes out
	if trading and count_file:
		if not state.get("count"):
			rows, errors, warnings = prepare_count(read_count(count_file), s, state["rates"], fg_rate)
			if errors:
				frappe.throw("The count file has rows to correct first:<br>" + "<br>".join(errors[:50]))
			state["count"] = {"file": str(count_file), "rows": rows, "warnings": warnings, "summary": count_summary(rows),
				"with the issue": not (state.get("issue") or {}).get(s.warehouses[0], {}).get("done")}
		elif state["count"]["file"] != str(count_file):
			frappe.throw(f"This run already has the count file {state['count']['file']}")
	if commit:
		save_state(state, s)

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
		state["release"] = timed("release", lambda: release_reservations(commit, s))
	if commit:
		save_state(state, s)
	if "issue" in todo:
		timed("issue", lambda: issue_out(state, account, posting, commit, s))
		state["after issue"] = stock(s.warehouses, s.item_groups)
	if "upload" in todo:
		if not trading:
			timed("upload", lambda: upload(state, account, posting, commit))
		elif state.get("count"):
			# The count given with the issue-out comes in at the same time; given later, at the time it is uploaded.
			up_posting = state.setdefault("upload posting",
				list(posting) if state["count"]["with the issue"] else [nowdate(), nowtime()])
			timed("upload", lambda: upload_count(state, account, tuple(up_posting), commit, s))
	if "check" in todo:
		if trading:
			state["check"] = check_count(state, s) if (state.get("upload") or {}).get("done") else None
			state["running balance differs from batches"] = [dict(x) for x in balance_mismatches(s.warehouses, s.item_groups)]
			state["gl of the job"] = money_of(job_vouchers(state))
			state["after"] = stock(tuple(s.warehouses) + count_warehouses(s), s.item_groups)
			state["left out"] = left_out(s)
		else:
			state["check"] = check()
			state["running balance differs from batches"] = [dict(x) for x in balance_mismatches()]
			state["gl since start"] = money(state["started"])
			state["after"] = stock()
		if not only and (not trading or (state.get("upload") or {}).get("done")):
			state["done"] = True
			state["finished"] = str(now_datetime())
	if commit:
		save_state(state, s)
	return state


def preview_trading(count_file=None, fg_rate="erp"):
	"""What the trading job would do now. Changes nothing."""
	s = get_scope("trading")
	now = stock(s.warehouses, s.item_groups)
	r = scope_rates(s)
	issue, keep = {}, kept_batches(s)
	for w in s.warehouses:
		rows, up, left = issue_rows(w, s.item_groups, keep)
		issue[w] = {"rows": len(rows), "batches": sum(1 for x in rows if x.batch_no), "t": flt(sum(x.qty for x in rows), 3),
			"kept, received after the count (t)": kept_stock(w, s), "value of all of it (Rs)": now[w][1], "brought up to 0 first": [[x.item_code, x.batch_no, x.qty] for x in up], "left": left}
	kept_value = sum(q * flt(frappe.db.get_value("Bin", {"item_code": i, "warehouse": w}, "valuation_rate"))
		for w in s.warehouses for i, b, q in (batch_balances(w, s.item_groups) if keep else []) if b in keep)
	value = flt(sum(v for _, v in now.values()) - kept_value, 2)
	out = {
		"item groups": list(s.item_groups),
		"cost center": s.cost_center, "branch": s.branch,
		"stock now (trading items)": now,
		"issue out": issue,
		"kept batches, received after the count": keep,
		"books, issue-out only, about (Rs)": {"Cost of Goods Sold - MUPL (or the account given)": value, "Stock In Hand - MUPL": -value},
		"left out (not trading)": left_out(s),
		"items without a rate": sorted(k for k, v in r.items() if not v),
		"open reservations": [dict(x) for x in open_reservations(s)],
		"open drafts": open_drafts(s),
		"running balance differs from batches": [dict(x) for x in balance_mismatches(s.warehouses, s.item_groups)],
		"state": {k: v for k, v in load_state(s).items() if k not in ("rates", "count")},
	}
	if count_file:
		rows, errors, warnings = prepare_count(read_count(count_file), s, r, fg_rate)
		out["count"] = dict(count_summary(rows), errors=errors, warnings=warnings[:200])
	return out


@frappe.whitelist()
def preview(fg_rate="erp", scope=None, count_file=None):
	"""What the job would do today. Changes nothing."""
	frappe.only_for("System Manager")
	if get_scope(scope).name == "trading":
		_attached_only(count_file)
		return preview_trading(count_file, fg_rate)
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
def start(account, fg_rate="erp", repost=0, scope=None, count_file=None):
	"""Queue the cut-over on the long queue (once). Take a backup first.
	Trading: start(account, scope="trading", count_file="/private/files/<the team's file>.xlsx"); without
	count_file it releases and issues out only."""
	frappe.only_for("System Manager")
	s = get_scope(scope)
	_attached_only(count_file)
	if load_state(s).get("done"):
		frappe.throw("The cut-over has already run on this site.")
	kwargs = dict(account=account, fg_rate=fg_rate, repost=bool(cint(repost)))
	if s.name != "rolling":
		kwargs.update(scope=s.name, count_file=count_file)
	frappe.enqueue("madhav.madhav.cleanup.stock_cutover.run", queue="long", timeout=6 * 3600,
		job_id=s.job_id, deduplicate=True, **kwargs)
	return "queued"


@frappe.whitelist()
def status(scope=None):
	frappe.only_for("System Manager")
	s = load_state(get_scope(scope))
	s.pop("rates", None)
	if s.get("count"):
		s["count"] = {k: v for k, v in s["count"].items() if k != "rows"}
	return s
