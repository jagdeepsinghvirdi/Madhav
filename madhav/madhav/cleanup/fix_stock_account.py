"""One-off clean-up (Harsh, 16 Dec 2026: "Go ahead with the stock reconciliation too"): make the stock records and the
Stock In Hand account agree where a voucher's two sides disagree.

1. Phantom stock of rate-difference credit notes. CNS/G3/2627/0005-0017 (Associated Power Structures, 28 May 2026) are
   credit notes "due to rate difference", entered with the full quantity of their invoices. Update Stock was switched on
   and off again after submit, so 511.4 t of FGG00001 came back into Finished Good (GI) U3 in the stock records that
   never came back (0005 is cancelled; 0008-0017 have Update Stock off and no stock in the accounts). 0006 and 0007 still
   had Update Stock on, so their accounts also took the "return" off Cost of Goods Sold. The stock rows are cancelled,
   0006 / 0007 get Update Stock off, and the item's valuation is recalculated from 28 May.
2. Accounts rebuilt from the stock records for submitted Delivery Notes and Sales Invoices whose Stock In Hand entry
   differs from their stock value (later revaluations that never reached the accounts, because ERPNext's own rebuild
   skips a voucher whose cost centre changed; invoice rows without an expense account). Internal transfers to our own
   units are left (listed).

Left for accounts to decide (listed in the state): Purchase Invoices that post to Stock In Hand without stock records.
Whitelisted for System Manager: preview(), start(), status(). Take a backup first.
"""
import json
import os

import frappe
from frappe.utils import now_datetime

SA = "Stock In Hand - MUPL"
COGS = "Cost of Goods Sold - MUPL"
PHANTOM = [f"CNS/G3/2627/{n:04d}" for n in range(5, 18)]
UPDATE_STOCK_OFF = ["CNS/G3/2627/0006", "CNS/G3/2627/0007"]
PHANTOM_FROM = "2026-05-28"
JOB_ID = "madhav_fix_stock_account"


def _state_path():
	return frappe.get_site_path("private", "files", "fix_stock_account_state.json")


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
	g = frappe.db.sql("select ifnull(sum(debit - credit), 0) from `tabGL Entry` where is_cancelled = 0 and account = %s", SA)[0][0]
	c = frappe.db.sql("select ifnull(sum(debit - credit), 0) from `tabGL Entry` where is_cancelled = 0 and account = %s", COGS)[0][0]
	return {"stock records (cr)": round(float(s) / 1e7, 3), "stock account (cr)": round(float(g) / 1e7, 3),
		"gap (lakh)": round((float(s) - float(g)) / 1e5, 2), "Cost of Goods Sold (cr)": round(float(c) / 1e7, 3)}


def mismatches():
	"""(voucher type, voucher no, stock value minus stock-account amount), largest first."""
	rows = frappe.db.sql("""select v.voucher_type, v.voucher_no, round(v.sle - ifnull(g.gl, 0), 2) diff from
		(select voucher_type, voucher_no, sum(stock_value_difference) sle from `tabStock Ledger Entry`
			where is_cancelled = 0 group by voucher_type, voucher_no) v
		left join (select voucher_type, voucher_no, sum(debit - credit) gl from `tabGL Entry`
			where is_cancelled = 0 and account = %(sa)s group by voucher_type, voucher_no) g
			on g.voucher_type = v.voucher_type and g.voucher_no = v.voucher_no
		having abs(diff) > 1""", {"sa": SA})
	gl_only = frappe.db.sql("""select g.voucher_type, g.voucher_no, round(-sum(g.debit - g.credit), 2) diff
		from `tabGL Entry` g where g.is_cancelled = 0 and g.account = %(sa)s and not exists (select 1 from `tabStock Ledger Entry` s
			where s.voucher_type = g.voucher_type and s.voucher_no = g.voucher_no and s.is_cancelled = 0)
		group by g.voucher_type, g.voucher_no having abs(diff) > 1""", {"sa": SA})
	return sorted([tuple(r) for r in rows] + [tuple(r) for r in gl_only], key=lambda r: -abs(r[2]))


def remove_phantom():
	"""Cancel the stock rows of the rate-difference credit notes and recalculate the item from 28 May."""
	from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import repost
	from erpnext.stock.stock_balance import repost_stock

	rows = frappe.db.sql("""select name, item_code, warehouse, actual_qty, stock_value_difference, serial_and_batch_bundle
		from `tabStock Ledger Entry` where voucher_type = 'Sales Invoice' and voucher_no in %(v)s and is_cancelled = 0""",
		{"v": PHANTOM}, as_dict=True)
	out = {"rows": len(rows), "t": round(sum(r.actual_qty for r in rows), 3),
		"value (lakh)": round(sum(r.stock_value_difference for r in rows) / 1e5, 2), "reposts": {}}
	if not rows:
		return out
	if any(r.serial_and_batch_bundle for r in rows):
		frappe.throw("A phantom stock row has a batch bundle: stop and check.")
	for v in UPDATE_STOCK_OFF:
		frappe.db.set_value("Sales Invoice", v, "update_stock", 0, update_modified=False)
	frappe.db.sql("update `tabStock Ledger Entry` set is_cancelled = 1 where name in %(n)s", {"n": [r.name for r in rows]})
	for item, wh in sorted({(r.item_code, r.warehouse) for r in rows}):
		rp = frappe.get_doc({"doctype": "Repost Item Valuation", "based_on": "Item and Warehouse", "item_code": item,
			"warehouse": wh, "posting_date": PHANTOM_FROM, "posting_time": "00:00:00",
			"company": frappe.db.get_value("Warehouse", wh, "company"), "allow_negative_stock": 1})
		rp.flags.ignore_permissions = True
		rp.insert()
		rp.submit()
		repost(rp)
		repost_stock(item, wh)
		out["reposts"][rp.name] = frappe.db.get_value("Repost Item Valuation", rp.name, "status")
	return out


def rebuild_accounts():
	"""Rebuild the accounts entries of each mismatched Delivery Note / Sales Invoice from its stock records."""
	from erpnext.accounts.general_ledger import toggle_debit_credit_if_negative
	from erpnext.accounts.utils import _delete_accounting_ledger_entries
	from erpnext.stock import get_warehouse_account_map

	out = {"fixed": [], "left": [], "errors": []}
	wam = {}
	for vt, vn, diff in mismatches():
		if vt not in ("Delivery Note", "Sales Invoice"):
			continue
		d = frappe.get_doc(vt, vn)
		has_stock = frappe.db.exists("Stock Ledger Entry", {"voucher_type": vt, "voucher_no": vn, "is_cancelled": 0})
		if d.docstatus != 1 or d.get("is_internal_customer") or not (has_stock or vn in UPDATE_STOCK_OFF):
			out["left"].append((vt, vn, diff, "internal transfer" if d.get("is_internal_customer") else "no stock rows"))
			continue
		frappe.db.savepoint("fix_stock_account")
		try:
			for i in d.items:
				if i.meta.has_field("expense_account") and not i.get("expense_account"):
					i.db_set("expense_account", COGS, update_modified=False)
			if d.company not in wam:
				wam[d.company] = get_warehouse_account_map(d.company)
			expected = toggle_debit_credit_if_negative(d.get_gl_entries(wam[d.company]))
			_delete_accounting_ledger_entries(vt, vn)
			d.make_gl_entries(gl_entries=expected, from_repost=True)
			out["fixed"].append((vt, vn, diff, str(d.posting_date)))
		except Exception as e:
			frappe.db.rollback(save_point="fix_stock_account")
			out["errors"].append((vt, vn, diff, repr(e)[:200]))
	return out


def run(commit=True):
	state = load_state()
	if state.get("done"):
		return state
	state.update(started=str(now_datetime()), before=totals())
	save_state(state)
	try:
		state["1 phantom"] = remove_phantom()
		state["after 1"] = totals()
		state["2 rebuild"] = rebuild_accounts()
		state["after"] = totals()
		state["left for accounts"] = [r for r in mismatches()]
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
	m = mismatches()
	phantom = frappe.db.sql("""select count(*), ifnull(sum(actual_qty), 0), ifnull(sum(stock_value_difference), 0)
		from `tabStock Ledger Entry` where voucher_type = 'Sales Invoice' and voucher_no in %(v)s and is_cancelled = 0""",
		{"v": PHANTOM})[0]
	by_type = {}
	for vt, vn, diff in m:
		k = by_type.setdefault(vt, [0, 0.0])
		k[0] += 1
		k[1] = round(k[1] + float(diff) / 1e5, 2)
	return {"totals": totals(), "mismatched vouchers (count, lakh)": by_type,
		"phantom rows, t, lakh": [phantom[0], round(float(phantom[1]), 3), round(float(phantom[2]) / 1e5, 2)],
		"state": {k: v for k, v in load_state().items() if k in ("started", "done", "error")}}


@frappe.whitelist()
def start():
	frappe.only_for("System Manager")
	if load_state().get("done"):
		return "already done"
	frappe.enqueue("madhav.madhav.cleanup.fix_stock_account.run", queue="long", timeout=3 * 3600, job_id=JOB_ID,
		deduplicate=True)
	return "queued"


@frappe.whitelist()
def status():
	frappe.only_for("System Manager")
	s = load_state()
	if "2 rebuild" in s:
		r = s["2 rebuild"]
		s["2 rebuild"] = {"fixed": len(r["fixed"]), "left": r["left"], "errors": r["errors"]}
	if "left for accounts" in s:
		s["left for accounts"] = {"count": len(s["left for accounts"]),
			"lakh": round(sum(float(x[2]) for x in s["left for accounts"]) / 1e5, 2), "largest": s["left for accounts"][:15]}
	return s
