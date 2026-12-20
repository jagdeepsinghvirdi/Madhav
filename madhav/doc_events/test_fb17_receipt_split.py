# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-160 / MAD-217 (team 17 Dec 2026): "While reviewing the General Ledger for Customer:
STP00012, we noticed that the report view does not show a separate bifurcation for TDS, Discount,
and the amount received in the bank."

Demo MUBA-26-27-03274-1: paid 24,72,500, allocated 25,00,000, TDS 2,500 + discount 25,000. The
General Ledger filtered by the customer shows only the customer's row (25,00,000 credit). The
split now goes first in the receipt's Remarks, which every GL row carries, so General Ledger >
Show Remarks shows it on the customer's row. No amount or account changes.
"""

from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, fmt_money

from madhav.doc_events import payment_entry as pe_rules

_dev_mode = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
BANK = "03422320006287 - HDFC BANK LTD - MUPL"
TDS = "TDS Receivable - MUPL"
DISCOUNT = "DISCOUNT (PAID) - MUPL"
INR = lambda amount: fmt_money(amount, currency="INR")  # noqa: E731


def _doc(**kw):
	"""A receipt in memory, the team's MUBA-26-27-03274-1 figures."""
	pe = frappe.new_doc("Payment Entry")
	pe.update(dict({
		"payment_type": "Receive", "party_type": "Customer", "party": "STP00012", "company": COMPANY,
		"paid_to": BANK, "paid_amount": 2472500, "received_amount": 2472500,
		"base_paid_amount": 2472500, "base_received_amount": 2472500,
		"source_exchange_rate": 1, "target_exchange_rate": 1,
		"remarks": "Amount INR 2472500.0 received from STP00012\nAmount INR 2500 deducted against TDS Receivable - MUPL",
	}, **kw))
	pe.append("deductions", {"account": TDS, "amount": 2500})
	pe.append("deductions", {"account": DISCOUNT, "amount": 25000})
	return pe


class TestSplitLine(FrappeTestCase):
	def test_team_case_line(self):
		pe = _doc()
		pe_rules.set_receipt_split_remark(pe)
		first = pe.remarks.split("\n")[0]
		self.assertEqual(
			first,
			f"Received in bank {INR(2472500)}; TDS {INR(2500)} ({TDS}); Discount {INR(25000)} ({DISCOUNT}); "
			f"customer credited {INR(2500000)}",
		)
		# ERPNext's own lines stay under it
		self.assertEqual(pe.remarks.split("\n")[1:], ["Amount INR 2472500.0 received from STP00012",
			"Amount INR 2500 deducted against TDS Receivable - MUPL"])
		# amounts untouched
		self.assertEqual((pe.paid_amount, pe.received_amount, [d.amount for d in pe.deductions]),
			(2472500, 2472500, [2500, 25000]))

	def test_users_own_remarks_are_kept_and_the_line_not_doubled(self):
		pe = _doc(custom_remarks=1, remarks="Cheque handed over by Mr Sharma")
		pe_rules.set_receipt_split_remark(pe)
		pe_rules.set_receipt_split_remark(pe)
		lines = pe.remarks.split("\n")
		self.assertEqual(len(lines), 2)
		self.assertTrue(lines[0].startswith("Received in bank "))
		self.assertEqual(lines[1], "Cheque handed over by Mr Sharma")

	def test_line_follows_a_changed_deduction(self):
		pe = _doc(custom_remarks=1, remarks="note")
		pe_rules.set_receipt_split_remark(pe)
		pe.deductions[1].amount = 20000
		pe.paid_amount = pe.base_paid_amount = pe.received_amount = pe.base_received_amount = 2477500
		pe_rules.set_receipt_split_remark(pe)
		self.assertIn(f"Discount {INR(20000)}", pe.remarks)
		self.assertNotIn(INR(25000), pe.remarks)
		self.assertEqual(pe.remarks.count("Received in bank"), 1)

	def test_deductions_removed_takes_the_line_away(self):
		pe = _doc(custom_remarks=1, remarks="note")
		pe_rules.set_receipt_split_remark(pe)
		pe.set("deductions", [])
		pe_rules.set_receipt_split_remark(pe)
		self.assertEqual(pe.remarks, "note")

	def test_cash_receipt(self):
		with patch.object(pe_rules.frappe, "get_cached_value",
			side_effect=lambda dt, name, field, *a, **k: "Cash" if dt == "Account" else "INR"):
			pe = _doc(paid_to="Cash - MUPL")
			pe_rules.set_receipt_split_remark(pe)
		self.assertTrue(pe.remarks.startswith(f"Received in cash {INR(2472500)}; "))

	def test_other_deduction_label(self):
		pe = _doc()
		pe.deductions[1].account = "Round Off - MUPL"
		self.assertIn(f"Deduction {INR(25000)} (Round Off - MUPL)", pe_rules.receipt_split_line(pe))

	def test_not_for_receipts_without_deductions_pay_or_supplier(self):
		for pe in (_doc(), _doc(payment_type="Pay"), _doc(party_type="Supplier")):
			if pe.payment_type == "Receive" and pe.party_type == "Customer":
				pe.set("deductions", [])
			before = pe.remarks
			pe_rules.set_receipt_split_remark(pe)
			self.assertEqual(pe.remarks, before)

	def test_exchange_gain_loss_rows_left_out(self):
		pe = _doc()
		pe.deductions[1].is_exchange_gain_loss = 1
		line = pe_rules.receipt_split_line(pe)
		self.assertNotIn(DISCOUNT, line)
		self.assertIn(f"customer credited {INR(2475000)}", line)

	def test_hook_is_not_registered(self):
		# Release r12 (21 Dec): the team found the remarks option not workable (18 Dec); not hooked.
		import madhav.hooks

		hooks = madhav.hooks.doc_events["Payment Entry"]["validate"]
		self.assertNotIn("madhav.doc_events.payment_entry.set_receipt_split_remark", hooks)


def _outstanding_invoice():
	return frappe.db.sql(
		"""select name, customer, cost_center, outstanding_amount from `tabSales Invoice`
		where docstatus = 1 and is_return = 0 and company = %s and outstanding_amount = grand_total
			and grand_total between 500000 and 3000000
		order by posting_date desc, name desc limit 1""",
		COMPANY,
		as_dict=True,
	)


class TestOnLocalData(FrappeTestCase):
	"""A real receipt (Sales Invoice > Create > Payment) on the local production copy, submitted
	and read back from the GL and from the General Ledger report; rolled back."""

	def setUp(self):
		import madhav.hooks

		if "madhav.doc_events.payment_entry.set_receipt_split_remark" not in madhav.hooks.doc_events["Payment Entry"]["validate"]:
			self.skipTest("the receipt remarks split is not hooked (release r12)")
		for name in (BANK, TDS, DISCOUNT):
			if not frappe.db.exists("Account", name):
				self.skipTest(f"{name} not on this site")
		found = _outstanding_invoice()
		if not found:
			self.skipTest("no outstanding invoice")
		self.inv = found[0]
		self.full = flt(self.inv.outstanding_amount)

	def tearDown(self):
		frappe.db.rollback()

	def _receipt(self, custom=None):
		pe = get_payment_entry("Sales Invoice", self.inv.name)
		pe.paid_to = BANK
		pe.paid_to_account_currency = "INR"
		pe.reference_no = "MAD217-SPLIT"
		pe.reference_date = pe.posting_date
		paid = self.full - 27500
		pe.paid_amount = pe.received_amount = pe.base_paid_amount = pe.base_received_amount = paid
		pe.references[0].allocated_amount = self.full
		pe.append("deductions", {"account": TDS, "cost_center": self.inv.cost_center, "amount": 2500})
		pe.append("deductions", {"account": DISCOUNT, "cost_center": self.inv.cost_center, "amount": 25000})
		if custom:
			pe.custom_remarks = 1
			pe.remarks = custom
		pe.set_amounts()
		pe.insert()
		pe.submit()
		return pe

	def _gl(self, pe):
		return frappe.get_all("GL Entry", {"voucher_no": pe.name, "is_cancelled": 0},
			["account", "party", "debit", "credit", "remarks"])

	def test_customer_row_in_the_ledger_carries_the_split(self):
		pe = self._receipt()
		expected = (f"Received in bank {INR(self.full - 27500)}; TDS {INR(2500)} ({TDS}); "
			f"Discount {INR(25000)} ({DISCOUNT}); customer credited {INR(self.full)}")
		self.assertEqual(pe.remarks.split("\n")[0], expected)
		gl = self._gl(pe)
		party = [g for g in gl if g.party == self.inv.customer]
		self.assertTrue(party)
		self.assertTrue(all(g.remarks.split("\n")[0] == expected for g in gl))
		# amounts as before: customer credited the full invoice, bank the money, TDS and discount
		self.assertAlmostEqual(sum(g.credit - g.debit for g in party), self.full, places=2)
		by_account = {}
		for g in gl:
			by_account[g.account] = by_account.get(g.account, 0) + g.debit - g.credit
		self.assertAlmostEqual(by_account[BANK], self.full - 27500, places=2)
		self.assertAlmostEqual(by_account[TDS], 2500, places=2)
		self.assertAlmostEqual(by_account[DISCOUNT], 25000, places=2)

		# General Ledger, party filter, Show Remarks: the customer's row shows the split
		from erpnext.accounts.report.general_ledger.general_ledger import execute

		for group_by in ("Group by Voucher (Consolidated)", "Group by Voucher"):
			_cols, data = execute(frappe._dict({
				"company": COMPANY, "from_date": pe.posting_date, "to_date": pe.posting_date,
				"party_type": "Customer", "party": [self.inv.customer], "group_by": group_by,
				"show_remarks": 1, "include_dimensions": 1, "include_default_book_entries": 1,
			}))
			rows = [r for r in data if r.get("voucher_no") == pe.name]
			self.assertTrue(rows, group_by)
			self.assertTrue(all(str(r.get("remarks")).startswith(expected) for r in rows), group_by)

	def test_typed_remarks_kept(self):
		pe = self._receipt(custom="Paid by RTGS, UTR 123")
		self.assertEqual(pe.remarks.split("\n")[1:], ["Paid by RTGS, UTR 123"])
		self.assertTrue(pe.remarks.startswith("Received in bank "))

	def test_cancel_after(self):
		pe = self._receipt()
		pe.reload()
		pe.cancel()
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", self.inv.name, "outstanding_amount")), self.full)
		self.assertTrue(pe.remarks.startswith("Received in bank "))
