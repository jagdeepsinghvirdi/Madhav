# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Customer Ledger (receipt split): a party's ledger with each receipt in its parts (MAD-160).

Team feedback 18 (18 Dec 2026): "when we have to share statement for reconciliation with other party then
this entry will be tough to explain" (the General Ledger shows a receipt with TDS and discount as one credit
of the whole amount settled). Their format (MUBA-26-27-03292):

    Debtors - MUPL   Cr 24,72,500   against HDFC BANK
    Debtors - MUPL   Cr      2,500  against TDS Receivable - MUPL
    Debtors - MUPL   Cr     25,000  against DISCOUNT (PAID) - MUPL

This report reads the party's General Ledger rows as they are; only a Payment Entry with deductions is shown
as one line for the bank (what was received or paid) and one line per deduction account, against that
account. The amounts add up to the ledger's own figure, so the balance is the General Ledger's. Nothing is
posted or changed.
"""

from collections import OrderedDict

import frappe
from frappe import _
from frappe.utils import flt, getdate


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not (filters.get("company") and filters.get("party") and filters.get("from_date") and filters.get("to_date")):
		return get_columns(), []
	if getdate(filters.from_date) > getdate(filters.to_date):
		frappe.throw(_("From Date must be before To Date"))
	filters.party_type = filters.get("party_type") or "Customer"
	return get_columns(), get_data(filters)


def _conditions(filters):
	cond = ["gle.company = %(company)s", "gle.party_type = %(party_type)s", "gle.party = %(party)s",
		"gle.is_cancelled = 0"]
	if filters.get("account"):
		cond.append("gle.account = %(account)s")
	return " and ".join(cond)


def get_data(filters):
	cond = _conditions(filters)
	opening = flt(
		frappe.db.sql(
			f"select sum(gle.debit - gle.credit) from `tabGL Entry` gle where {cond} and gle.posting_date < %(from_date)s",
			filters,
		)[0][0]
	)
	rows = frappe.db.sql(
		f"""select gle.posting_date, gle.account, gle.debit, gle.credit, gle.voucher_type, gle.voucher_subtype,
			gle.voucher_no, gle.against, gle.remarks
		from `tabGL Entry` gle
		where {cond} and gle.posting_date between %(from_date)s and %(to_date)s
		order by gle.posting_date, gle.creation, gle.name""",
		filters,
		as_dict=True,
	)
	lines = split_receipts(rows)

	out = [{"account": _("Opening"), "debit": opening if opening > 0 else 0, "credit": -opening if opening < 0 else 0,
		"balance": opening, "bold": 1}]
	balance, total_debit, total_credit = opening, 0.0, 0.0
	for r in lines:
		balance += flt(r["debit"]) - flt(r["credit"])
		total_debit += flt(r["debit"])
		total_credit += flt(r["credit"])
		r["balance"] = balance
		out.append(r)
	out.append({"account": _("Total"), "debit": total_debit, "credit": total_credit, "bold": 1})
	out.append({"account": _("Closing (Opening + Total)"), "debit": balance if balance > 0 else 0,
		"credit": -balance if balance < 0 else 0, "balance": balance, "bold": 1})
	return out


def _deductions(payment_entries):
	if not payment_entries:
		return {}, {}
	pes = {
		p.name: p
		for p in frappe.get_all(
			"Payment Entry",
			filters={"name": ["in", list(payment_entries)]},
			fields=["name", "payment_type", "paid_from", "paid_to"],
		)
	}
	deductions = {}
	for d in frappe.get_all(
		"Payment Entry Deduction",
		filters={"parent": ["in", list(payment_entries)], "parenttype": "Payment Entry"},
		fields=["parent", "account", "amount"],
		order_by="idx asc",
	):
		if flt(d.amount):
			deductions.setdefault(d.parent, []).append(d)
	return pes, deductions


def split_receipts(rows):
	"""GL rows in order; the party rows of a Payment Entry with deductions become one bank line plus one line
	per deduction account (per party account), summing to the same amount."""
	pes, deductions = _deductions({r.voucher_no for r in rows if r.voucher_type == "Payment Entry"})
	grouped = OrderedDict()
	for r in rows:
		if r.voucher_type == "Payment Entry" and r.voucher_no in deductions:
			key = ("split", r.voucher_no, r.account)
		else:
			key = ("row", len(grouped))
		g = grouped.setdefault(key, {"first": r, "debit": 0.0, "credit": 0.0})
		g["debit"] += flt(r.debit)
		g["credit"] += flt(r.credit)

	out = []
	for key, g in grouped.items():
		r = g["first"]
		base = {"posting_date": r.posting_date, "account": r.account, "voucher_type": r.voucher_type,
			"voucher_subtype": r.voucher_subtype, "voucher_no": r.voucher_no}
		if key[0] == "row":
			out.append(dict(base, debit=flt(r.debit), credit=flt(r.credit), against=r.against, remarks=r.remarks))
			continue
		pe = pes.get(r.voucher_no) or frappe._dict()
		bank = pe.paid_to if pe.payment_type == "Receive" else pe.paid_from
		net = g["credit"] - g["debit"]  # > 0: the party is credited (a receipt)
		sign = 1 if net >= 0 else -1
		parts = [(d.account, sign * flt(d.amount)) for d in deductions[r.voucher_no]]
		parts.insert(0, (bank, net - sum(a for _acc, a in parts)))
		for account, amount in parts:
			if not flt(amount, 2):
				continue
			out.append(dict(base, debit=-amount if amount < 0 else 0, credit=amount if amount > 0 else 0,
				against=account, remarks=None))
	return out


def get_columns():
	return [
		{"label": _("Posting Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 100},
		{"label": _("Account"), "fieldname": "account", "fieldtype": "Link", "options": "Account", "width": 160},
		{"label": _("Debit (INR)"), "fieldname": "debit", "fieldtype": "Currency", "width": 120},
		{"label": _("Credit (INR)"), "fieldname": "credit", "fieldtype": "Currency", "width": 120},
		{"label": _("Balance (INR)"), "fieldname": "balance", "fieldtype": "Currency", "width": 130},
		{"label": _("Voucher Type"), "fieldname": "voucher_type", "fieldtype": "Data", "width": 120},
		{"label": _("Voucher Subtype"), "fieldname": "voucher_subtype", "fieldtype": "Data", "width": 110},
		{"label": _("Voucher No"), "fieldname": "voucher_no", "fieldtype": "Dynamic Link", "options": "voucher_type",
			"width": 160},
		{"label": _("Against Account"), "fieldname": "against", "fieldtype": "Data", "width": 220},
		{"label": _("Remarks"), "fieldname": "remarks", "fieldtype": "Data", "width": 200},
	]
