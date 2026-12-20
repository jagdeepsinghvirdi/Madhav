# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-160, team feedback 18 (18 Dec 2026): the customer's ledger with a receipt in its parts, as in their
format for MUBA-26-27-03292 (Debtors Cr 24,72,500 against the bank, 2,500 against TDS Receivable, 25,000
against DISCOUNT (PAID)). Nothing is posted: the report reads the General Ledger."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, getdate

from madhav.madhav.report.customer_ledger_receipt_split import customer_ledger_receipt_split as report

TDS, DISC, BANK = "TDS Receivable - MUPL", "DISCOUNT (PAID) - MUPL", "03422320006287 - HDFC BANK LTD - MUPL"


class TestSplit(FrappeTestCase):
	def test_the_teams_receipt(self):
		rows = [frappe._dict(posting_date="2026-12-18", account="Debtors - MUPL", debit=0, credit=c,
			voucher_type="Payment Entry", voucher_subtype="Receive", voucher_no="MUBA-26-27-03292",
			against=f"{BANK}, {TDS}, {DISC}", remarks="")
			for c in (309750, 857889, 1332361)]
		rows.insert(0, frappe._dict(posting_date="2026-12-17", account="Debtors - MUPL", debit=2500000, credit=0,
			voucher_type="Sales Invoice", voucher_subtype="Sales Invoice", voucher_no="SI-1", against="Sales", remarks=""))
		pes = {"MUBA-26-27-03292": frappe._dict(name="MUBA-26-27-03292", payment_type="Receive", paid_from="Debtors - MUPL",
			paid_to=BANK)}
		ded = {"MUBA-26-27-03292": [frappe._dict(account=TDS, amount=2500), frappe._dict(account=DISC, amount=25000)]}
		with patch.object(report, "_deductions", return_value=(pes, ded)):
			out = report.split_receipts(rows)
		self.assertEqual([(r["voucher_no"], r["debit"], r["credit"], r["against"]) for r in out], [
			("SI-1", 2500000, 0, "Sales"),
			("MUBA-26-27-03292", 0, 2472500, BANK),
			("MUBA-26-27-03292", 0, 2500, TDS),
			("MUBA-26-27-03292", 0, 25000, DISC),
		])

	def test_receipt_without_deductions_as_in_the_ledger(self):
		rows = [frappe._dict(posting_date="2026-12-18", account="Debtors - MUPL", debit=0, credit=c,
			voucher_type="Payment Entry", voucher_subtype="Receive", voucher_no="PE-2", against=BANK, remarks="r")
			for c in (100, 200)]
		with patch.object(report, "_deductions", return_value=({}, {})):
			out = report.split_receipts(rows)
		self.assertEqual([r["credit"] for r in out], [100, 200])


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
		gl = flt(frappe.db.sql("""select sum(debit - credit) from `tabGL Entry` where party_type = 'Customer'
			and party = %s and company = %s and is_cancelled = 0 and posting_date <= %s""",
			(pe.party, pe.company, pe.posting_date))[0][0], 2)
		self.assertAlmostEqual(flt(data[-1]["balance"], 2), gl, places=2)
		lines = [r for r in data if r.get("voucher_no") == pe.name]
		self.assertEqual(lines[0]["against"], pe.paid_to)
		self.assertAlmostEqual(flt(lines[0]["credit"]), flt(pe.paid_amount), places=2)
		ded = frappe.get_all("Payment Entry Deduction", filters={"parent": pe.name, "amount": [">", 0]},
			fields=["account", "amount"], order_by="idx")
		self.assertEqual([(r["against"], flt(r["credit"])) for r in lines[1:]], [(d.account, flt(d.amount)) for d in ded])
		self.assertEqual(getdate(lines[0]["posting_date"]), getdate(pe.posting_date))
