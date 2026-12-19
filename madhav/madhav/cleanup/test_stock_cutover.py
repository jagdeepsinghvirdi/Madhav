"""21 Dec stock count cut-over (team feedback 19): issue out everything, upload the count, clear what is pending.
Runs on the local copy of live (real items and accounts) in a warehouse made for the test; every test rolls back."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate, nowtime

from madhav.madhav.cleanup import stock_cutover as sc

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
COGS = "Cost of Goods Sold - MUPL"
FG_ITEM = "FG002699"  # A 90X90X10: batch item, makes its own batches
SCRAP = "SC000003"  # MIS ROLL: no batches


def _warehouse():
	parent = frappe.db.get_value("Warehouse", "Rework - MUPL", "parent_warehouse")
	name = "Cutover Test - MUPL"
	if not frappe.db.exists("Warehouse", name):
		frappe.get_doc({"doctype": "Warehouse", "warehouse_name": "Cutover Test", "company": COMPANY,
			"parent_warehouse": parent}).insert(ignore_permissions=True)
	return name


def _receive(warehouse, rows):
	"""A Material Receipt into the test warehouse: rows of (item, qty, pieces, length)."""
	se = sc._entry("Material Receipt", COGS, (nowdate(), nowtime()), "test")
	for item, qty, pieces, length in rows:
		se.append("items", {"item_code": item, "qty": qty, "t_warehouse": warehouse, "basic_rate": 50000,
			"pieces": pieces, "average_length": length, "cost_center": sc.COST_CENTER, "branch": sc.BRANCH,
			"use_serial_batch_fields": 1, "expense_account": COGS})
	se.insert(ignore_permissions=True)
	se.submit()
	return se


def _bin(item, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": warehouse}, "actual_qty"), 3)


def _new_upload(warehouse, difference_account=None):
	d = frappe.new_doc("Stock Upload")
	d.company, d.posting_date, d.branch = COMPANY, nowdate(), sc.BRANCH
	d.cost_center = sc.COST_CENTER
	d.difference_account = difference_account
	d.append("items", {"item_code": FG_ITEM, "qty": 1.5, "pieces": 20, "length": 6, "warehouse": warehouse,
		"rate": 50000})
	d.insert(ignore_permissions=True)
	d._submit()
	return d


class TestStockUploadDifferenceAccount(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_receipt_is_booked_to_the_chosen_account(self):
		wh = _warehouse()
		d = _new_upload(wh, COGS)
		se = frappe.get_doc("Stock Entry", d.stock_entry)
		self.assertEqual({r.expense_account for r in se.items}, {COGS})
		credit = flt(frappe.db.sql("""select sum(credit - debit) from `tabGL Entry` where voucher_no = %s
			and account = %s and is_cancelled = 0""", (se.name, COGS))[0][0])
		self.assertAlmostEqual(credit, 1.5 * 50000, places=0)

	def test_without_it_the_stock_adjustment_account(self):
		wh = _warehouse()
		d = _new_upload(wh)
		se = frappe.get_doc("Stock Entry", d.stock_entry)
		adj = frappe.get_cached_value("Company", COMPANY, "stock_adjustment_account")
		self.assertEqual({r.expense_account for r in se.items}, {adj})


class TestIssueOut(FrappeTestCase):
	def setUp(self):
		self.wh = _warehouse()
		self.patch = patch.object(sc, "WAREHOUSES", (self.wh,))
		self.patch.start()

	def tearDown(self):
		self.patch.stop()
		frappe.db.rollback()

	def test_everything_goes_out_with_its_bars(self):
		_receive(self.wh, [(FG_ITEM, 2.0, 30, 6), (FG_ITEM, 1.25, 15, 7), (SCRAP, 3.0, 0, 0)])
		self.assertEqual(_bin(FG_ITEM, self.wh), 3.25)
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		self.assertEqual(_bin(FG_ITEM, self.wh), 0)
		self.assertEqual(_bin(SCRAP, self.wh), 0)
		bars = flt(frappe.db.sql("""select sum(actual_qty) from `tabPiece Stock Ledger Entry` where warehouse = %s
			and item_code = %s and is_cancelled = 0""", (self.wh, FG_ITEM))[0][0])
		self.assertEqual(bars, 0)
		done = state["issue"][self.wh]
		self.assertEqual((done["rows"], done["t out"]), (3, 6.25))
		for name in done["docs"]:
			se = frappe.get_doc("Stock Entry", name)
			self.assertEqual((se.purpose, {r.expense_account for r in se.items}), ("Material Issue", {COGS}))

	def test_run_again_issues_nothing_more(self):
		_receive(self.wh, [(FG_ITEM, 2.0, 30, 6)])
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		docs = list(state["issue"][self.wh]["docs"])
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		self.assertEqual(state["issue"][self.wh]["docs"], docs)

	def test_non_batch_item_below_zero_is_brought_to_zero(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		se = sc._entry("Material Issue", COGS, (nowdate(), nowtime()), "test")
		se.append("items", {"item_code": SCRAP, "qty": 2, "s_warehouse": self.wh, "cost_center": sc.COST_CENTER,
			"branch": sc.BRANCH, "expense_account": COGS, "basic_rate": 50000})
		se.insert(ignore_permissions=True)
		se.submit()
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		self.assertEqual(_bin(SCRAP, self.wh), -2)
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		self.assertEqual(_bin(SCRAP, self.wh), 0)
		self.assertEqual(state["issue"][self.wh]["brought up to 0"], [[SCRAP, None, 2.0]])

	def test_batch_item_whose_balance_differs_from_its_batches_is_listed(self):
		_receive(self.wh, [(FG_ITEM, 1.0, 10, 6)])
		self.assertEqual(sc.balance_mismatches(), [])
		frappe.db.set_value("Bin", {"item_code": FG_ITEM, "warehouse": self.wh}, "actual_qty", 5)
		self.assertEqual([(r.item_code, flt(r.actual_qty), flt(r.batches)) for r in sc.balance_mismatches()],
			[(FG_ITEM, 5.0, 1.0)])

	def test_no_repost_unless_asked(self):
		with patch.object(sc, "repost_mismatches") as rp, patch.object(sc, "close_pending", return_value={}), \
				patch.object(sc, "release_reservations", return_value={}), patch.object(sc, "issue_out"), \
				patch.object(sc, "upload"), patch.object(sc, "rates", return_value={}):
			sc.run(COGS, commit=False, only=["pending", "repost", "release"])
			rp.assert_not_called()
			sc.run(COGS, commit=False, only=["repost"], repost=True)
			rp.assert_called_once()


class TestRates(FrappeTestCase):
	def test_file_rate_or_the_erp_rate(self):
		row = sc.count()["fg"][0]
		key = f"{row['item_code']}|{row['warehouse']}"
		self.assertEqual(sc.rates("file")[key], row["rate"])
		erp = sc.item_rate(row["item_code"], row["warehouse"])
		self.assertEqual(sc.rates("erp")[key], flt(erp or row["rate"], 2))

	def test_raw_material_always_takes_the_erp_rate(self):
		row = sc.count()["rm"][0]
		key = f"{row['item_code']}|{row['warehouse']}"
		self.assertGreater(sc.rates("file")[key], 0)
		self.assertEqual(sc.rates("file")[key], flt(sc.item_rate(row["item_code"], row["warehouse"]), 2))


class TestPendingAndChoices(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_open_work_orders_and_plans_are_closed(self):
		if not sc.open_work_orders() and not sc.open_plans():
			self.skipTest("nothing open on this copy")
		out = sc.close_pending(commit=False)
		self.assertEqual(out["work orders failed"], {})
		self.assertEqual((sc.open_work_orders(), sc.open_plans()), ([], []))

	def test_wrong_choices_are_refused(self):
		with self.assertRaises(frappe.ValidationError):
			sc.run(COGS, fg_rate="sale", commit=False)
		with self.assertRaises(frappe.ValidationError):
			sc.run("No Such Account - MUPL", commit=False)

	def test_count_file_is_the_teams(self):
		c = sc.count()
		self.assertEqual((len(c["fg"]), round(sum(r["qty"] for r in c["fg"]), 3)), (1132, 2944.987))
		self.assertEqual((len(c["rm"]), round(sum(r["qty"] for r in c["rm"]), 3)), (26, 6963.71))
		self.assertEqual({r["item_code"]: r["qty"] for r in c["scrap"]}, {"SC000006": 48.0, "SC000003": 10.75})
