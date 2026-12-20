# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Customer Ledger Receipt Split: a party's ledger with each receipt in its parts (MAD-160).

Team feedback 18 (18 Dec 2026): "when we have to share statement for reconciliation with other party then
this entry will be tough to explain" (the General Ledger shows a receipt with TDS and discount as one credit
of the whole amount settled). Their format (MUBA-26-27-03292):

    Debtors - MUPL   Cr 24,72,500   against HDFC BANK
    Debtors - MUPL   Cr      2,500  against TDS Receivable - MUPL
    Debtors - MUPL   Cr     25,000  against DISCOUNT (PAID) - MUPL

This report reads the party's General Ledger rows as they are; only a Payment Entry is shown in its parts:
one line per voucher it settles (team feedback 20, their "Table 2": "Amount INR 680701 against Sales Invoice
MU/RM/26-27/3272", against the bank), one line for any unallocated part, and one line per deduction account,
against that account. The amounts add up to the ledger's own figure, so the balance is the General Ledger's.
Nothing is posted or changed.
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
			gle.voucher_no, gle.against, gle.against_voucher_type, gle.against_voucher, gle.remarks
		from `tabGL Entry` gle
		where {cond} and gle.posting_date between %(from_date)s and %(to_date)s
		order by gle.posting_date, gle.creation, gle.name""",
		filters,
		as_dict=True,
	)
	lines = split_receipts(rows, frappe.get_cached_value("Company", filters.company, "default_currency") or "INR")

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


def _allocations(payment_entries):
	"""What each Payment Entry settles, from the Payment Ledger (MAD-160, feedback 20): the live allocation rows
	(delinked = 0), in the order they were made. A receipt matched to invoices later through Payment
	Reconciliation keeps its General Ledger row "on account" but its Payment Ledger rows name the invoices."""
	if not payment_entries:
		return {}
	out = {}
	for p in frappe.get_all(
		"Payment Ledger Entry",
		filters={"voucher_type": "Payment Entry", "voucher_no": ["in", list(payment_entries)], "delinked": 0},
		fields=["voucher_no", "account", "against_voucher_type", "against_voucher_no", "amount"],
		order_by="creation asc, name asc",
	):
		out.setdefault(p.voucher_no, []).append(p)
	return out


def _num(amount):
	"""An amount as ERPNext writes it in a Payment Entry's remarks: 680701, 1304861.5."""
	return ("%.2f" % abs(flt(amount, 2))).rstrip("0").rstrip(".")


def split_receipts(rows, currency="INR"):
	"""GL rows in order. The party rows of each Payment Entry (per party account) become:
	- one line per voucher it settles (Credit = the amount settled, against the bank, Remarks "Amount INR x
	  against Sales Invoice y"), as its Payment Ledger records them;
	- one line for any part not allocated to a voucher ("on account");
	- one line per deduction account (TDS, discount), against that account.
	ERPNext's allocation to a voucher includes the deductions, so the deductions are taken off the bank lines,
	starting from the last voucher settled (the earlier ones keep their full amount). All lines of a receipt add up
	to the General Ledger's own figure for it, so the running balance is the General Ledger's."""
	pe_names = {r.voucher_no for r in rows if r.voucher_type == "Payment Entry"}
	pes, deductions = _deductions(pe_names)
	allocations = _allocations(pe_names)
	grouped = OrderedDict()
	for r in rows:
		if r.voucher_type == "Payment Entry" and r.voucher_no in pes:
			key = ("split", r.voucher_no, r.account)
		else:
			key = ("row", len(grouped))
		g = grouped.setdefault(key, {"first": r, "rows": [], "debit": 0.0, "credit": 0.0})
		g["rows"].append(r)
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
		pe = pes[r.voucher_no]
		bank = (pe.paid_to if pe.payment_type == "Receive" else pe.paid_from) or r.against
		for against, amount, remarks in _payment_lines(
			r.voucher_no, g, [p for p in allocations.get(r.voucher_no, []) if p.account == r.account],
			deductions.get(r.voucher_no, []), bank, currency,
		):
			if not flt(amount, 2):
				continue
			out.append(dict(base, debit=-amount if amount < 0 else 0, credit=amount if amount > 0 else 0,
				against=against, remarks=remarks))
	return out


def _payment_lines(pe_name, g, ple_rows, deductions, bank, currency):
	"""(against, credit amount, remarks) for the party rows of one Payment Entry; negative credit = debit."""
	net = flt(g["credit"] - g["debit"], 2)  # > 0: the party is credited (a receipt)
	sign = 1 if net >= 0 else -1

	# what was settled, per voucher, in the order of the Payment Ledger (credit to the party > 0)
	ple_total = flt(sum(flt(p.amount) for p in ple_rows), 2)
	if ple_rows and ple_total == -net:
		source = [(p.against_voucher_type, p.against_voucher_no, -flt(p.amount)) for p in ple_rows]
	elif ple_rows and ple_total == net:  # a payable account: the Payment Ledger counts credit as positive
		source = [(p.against_voucher_type, p.against_voucher_no, flt(p.amount)) for p in ple_rows]
	else:  # no Payment Ledger rows that match: what the General Ledger rows name
		source = [(x.get("against_voucher_type"), x.get("against_voucher"), flt(x.credit) - flt(x.debit))
			for x in g["rows"]]
	settled, on_account = OrderedDict(), 0.0
	for vtype, vno, amount in source:
		if not vno or vno == pe_name:
			on_account += amount
		else:
			settled[(vtype, vno)] = settled.get((vtype, vno), 0.0) + amount
	lines = [[vtype, vno, amount, amount] for (vtype, vno), amount in settled.items()]  # type, no, full, bank part

	# the deductions are part of what was settled: take them off the bank lines, last voucher first
	ded = [(d.account, sign * flt(d.amount)) for d in deductions]
	left = sign * sum(a for _acc, a in ded)  # in the receipt's own direction
	for line in reversed(lines):
		if left <= 0:
			break
		part = sign * line[3]
		if part > 0:
			take = min(part, left)
			line[3] -= sign * take
			left -= take
	if left > 0 and sign * on_account > 0:
		take = min(sign * on_account, left)
		on_account -= sign * take
		left -= take

	# exactly the General Ledger's figure: whatever is left over (rounding, a negative deduction) goes on the
	# last bank line
	bank_lines = [[bank, line[3], line] for line in lines]
	if flt(on_account, 2) or not bank_lines:
		bank_lines.append([bank, on_account, None])
	bank_lines[-1][1] += net - sum(b[1] for b in bank_lines) - sum(a for _acc, a in ded)

	result = []
	for against, amount, line in bank_lines:
		amount = flt(amount, 2)
		if line is None:
			remarks = _("Amount {0} {1} on account (not allocated to an invoice)").format(currency, _num(amount))
		else:
			remarks = _("Amount {0} {1} against {2} {3}").format(currency, _num(amount), line[0], line[1])
			if flt(amount, 2) != flt(line[2], 2):
				remarks += " " + _("({0} {1} settled; {0} {2} by the deduction lines)").format(
					currency, _num(line[2]), _num(line[2] - amount))
		result.append((against, amount, remarks))
	result.extend((account, flt(amount, 2), None) for account, amount in ded)
	return result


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
