"""One-off clean-up (Harsh, 16 Dec 2026: "fix the failed revaluations too"): bring every failed stock revaluation
(Repost Item Valuation) to an end, after fixing what made it fail. Rehearsed on the local copy of live of 16 Dec 08:27.

Causes found, and what each step does:
1. A Stock Entry row without an expense account (MUST26-00441, Material Receipt of FGG00001): the row gets the
   company's Stock Adjustment account, which its accounts entry already uses.
2. Two invoices to Unit 1 still flagged "internal customer" (MU/G3/26-27/0041 and its fellow credit note
   CNS/26-27/00003, 21 Apr), from a time the customer was flagged; it no longer is, and every other sale to our own
   units is booked as a normal sale. As internal transfers their revaluation fails (no unit warehouse on the credit
   note) or, for 0041, would put the 1.55 t into Unit 1 a second time (Unit 1 received it on its own Purchase Receipt
   MUPR26-00223). The flag (and 0041's unit warehouse) is cleared on these failed ones only, so they book as normal
   sales: the cost leaves Stock In Hand to Cost of Goods Sold, and the credit note brings it back.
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


def normalise_internal_invoices():
	"""Failed revaluations of Sales Invoices still flagged internal while their customer no longer is: clear the flag
	and the rows' unit warehouse, so the invoice books as the normal sale (or return) every other unit sale is."""
	names = sorted({r.voucher_no for r in failed() if r.voucher_type == "Sales Invoice"})
	out = []
	for n in names:
		si = frappe.db.get_value("Sales Invoice", n, ["is_internal_customer", "customer"], as_dict=True)
		if not si or not si.is_internal_customer or frappe.db.get_value("Customer", si.customer, "is_internal_customer"):
			continue
		frappe.db.set_value("Sales Invoice", n, "is_internal_customer", 0, update_modified=False)
		frappe.db.sql("update `tabSales Invoice Item` set target_warehouse = null where parent = %s", n)
		out.append(n)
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
		state["2 internal invoices"] = normalise_internal_invoices()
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
