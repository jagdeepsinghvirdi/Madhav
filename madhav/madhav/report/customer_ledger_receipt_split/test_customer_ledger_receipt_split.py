# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-160, team feedback 18 (18 Dec 2026): the customer's ledger with a receipt in its parts, as in their
format for MUBA-26-27-03292 (Debtors Cr 24,72,500 against the bank, 2,500 against TDS Receivable, 25,000
against DISCOUNT (PAID)). Team feedback 20 (20 Dec 2026, their "Table 2"): the bank part on one line per invoice
the receipt settles, "Amount INR 680701 against Sales Invoice MU/RM/26-27/3272". Nothing is posted: the report
reads the General Ledger and the Payment Ledger."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, getdate

from madhav.madhav.report.customer_ledger_receipt_split import customer_ledger_receipt_split as report

TDS, DISC, BANK = "TDS Receivable - MUPL", "DISCOUNT (PAID) - MUPL", "03422320006287 - HDFC BANK LTD - MUPL"
DEBTORS, CREDITORS = "Debtors - MUPL", "Creditors - MUPL"


def gl(pe, credit=0, debit=0, against_type=None, against=None, account=DEBTORS, vtype="Payment Entry"):
	return frappe._dict(posting_date="2026-12-18", account=account, debit=debit, credit=credit, voucher_type=vtype,
		voucher_subtype="Receive", voucher_no=pe, against=BANK, against_voucher_type=against_type,
		against_voucher=against, remarks="the Payment Entry's own long remark")


def ple(pe, amount, against_type, against, account=DEBTORS):
	return frappe._dict(voucher_no=pe, account=account, against_voucher_type=against_type, against_voucher_no=against,
		amount=amount)


def receipt(name, payment_type="Receive", paid_from=DEBTORS, paid_to=BANK):
	return {name: frappe._dict(name=name, payment_type=payment_type, paid_from=paid_from, paid_to=paid_to)}


def run(rows, pes, deductions, allocations):
	with patch.object(report, "_deductions", return_value=(pes, deductions)), \
		patch.object(report, "_allocations", return_value=allocations, create=True):
		return report.split_receipts(rows)


def lines(out):
	return [(r["voucher_no"], r["debit"], r["credit"], r["against"], r["remarks"]) for r in out]


class TestSplit(FrappeTestCase):
	def test_the_teams_receipt(self):
		"""MUBA-26-27-03292: three invoices, TDS 2,500 and discount 25,000. ERPNext's allocation to each invoice
		includes the deductions; they come off the last invoice's bank line."""
		pe = "MUBA-26-27-03292"
		refs = [("SI-A", 309750), ("SI-B", 857889), ("SI-C", 1332361)]
		rows = [gl(pe, c, against_type="Sales Invoice", against=si) for si, c in refs]
		rows.insert(0, frappe._dict(posting_date="2026-12-17", account=DEBTORS, debit=2500000, credit=0,
			voucher_type="Sales Invoice", voucher_subtype="Sales Invoice", voucher_no="SI-1", against="Sales",
			against_voucher_type="Sales Invoice", against_voucher="SI-1", remarks="invoice remark"))
		ded = {pe: [frappe._dict(account=TDS, amount=2500), frappe._dict(account=DISC, amount=25000)]}
		out = run(rows, receipt(pe), ded, {pe: [ple(pe, -c, "Sales Invoice", si) for si, c in refs]})
		self.assertEqual(lines(out), [
			("SI-1", 2500000, 0, "Sales", "invoice remark"),
			(pe, 0, 309750, BANK, "Amount INR 309750 against Sales Invoice SI-A"),
			(pe, 0, 857889, BANK, "Amount INR 857889 against Sales Invoice SI-B"),
			(pe, 0, 1304861, BANK, "Amount INR 1304861 against Sales Invoice SI-C "
				"(INR 1332361 settled; INR 27500 by the deduction lines)"),
			(pe, 0, 2500, TDS, None),
			(pe, 0, 25000, DISC, None),
		])
		self.assertEqual(sum(r["credit"] for r in out if r["voucher_no"] == pe), 2500000)

	def test_receipt_against_several_invoices_and_a_journal_with_an_unallocated_part(self):
		"""No deductions: one line per voucher settled, at the allocated amount, and one 'on account' line."""
		pe = "RDCA-1"
		rows = [gl(pe, 680701, against_type="Sales Invoice", against="MU/RM/26-27/3272"),
			gl(pe, 880132, against_type="Sales Invoice", against="MU/RM/26-27/3291"),
			gl(pe, 406755, against_type="Journal Entry", against="RDJV/26-27-03406"),
			gl(pe, 1000.5)]
		alloc = {pe: [ple(pe, -680701, "Sales Invoice", "MU/RM/26-27/3272"),
			ple(pe, -880132, "Sales Invoice", "MU/RM/26-27/3291"),
			ple(pe, -406755, "Journal Entry", "RDJV/26-27-03406"),
			ple(pe, -1000.5, "Payment Entry", pe)]}
		out = run(rows, receipt(pe), {}, alloc)
		self.assertEqual(lines(out), [
			(pe, 0, 680701, BANK, "Amount INR 680701 against Sales Invoice MU/RM/26-27/3272"),
			(pe, 0, 880132, BANK, "Amount INR 880132 against Sales Invoice MU/RM/26-27/3291"),
			(pe, 0, 406755, BANK, "Amount INR 406755 against Journal Entry RDJV/26-27-03406"),
			(pe, 0, 1000.5, BANK, "Amount INR 1000.5 on account (not allocated to an invoice)"),
		])

	def test_deductions_with_an_unallocated_part(self):
		"""Invoices 100 and 200 settled, 50 unallocated, TDS 10 and discount 20: bank 100 + 170 + 50 = 320 received,
		+ 30 deductions = 350, the General Ledger's credit to the customer."""
		pe = "RDCA-2"
		rows = [gl(pe, 100, against_type="Sales Invoice", against="SI-1"),
			gl(pe, 200, against_type="Sales Invoice", against="SI-2"), gl(pe, 50, against_type="Payment Entry", against=pe)]
		alloc = {pe: [ple(pe, -100, "Sales Invoice", "SI-1"), ple(pe, -200, "Sales Invoice", "SI-2"),
			ple(pe, -50, "Payment Entry", pe)]}
		ded = {pe: [frappe._dict(account=TDS, amount=10), frappe._dict(account=DISC, amount=20)]}
		out = run(rows, receipt(pe), ded, alloc)
		self.assertEqual([(r["credit"], r["against"]) for r in out],
			[(100, BANK), (170, BANK), (50, BANK), (10, TDS), (20, DISC)])
		self.assertIn("(INR 200 settled; INR 30 by the deduction lines)", out[1]["remarks"])
		self.assertEqual(out[2]["remarks"], "Amount INR 50 on account (not allocated to an invoice)")
		self.assertEqual(sum(r["credit"] for r in out), 350)

	def test_deductions_larger_than_the_last_invoice(self):
		"""Deductions of 30 against invoices of 100 and 20: the 20 is all deduction, the rest comes off the 100."""
		pe = "RDCA-3"
		rows = [gl(pe, 100, against_type="Sales Invoice", against="SI-1"),
			gl(pe, 20, against_type="Sales Invoice", against="SI-2")]
		alloc = {pe: [ple(pe, -100, "Sales Invoice", "SI-1"), ple(pe, -20, "Sales Invoice", "SI-2")]}
		out = run(rows, receipt(pe), {pe: [frappe._dict(account=TDS, amount=30)]}, alloc)
		self.assertEqual([(r["credit"], r["against"]) for r in out], [(90, BANK), (30, TDS)])
		self.assertEqual(sum(r["credit"] for r in out), 120)

	def test_receipt_matched_to_invoices_later(self):
		"""Payment Reconciliation leaves the General Ledger row 'on account'; the Payment Ledger names the invoices."""
		pe = "MUBA-26-27-00312"
		rows = [gl(pe, 521441)]
		alloc = {pe: [ple(pe, -310420.5, "Payment Entry", pe), ple(pe, -211020.5, "Sales Invoice", "MU/G3/26-27/1001")]}
		out = run(rows, receipt(pe), {}, alloc)
		self.assertEqual(lines(out), [
			(pe, 0, 211020.5, BANK, "Amount INR 211020.5 against Sales Invoice MU/G3/26-27/1001"),
			(pe, 0, 310420.5, BANK, "Amount INR 310420.5 on account (not allocated to an invoice)"),
		])

	def test_credit_note_in_a_receipt_is_a_debit_line(self):
		pe = "RDCA-26-27-02520"
		rows = [gl(pe, debit=2485, against_type="Sales Invoice", against="CNS/RM/2627/0023"),
			gl(pe, 941948, against_type="Sales Invoice", against="MU/RM/26-27/1998")]
		alloc = {pe: [ple(pe, 2485, "Sales Invoice", "CNS/RM/2627/0023"), ple(pe, -941948, "Sales Invoice", "MU/RM/26-27/1998")]}
		out = run(rows, receipt(pe), {}, alloc)
		self.assertEqual(lines(out), [
			(pe, 2485, 0, BANK, "Amount INR 2485 against Sales Invoice CNS/RM/2627/0023"),
			(pe, 0, 941948, BANK, "Amount INR 941948 against Sales Invoice MU/RM/26-27/1998"),
		])

	def test_payment_to_a_supplier(self):
		"""A payable account: the Payment Ledger counts credit as positive; the lines are debits against the bank."""
		pe = "MUPY-1"
		rows = [gl(pe, debit=300, against_type="Purchase Invoice", against="PI-1", account=CREDITORS),
			gl(pe, debit=200, against_type="Purchase Invoice", against="PI-2", account=CREDITORS)]
		alloc = {pe: [ple(pe, -300, "Purchase Invoice", "PI-1", CREDITORS), ple(pe, -200, "Purchase Invoice", "PI-2", CREDITORS)]}
		out = run(rows, receipt(pe, "Pay", paid_from=BANK, paid_to=CREDITORS), {}, alloc)
		self.assertEqual([(r["debit"], r["credit"], r["against"], r["remarks"]) for r in out], [
			(300, 0, BANK, "Amount INR 300 against Purchase Invoice PI-1"),
			(200, 0, BANK, "Amount INR 200 against Purchase Invoice PI-2"),
		])

	def test_without_payment_ledger_rows_the_general_ledgers_vouchers(self):
		pe = "PE-2"
		rows = [gl(pe, 100, against_type="Sales Invoice", against="SI-1"), gl(pe, 200)]
		out = run(rows, receipt(pe), {}, {})
		self.assertEqual([(r["credit"], r["remarks"]) for r in out], [
			(100, "Amount INR 100 against Sales Invoice SI-1"),
			(200, "Amount INR 200 on account (not allocated to an invoice)"),
		])

	def test_other_vouchers_as_in_the_ledger(self):
		rows = [gl("JV-1", 100, vtype="Journal Entry"), gl("JV-1", 200, vtype="Journal Entry")]
		out = run(rows, {}, {}, {})
		self.assertEqual([(r["credit"], r["remarks"]) for r in out],
			[(100, "the Payment Entry's own long remark"), (200, "the Payment Entry's own long remark")])


def _gl_balance(company, party, to_date):
	return flt(frappe.db.sql("""select sum(debit - credit) from `tabGL Entry` where party_type = 'Customer'
		and party = %s and company = %s and is_cancelled = 0 and posting_date <= %s""", (party, company, to_date))[0][0], 2)


class TestRealData(FrappeTestCase):
	def test_balance_is_the_general_ledgers(self):
		pe = frappe.db.sql("""select pe.name, pe.party, pe.posting_date, pe.company, pe.paid_amount, pe.paid_to
			from `tabPayment Entry` pe where pe.docstatus = 1 and pe.payment_type = 'Receive' and pe.party_type = 'Customer'
			and exists (select 1 from `tabPayment Entry Deduction` d where d.parent = pe.name and d.amount > 0)
			order by pe.posting_date desc limit 1""", as_dict=True)
		if not pe:
			self.skipTest("no receipt with deductions on this site")
		pe = pe[0]
		f = {"company": pe.company, "party_type": "Customer", "party": pe.party,
			"from_date": add_days(pe.posting_date, -30), "to_date": pe.posting_date}
		cols, data = report.execute(f)
		self.assertAlmostEqual(flt(data[-1]["balance"], 2), _gl_balance(pe.company, pe.party, pe.posting_date), places=2)
		lines = [r for r in data if r.get("voucher_no") == pe.name]
		ded = frappe.get_all("Payment Entry Deduction", filters={"parent": pe.name, "amount": [">", 0]},
			fields=["account", "amount"], order_by="idx")
		bank = [r for r in lines if r["against"] == pe.paid_to]
		self.assertAlmostEqual(sum(flt(r["credit"]) - flt(r["debit"]) for r in bank), flt(pe.paid_amount), places=2)
		self.assertEqual([(r["against"], flt(r["credit"])) for r in lines[len(bank):]], [(d.account, flt(d.amount)) for d in ded])
		self.assertEqual(getdate(lines[0]["posting_date"]), getdate(pe.posting_date))

	def test_the_teams_table_2(self):
		"""Their example: RDCA-26-27-04231, STP00012, 12-11-2026, against eight invoices."""
		if not frappe.db.exists("Payment Entry", {"name": "RDCA-26-27-04231", "docstatus": 1}):
			self.skipTest("RDCA-26-27-04231 is not on this site")
		company = frappe.db.get_value("Payment Entry", "RDCA-26-27-04231", "company")
		cols, data = report.execute({"company": company, "party": "STP00012", "from_date": "2026-04-01",
			"to_date": "2026-12-31"})
		self.assertAlmostEqual(flt(data[-1]["balance"], 2), _gl_balance(company, "STP00012", "2026-12-31"), places=2)
		expected = [("3272", 680701), ("3291", 880132), ("3332", 733736), ("3348", 684713), ("3349", 1369425),
			("3466", 1031613), ("3467", 1575501), ("3468", 203246)]
		got = [(r["credit"], r["against"], r["remarks"]) for r in data if r.get("voucher_no") == "RDCA-26-27-04231"]
		self.assertEqual(got, [(a, "03422320006287 - HDFC BANK LTD - MUPL",
			f"Amount INR {a} against Sales Invoice MU/RM/26-27/{n}") for n, a in expected])

	def test_every_receipt_adds_up_to_the_general_ledger(self):
		"""Every Payment Entry of the busiest customer: its lines add up to its General Ledger rows."""
		top = frappe.db.sql("""select party, company from `tabGL Entry` where party_type = 'Customer' and is_cancelled = 0
			and voucher_type = 'Payment Entry' group by party, company order by count(*) desc limit 1""", as_dict=True)
		if not top:
			self.skipTest("no receipts on this site")
		party, company = top[0].party, top[0].company
		cols, data = report.execute({"company": company, "party": party, "from_date": "2000-01-01", "to_date": "2099-12-31"})
		self.assertAlmostEqual(flt(data[-1]["balance"], 2), _gl_balance(company, party, "2099-12-31"), places=2)
		sums = {}
		for r in data:
			if r.get("voucher_type") == "Payment Entry":
				sums[r["voucher_no"]] = sums.get(r["voucher_no"], 0) + flt(r["credit"]) - flt(r["debit"])
		for name, amount in frappe.db.sql("""select voucher_no, sum(credit - debit) from `tabGL Entry` where party_type = 'Customer'
			and party = %s and company = %s and is_cancelled = 0 and voucher_type = 'Payment Entry' group by voucher_no""",
			(party, company)):
			self.assertAlmostEqual(sums.get(name, 0), flt(amount), places=2, msg=name)
