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
from frappe.utils import add_days, flt, formatdate, getdate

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


def run(rows, pes, deductions, allocations, invoice_remarks=None, **options):
	with patch.object(report, "_deductions", return_value=(pes, deductions)), \
		patch.object(report, "_allocations", return_value=allocations, create=True), \
		patch.object(report, "_invoice_remarks", return_value=invoice_remarks or {}, create=True):
		return report.split_receipts(rows, **options)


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
		out = run(rows, receipt(pe), ded, {pe: [ple(pe, -c, "Sales Invoice", si) for si, c in refs]},
			{"SI-1": "MU-SO26-00001"})
		self.assertEqual(lines(out), [
			("SI-1", 2500000, 0, "Sales", "MU-SO26-00001"),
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


def si_gl(name, debit=0, credit=0, remarks="GAGANDEEP 96758-72354", subtype="Sales Invoice"):
	return frappe._dict(posting_date="2026-04-08", account=DEBTORS, debit=debit, credit=credit,
		voucher_type="Sales Invoice", voucher_subtype=subtype, voucher_no=name, against="Sales - MUPL",
		against_voucher_type="Sales Invoice", against_voucher=name, remarks=remarks)


class TestInvoiceRemarks(FrappeTestCase):
	"""Team feedback 21 (21 Dec 2026), MAD-160 Table 1: on an invoice line the Remarks show the Sales Order, on a
	credit note the original invoice; never the driver's name and phone that the invoice's own remarks hold."""

	def test_invoice_and_credit_note_lines_never_show_their_own_remarks(self):
		pe = "RDCA-9"
		rows = [si_gl("MU/RM/26-27/0065", debit=2533918),
			si_gl("CNS/RM/2627/0009", credit=996581, remarks="No Remarks", subtype="Credit Note"),
			si_gl("MU/RM/26-27/2509", debit=653430, remarks="No Remarks"),
			gl("JV-1", 100, vtype="Journal Entry"),
			gl(pe, 2533918, against_type="Sales Invoice", against="MU/RM/26-27/0065")]
		out = run(rows, receipt(pe), {}, {pe: [ple(pe, -2533918, "Sales Invoice", "MU/RM/26-27/0065")]},
			{"MU/RM/26-27/0065": "MU-SO26-00479, MU-SO26-00550", "CNS/RM/2627/0009": "MU/RM/26-27/0842"})
		self.assertEqual([r["remarks"] for r in out], [
			"MU-SO26-00479, MU-SO26-00550",
			"MU/RM/26-27/0842",
			"",  # nothing found: empty, not the invoice's own remarks
			"the Payment Entry's own long remark",  # a journal stays as in the ledger
			"Amount INR 2533918 against Sales Invoice MU/RM/26-27/0065",  # receipts as before
		])
		self.assertEqual([(r["debit"], r["credit"]) for r in out[:3]], [(2533918, 0), (0, 996581), (653430, 0)])

	def test_remark_rules(self):
		d = frappe._dict
		remark = report.invoice_remark
		self.assertEqual(remark(d(is_return=1, return_against="MU/RM/26-27/0842", po_no="6182854")), "MU/RM/26-27/0842")
		self.assertEqual(remark(d(is_return=1, return_against=None)), "")
		self.assertEqual(remark(d(is_return=0, po_no="6182854", po_date="2026-04-03"),
			["MU-SO26-00464", "MU-SO26-00479", "MU-SO26-00464", None]), "MU-SO26-00464, MU-SO26-00479")
		self.assertEqual(remark(d(is_return=0, po_no=" 127108964,", po_date="2026-10-03")),
			"Against Customer Order 127108964 dated " + formatdate("2026-10-03"))
		self.assertEqual(remark(d(is_return=0, po_no="6182854", po_date=None)), "Against Customer Order 6182854")
		self.assertEqual(remark(d(is_return=0, po_no="", po_date=None), [], ["5250420", "5250420", ""]),
			"Against Customer Order 5250420")
		self.assertEqual(remark(d(is_return=0, po_no="", po_date=None, remarks="AKASHDEEP 9873597988")), "")

	def test_lookup_sales_order_from_lines_then_delivery_notes(self):
		"""SI-1: Sales Order on its lines. SI-2: none on its lines; the Delivery Note line it was billed from.
		SI-3: a note named without its line: every Sales Order of that note. SI-4: nothing linked."""
		d = frappe._dict
		data = {
			"Sales Invoice": [d(name="SI-1", is_return=0, po_no="P1", po_date=None),
				d(name="SI-2", is_return=0, po_no="P2", po_date=None),
				d(name="SI-3", is_return=0, po_no="", po_date=None),
				d(name="SI-4", is_return=0, po_no="", po_date=None),
				d(name="CN-1", is_return=1, return_against="SI-1", po_no="", po_date=None)],
			"Sales Invoice Item": [
				d(parent="SI-1", sales_order="SO-B", delivery_note="DN-1", dn_detail="dni-1", order_no=None),
				d(parent="SI-1", sales_order="SO-A", delivery_note=None, dn_detail=None, order_no=None),
				d(parent="SI-1", sales_order="SO-B", delivery_note=None, dn_detail=None, order_no=None),
				d(parent="SI-2", sales_order=None, delivery_note="DN-2", dn_detail="dni-2", order_no=None),
				d(parent="SI-3", sales_order=None, delivery_note="DN-3", dn_detail=None, order_no=None),
				d(parent="SI-4", sales_order=None, delivery_note=None, dn_detail=None, order_no=None),
				d(parent="CN-1", sales_order="SO-B", delivery_note=None, dn_detail=None, order_no=None)],
			"Delivery Note Item": [d(name="dni-2", parent="DN-2", against_sales_order="SO-C"),
				d(name="dni-3a", parent="DN-3", against_sales_order="SO-D"),
				d(name="dni-3b", parent="DN-3", against_sales_order="SO-E"),
				d(name="dni-3c", parent="DN-3", against_sales_order=None)],
		}
		calls = []

		def fake_get_all(doctype, *args, **kwargs):
			calls.append((doctype, kwargs.get("filters"), kwargs.get("or_filters")))
			return data[doctype]

		frappe.get_meta("Sales Invoice Item")  # read before get_all is replaced (empty cache after a restore)
		with patch.object(report.frappe, "get_all", side_effect=fake_get_all):
			got = report._invoice_remarks(["SI-1", "SI-2", "SI-3", "SI-4", "CN-1"])
		self.assertEqual(got, {"SI-1": "SO-B, SO-A", "SI-2": "SO-C", "SI-3": "SO-D, SO-E", "SI-4": "", "CN-1": "SI-1"})
		dn_call = [c for c in calls if c[0] == "Delivery Note Item"][0]
		self.assertEqual(sorted(dn_call[2]["name"][1]), ["dni-2"])  # SI-1's note is not read: it has its own orders
		self.assertEqual(sorted(dn_call[2]["parent"][1]), ["DN-3"])

	def test_no_invoices_no_lookup(self):
		with patch.object(report.frappe, "get_all", side_effect=AssertionError("no query expected")):
			self.assertEqual(report._invoice_remarks(set()), {})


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


	def test_the_teams_table_1(self):
		"""Team feedback 20/21, Table 1 (STP00012): invoice lines show the order, credit notes the original invoice,
		never the driver's name and phone; the receipt lines of RDCA-26-27-04231 stay as they were."""
		needed = ["MU/RM/26-27/0065", "CNS/RM/2627/0009", "CNS/G3/2627/0058"]
		if not all(frappe.db.exists("Sales Invoice", {"name": n, "docstatus": 1}) for n in needed):
			self.skipTest("the team's Table 1 invoices are not on this site")
		company = frappe.db.get_value("Sales Invoice", "MU/RM/26-27/0065", "company")
		cols, data = report.execute({"company": company, "party": "STP00012", "from_date": "2026-04-01",
			"to_date": "2026-12-31"})
		got = {r["voucher_no"]: r["remarks"] for r in data if r.get("voucher_type") == "Sales Invoice"}
		po_date = frappe.db.get_value("Sales Invoice", "MU/RM/26-27/0065", "po_date")
		self.assertEqual(got["MU/RM/26-27/0065"], f"Against Customer Order 6182854 dated {formatdate(po_date)}")
		self.assertEqual(got["CNS/RM/2627/0009"], frappe.db.get_value("Sales Invoice", "CNS/RM/2627/0009", "return_against"))
		self.assertEqual(got["CNS/G3/2627/0058"], frappe.db.get_value("Sales Invoice", "CNS/G3/2627/0058", "return_against"))
		for name, remarks in got.items():
			own = frappe.db.get_value("Sales Invoice", name, "remarks")
			if own and not own.startswith("Against Customer Order"):
				self.assertNotEqual(remarks, own, name)
			self.assertNotEqual(remarks, "No Remarks", name)
		with_so = frappe.db.sql("""select si.name from `tabSales Invoice` si where si.customer = 'STP00012'
			and si.docstatus = 1 and si.is_return = 0 and si.posting_date between '2026-04-01' and '2026-12-31'
			and exists (select 1 from `tabSales Invoice Item` i where i.parent = si.name and ifnull(i.sales_order, '') != '')
			order by si.posting_date desc limit 1""")
		if with_so:
			sos = frappe.get_all("Sales Invoice Item", filters={"parent": with_so[0][0], "sales_order": ["is", "set"]},
				pluck="sales_order", order_by="idx")
			self.assertEqual(got[with_so[0][0]], ", ".join(dict.fromkeys(sos)))
		self.assertTrue(all(r["remarks"].startswith("Amount INR ") for r in data
			if r.get("voucher_no") == "RDCA-26-27-04231"))

	def test_every_invoice_line_of_the_busiest_customer(self):
		"""Every Sales Invoice line: its Sales Order(s) when its lines have one, the original invoice for a credit
		note, never the invoice's own remarks unless they are ERPNext's 'Against Customer Order'."""
		top = frappe.db.sql("""select customer, company from `tabSales Invoice` where docstatus = 1
			group by customer, company order by count(*) desc limit 1""", as_dict=True)
		if not top:
			self.skipTest("no invoices on this site")
		cols, data = report.execute({"company": top[0].company, "party": top[0].customer, "from_date": "2000-01-01",
			"to_date": "2099-12-31"})
		lines = {r["voucher_no"]: r["remarks"] for r in data if r.get("voucher_type") == "Sales Invoice"}
		heads = {h.name: h for h in frappe.get_all("Sales Invoice", filters={"name": ["in", list(lines)]},
			fields=["name", "is_return", "return_against", "remarks"])}
		sos = {}
		for i in frappe.get_all("Sales Invoice Item", filters={"parent": ["in", list(lines)], "sales_order": ["is", "set"]},
			fields=["parent", "sales_order"], order_by="parent, idx"):
			sos.setdefault(i.parent, []).append(i.sales_order)
		for name, remarks in lines.items():
			h = heads[name]
			if h.is_return:
				self.assertEqual(remarks, h.return_against or "", name)
			elif name in sos:
				self.assertEqual(remarks, ", ".join(dict.fromkeys(sos[name])), name)
			elif h.remarks and not h.remarks.startswith("Against Customer Order"):
				self.assertNotEqual(remarks, h.remarks, name)


class TestOneLinePerReceipt(FrappeTestCase):
	"""Team feedback 22 (22 Dec 2026): "add an option to consolidate receipts that are currently split within each
	receipt voucher. In the consolidated entry, the Remarks field should list the references of all invoices"."""

	def test_invoices_on_one_line_deductions_on_their_own(self):
		pe = "MUBA-26-27-03292"
		refs = [("SI-A", 309750), ("SI-B", 857889), ("SI-C", 1332361)]
		rows = [gl(pe, c, against_type="Sales Invoice", against=si) for si, c in refs]
		ded = {pe: [frappe._dict(account=TDS, amount=2500), frappe._dict(account=DISC, amount=25000)]}
		alloc = {pe: [ple(pe, -c, "Sales Invoice", si) for si, c in refs]}
		out = run(rows, receipt(pe), ded, alloc, one_line=True)
		self.assertEqual(lines(out), [
			(pe, 0, 2472500, BANK, "Amount INR 2472500 against Sales Invoice SI-A, SI-B, SI-C"),
			(pe, 0, 2500, TDS, None),
			(pe, 0, 25000, DISC, None),
		])
		split = run(rows, receipt(pe), ded, alloc)
		self.assertEqual(sum(r["credit"] for r in out), sum(r["credit"] for r in split))

	def test_other_vouchers_and_the_part_on_account_are_named(self):
		pe = "RDCA-1"
		rows = [gl(pe, 100, against_type="Sales Invoice", against="SI-1"),
			gl(pe, 50, against_type="Journal Entry", against="JV-1"), gl(pe, 25.5)]
		alloc = {pe: [ple(pe, -100, "Sales Invoice", "SI-1"), ple(pe, -50, "Journal Entry", "JV-1"),
			ple(pe, -25.5, "Payment Entry", pe)]}
		self.assertEqual(lines(run(rows, receipt(pe), {}, alloc, one_line=True)), [
			(pe, 0, 175.5, BANK, "Amount INR 175.5 against Sales Invoice SI-1; Journal Entry JV-1 "
				"(INR 25.5 of it on account, not allocated to an invoice)")])

	def test_receipt_on_account_only_is_unchanged(self):
		rows = [gl("PE-2", 1000)]
		self.assertEqual(lines(run(rows, receipt("PE-2"), {}, {}, one_line=True)),
			lines(run(rows, receipt("PE-2"), {}, {})))

	def test_real_party_balance_is_the_same(self):
		"""The customer with the most receipts: same totals and closing, one bank line per receipt."""
		party = frappe.db.sql("""select party, company from `tabPayment Entry` where docstatus = 1 and party_type = 'Customer'
			and posting_date >= '2026-10-01' group by party, company order by count(*) desc limit 1""")
		if not party:
			self.skipTest("no receipts")
		filters = {"company": party[0][1], "party_type": "Customer", "party": party[0][0], "from_date": "2026-10-01",
			"to_date": "2026-12-31"}
		split, one = report.execute(filters)[1], report.execute(dict(filters, one_line_per_receipt=1))[1]
		self.assertLess(len(one), len(split))
		for i in (-1, -2):
			self.assertAlmostEqual(flt(split[i].get("credit"), 2), flt(one[i].get("credit"), 2))
			self.assertAlmostEqual(flt(split[i].get("debit"), 2), flt(one[i].get("debit"), 2))
