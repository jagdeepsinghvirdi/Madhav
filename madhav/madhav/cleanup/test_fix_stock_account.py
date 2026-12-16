"""Tests for the one-off stock-account clean-up, on the local copy of live data. Everything rolls back."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.cleanup import fix_stock_account as fsa


def _gap(vn):
	s = frappe.db.sql("select ifnull(sum(stock_value_difference), 0) from `tabStock Ledger Entry` where voucher_no = %s "
		"and is_cancelled = 0", vn)[0][0]
	g = frappe.db.sql("select ifnull(sum(debit - credit), 0) from `tabGL Entry` where voucher_no = %s and is_cancelled = 0 "
		"and account = %s", (vn, fsa.SA))[0][0]
	return float(s) - float(g)


class TestFixStockAccount(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Stock Ledger Entry", {"voucher_no": ["in", fsa.PHANTOM], "is_cancelled": 0}):
			self.skipTest("the rate-difference credit notes have no stock rows on this site")
		self._commit = patch.object(frappe.db, "commit")
		self._commit.start()

	def tearDown(self):
		self._commit.stop()
		frappe.db.rollback()

	def test_phantom_stock_of_rate_difference_credit_notes_is_removed(self):
		bin_before = frappe.db.get_value("Bin", {"item_code": "FGG00001", "warehouse": "Finished Good (GI) U3 - MUPL"},
			"actual_qty")
		out = fsa.remove_phantom()
		self.assertGreater(out["t"], 500)
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", {"voucher_no": ["in", fsa.PHANTOM], "is_cancelled": 0}))
		bin_after = frappe.db.get_value("Bin", {"item_code": "FGG00001", "warehouse": "Finished Good (GI) U3 - MUPL"},
			"actual_qty")
		self.assertAlmostEqual(bin_before - bin_after, out["t"], places=2)
		self.assertTrue(all(s == "Completed" for s in out["reposts"].values()), out["reposts"])
		for v in fsa.UPDATE_STOCK_OFF:
			self.assertEqual(frappe.db.get_value("Sales Invoice", v, "update_stock"), 0)

	def test_rate_difference_note_keeps_only_the_price_difference(self):
		fsa.remove_phantom()
		fsa.rebuild_accounts()
		for v in fsa.UPDATE_STOCK_OFF:
			accounts = dict(frappe.db.sql("select account, sum(debit - credit) from `tabGL Entry` where voucher_no = %s "
				"and is_cancelled = 0 group by account", v))
			self.assertNotIn(fsa.SA, accounts)
			self.assertNotIn(fsa.COGS, accounts)
			self.assertLess(accounts["Debtors - MUPL"], 0)  # the customer is still credited the price difference

	def test_rebuilt_vouchers_agree_and_running_again_changes_nothing(self):
		fsa.remove_phantom()
		out = fsa.rebuild_accounts()
		self.assertGreater(len(out["fixed"]), 50)
		self.assertEqual(out["errors"], [])
		for vt, vn, diff, pd in out["fixed"]:
			self.assertLess(abs(_gap(vn)), 1, vn)
		again = fsa.rebuild_accounts()
		self.assertEqual(again["fixed"], [])
		left = {vn for vt, vn, d in fsa.mismatches()}
		self.assertTrue(all(vt == "Purchase Invoice" or (vt, vn) in {(x[0], x[1]) for x in out["left"]}
			for vt, vn, d in fsa.mismatches()), left)

	def test_internal_transfers_are_left_alone(self):
		before = {vn: _gap(vn) for vn in ("TRF3/2627/0011", "MU/G3/26-27/0041") if frappe.db.exists("Stock Ledger Entry",
			{"voucher_no": vn})}
		fsa.rebuild_accounts()
		for vn, g in before.items():
			self.assertAlmostEqual(_gap(vn), g, places=0)

	def test_run_without_commit_does_both_steps_once(self):
		with patch.object(fsa, "save_state"), patch.object(fsa, "load_state", return_value={}):
			s = fsa.run(commit=False)
		self.assertNotIn("error", s)
		self.assertIn("done", s)
		self.assertGreater(s["1 phantom"]["rows"], 0)
		# what is left of the gap is exactly the vouchers listed for accounts (Purchase Invoices, internal transfers)
		left = sum(float(x[2]) for x in s["left for accounts"]) / 1e5
		self.assertAlmostEqual(s["after"]["gap (lakh)"], left, delta=0.05)
		self.assertTrue(all(x[0] == "Purchase Invoice" or x[1] in {y[1] for y in s["2 rebuild"]["left"]}
			for x in s["left for accounts"]))
