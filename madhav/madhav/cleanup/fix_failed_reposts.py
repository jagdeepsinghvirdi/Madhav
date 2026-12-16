"""One-off clean-up (Harsh, 16 Dec 2026: "fix the failed revaluations too"): bring every failed stock revaluation
(Repost Item Valuation) to an end, after fixing what made it fail. Rehearsed on the local copy of live of 16 Dec 08:27.

Causes found, and what each step does:
1. A Stock Entry row without an expense account (MUST26-00441, Material Receipt of FGG00001): the row gets the
   company's Stock Adjustment account, which its accounts entry already uses.
2. One shipment of 1.55 t of RM000420 from Unit 3 to Unit 1 (April) is on four documents: Delivery Note DCA/26-27/0790
   took it out of STORE-U3; invoice MU/G3/26-27/0037 (internal, no stock) was credited back by CNS/26-27/00003, which
   brought it back into STORE-U3 with no unit warehouse on its row (its revaluation fails on that); MU/G3/26-27/0041
   invoiced it again as an internal transfer to Raw Material U1; and Unit 1 received it on its own Purchase Receipt
   MUPR26-00223. The credit note's row gets Raw Material U1 as its unit warehouse and 0041's cost rate, so it takes
   back from Unit 1, at the same cost, what 0041 puts there: Unit 3 is down 1.55 t once and Unit 1 up 1.55 t once,
   and both documents' stock and accounts agree. Both stay internal, so sales and the customer's balance do not
   change.
3. Sales invoices with Update Stock switched on after submit: they claim to move stock but have no stock records and
   no cost (11 invoices, mostly June). Update Stock goes back off, and each is linked to the steel it sold the same way
   as the 16 Dec clean-up (link_past_invoices): a Delivery Note made from it, dated the run day, from the oldest free
   batches; the cost goes to Cost of Goods Sold. What finds no stock is left to the 21 Dec stock count.
4. Revaluations that would recreate stock records for a voucher that has none and should have none (an invoice with
   Update Stock off; a purchase return whose batch was short on its date): they run without recreating, so they still
   recalculate what follows. Purchase invoices with stock-account entries and no stock records stay with accounts
   (MAD-230).
5. Every failed, submitted revaluation is restarted and run, oldest first. Cancelled ones are marked Cancelled.

Whitelisted for System Manager: preview(), start(), status(). Take a backup first.
"""
import json
import os

import frappe
from frappe.utils import now_datetime

from madhav.madhav.cleanup import link_past_invoices as lpi

SA = "Stock In Hand - MUPL"
COGS = "Cost of Goods Sold - MUPL"
JOB_ID = "madhav_fix_failed_reposts"
RIV = "Repost Item Valuation"


def _state_path():
	return frappe.get_site_path("private", "files", "fix_failed_reposts_state.json")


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


def totals():
	s = frappe.db.sql("select ifnull(sum(stock_value_difference), 0) from `tabStock Ledger Entry` where is_cancelled = 0")[0][0]
	g = dict(frappe.db.sql("""select account, ifnull(sum(debit - credit), 0) from `tabGL Entry` where is_cancelled = 0
		and account in (%s, %s) group by account""", (SA, COGS)))
	return {"stock records (cr)": round(float(s) / 1e7, 3), "stock account (cr)": round(float(g.get(SA, 0)) / 1e7, 3),
		"gap (lakh)": round((float(s) - float(g.get(SA, 0))) / 1e5, 2),
		"Cost of Goods Sold (cr)": round(float(g.get(COGS, 0)) / 1e7, 3)}


def failed(docstatus=1):
	return frappe.get_all(RIV, {"status": "Failed", "docstatus": docstatus}, ["name", "voucher_type", "voucher_no",
		"item_code", "warehouse", "posting_date", "recreate_stock_ledgers"], order_by="creation asc")


def has_stock(vt, vn):
	return bool(frappe.db.exists("Stock Ledger Entry", {"voucher_type": vt, "voucher_no": vn, "is_cancelled": 0}))


# ---------------------------------------------------------------- 1, 2: missing fields

def fill_stock_entry_expense():
	rows = frappe.db.sql("""select d.name, d.parent, d.idx, se.company from `tabStock Entry Detail` d
		join `tabStock Entry` se on se.name = d.parent where se.docstatus = 1 and ifnull(d.expense_account, '') = ''""",
		as_dict=True)
	for r in rows:
		acc = frappe.get_cached_value("Company", r.company, "stock_adjustment_account")
		frappe.db.set_value("Stock Entry Detail", r.name, "expense_account", acc, update_modified=False)
	return [[r.parent, r.idx] for r in rows]


# credit note: (unit warehouse it takes the stock back from, the invoice that put the same stock there)
INTERNAL_RETURN = {"CNS/26-27/00003": ("Raw Material U1 - MUPL", "MU/G3/26-27/0041")}


def fill_internal_return_warehouse():
	"""Step 2: the internal credit note's unit warehouse, and the cost rate of the invoice whose stock it takes back."""
	out = []
	for inv, (wh, source) in INTERNAL_RETURN.items():
		if not frappe.db.exists("Sales Invoice", {"name": inv, "docstatus": 1, "is_internal_customer": 1}):
			continue
		qty, value = frappe.db.sql("""select sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry`
			where voucher_type = 'Sales Invoice' and voucher_no = %s and is_cancelled = 0 and actual_qty < 0""", source)[0]
		rate = round(float(value) / float(qty), 6) if qty else None
		frappe.db.sql("""update `tabSales Invoice Item` set target_warehouse = %s where parent = %s
			and ifnull(target_warehouse, '') = ''""", (wh, inv))
		if rate:
			frappe.db.sql("update `tabSales Invoice Item` set incoming_rate = %s where parent = %s", (rate, inv))
		out.append([inv, wh, rate])
	return out


# ---------------------------------------------------------------- 3: Update Stock on, no stock

def update_stock_without_stock():
	return [r[0] for r in frappe.db.sql("""select distinct p.name from `tabSales Invoice` p
		join `tabSales Invoice Item` i on i.parent = p.name join tabItem it on it.name = i.item_code
		where p.docstatus = 1 and p.update_stock = 1 and it.is_stock_item = 1
			and not exists (select 1 from `tabStock Ledger Entry` s where s.voucher_type = 'Sales Invoice'
				and s.voucher_no = p.name and s.is_cancelled = 0)
		order by p.posting_date, p.name""")]


def link_unstocked_invoices(state, commit):
	names = update_stock_without_stock()
	for n in names:
		frappe.db.set_value("Sales Invoice", n, "update_stock", 0, update_modified=False)
		frappe.get_doc("Sales Invoice", n).add_comment("Comment", "Update Stock was switched on after submit, but "
			"this invoice never moved stock. Update Stock set back off; its steel is taken out by a linked Delivery "
			"Note on the clean-up date (Harsh, 16 Dec 2026).")
	b = lpi.link_all({}, commit, invoices=names) if names else {}
	return {"invoices": names, "link": b}


# ---------------------------------------------------------------- 4, 5: rerun

def needs_no_recreate(r):
	if not (r.recreate_stock_ledgers and r.voucher_no):
		return False
	if has_stock(r.voucher_type, r.voucher_no):
		return False
	if r.voucher_type in ("Sales Invoice", "Purchase Invoice"):
		# no stock records now: either Update Stock is off, or the stock could not be taken on its date
		return True
	return False


def rerun(commit):
	from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import repost

	out = {}
	for r in failed():
		d = frappe.get_doc(RIV, r.name)
		if d.status != "Failed":
			out[r.name] = [r.voucher_no or r.item_code, d.status, "already done by an earlier one"]
			continue
		no_recreate = needs_no_recreate(r)
		if no_recreate:
			d.db_set("recreate_stock_ledgers", 0)
		d.restart_reposting()
		if commit:
			frappe.db.commit()
		d = frappe.get_doc(RIV, r.name)
		repost(d)
		if commit:
			frappe.db.commit()
		d.reload()
		err = [line for line in (d.error_log or "").splitlines() if line.strip()]
		out[r.name] = [r.voucher_no or r.item_code, d.status, "without recreating stock records" if no_recreate else "",
			frappe.utils.strip_html(err[-1])[:200] if d.status != "Completed" and err else ""]
	return out


def mark_cancelled():
	names = [r.name for r in failed(docstatus=2)]
	for n in names:
		frappe.db.set_value(RIV, n, "status", "Cancelled", update_modified=False)
	return names


def run(commit=True):
	state = load_state()
	if state.get("done"):
		return state
	state.update(started=str(now_datetime()), before=totals(), failed_before=len(failed()) + len(failed(2)))
	save_state(state)
	try:
		state["1 stock entry expense"] = fill_stock_entry_expense()
		state["2 internal return warehouse"] = fill_internal_return_warehouse()
		if commit:
			frappe.db.commit()
		state["3 invoices without stock"] = link_unstocked_invoices(state, commit)
		state["after 3"] = totals()
		if commit:
			frappe.db.commit()
		save_state(state)
		state["5 rerun"] = rerun(commit)
		state["5 cancelled"] = mark_cancelled()
		state["after"] = totals()
		state["failed after"] = [[r.name, r.voucher_no or r.item_code] for r in failed()]
		state["done"] = str(now_datetime())
		if commit:
			frappe.db.commit()  # nosemgrep: one-off clean-up job, Harsh 16 Dec 2026
	except Exception:
		frappe.db.rollback()
		state["error"] = frappe.get_traceback()[-2000:]
	save_state(state)
	return state


@frappe.whitelist()
def preview():
	"""Counts only; changes nothing."""
	frappe.only_for("System Manager")
	return {"totals": totals(), "failed (submitted)": [[r.name, r.voucher_no or r.item_code] for r in failed()],
		"failed (cancelled)": len(failed(2)), "invoices with Update Stock but no stock": update_stock_without_stock(),
		"state": {k: v for k, v in load_state().items() if k in ("started", "done", "error")}}


@frappe.whitelist()
def start():
	frappe.only_for("System Manager")
	if load_state().get("done"):
		return "already done"
	frappe.enqueue("madhav.madhav.cleanup.fix_failed_reposts.run", queue="long", timeout=3 * 3600, job_id=JOB_ID,
		deduplicate=True)
	return "queued"


@frappe.whitelist()
def status():
	frappe.only_for("System Manager")
	s = load_state()
	b = (s.get("3 invoices without stock") or {}).get("link") or {}
	if b.get("links"):
		b["links"] = b["links"][:20]
	return s
