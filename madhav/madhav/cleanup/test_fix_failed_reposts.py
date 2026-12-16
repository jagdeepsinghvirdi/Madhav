"""One-off clean-up fix_failed_reposts (Harsh, 16 Dec 2026: "fix the failed revaluations too"). Runs on the local
copy of live (real items, batches, customers and stock entries); every test rolls back."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate

from madhav.madhav.cleanup import fix_failed_reposts as ffr
from madhav.madhav.cleanup import link_past_invoices as lpi
from madhav.madhav.cleanup.test_link_past_invoices import COMPANY, CUSTOMER, ITEM, _direct_invoice


def _failed_riv(voucher_type, voucher_no, recreate=1, docstatus=1):
	"""A revaluation left Failed, as live has them (inserted, then marked in the database: submitting would run it)."""
	posting_date = frappe.db.get_value(voucher_type, voucher_no, "posting_date")
	d = frappe.get_doc({"doctype": ffr.RIV, "based_on": "Transaction", "voucher_type": voucher_type,
		"voucher_no": voucher_no, "posting_date": posting_date, "posting_time": "00:00:00", "company": COMPANY,
		"allow_negative_stock": 1, "recreate_stock_ledgers": recreate})
	d.flags.ignore_permissions = True
	d.flags.ignore_validate = True  # ERPNext refuses one for an invoice with Update Stock off: live has them
	d.insert()
	frappe.db.set_value(ffr.RIV, d.name, {"docstatus": docstatus, "status": "Failed", "error_log": "test"})
	return d.name


def _item_with_free_stock():
	"""A batch-wise item the job may link (not scrap or a by-product) with more than 5 t unreserved in Finished Goods."""
	rows = frappe.db.sql("""select b.item_code from tabBin b join tabItem i on i.name = b.item_code
		where b.warehouse = 'Finished Goods - MUPL' and i.has_batch_no = 1 and i.item_group not in %(skip)s
			and b.actual_qty - ifnull(b.reserved_stock, 0) > 5
		order by b.actual_qty desc limit 1""", {"skip": lpi.SKIP_GROUPS})
	return rows[0][0] if rows else None


class TestFixFailedReposts(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Item", {"name": ITEM, "has_batch_no": 1}) or not frappe.db.exists("Customer", CUSTOMER):
			self.skipTest("needs the local copy of live")
		if frappe.get_meta("Selling Settings").has_field("madhav_dn_first_from"):
			frappe.db.set_single_value("Selling Settings", "madhav_dn_first_from", None)
		self._no_commit = patch.object(frappe.db, "commit")
		self._no_commit.start()
		self._no_jobs = patch.object(frappe, "enqueue")
		self._no_jobs.start()
		frappe.set_user("Administrator")
		frappe.local.message_log = []
		# only the failed revaluations a test makes
		frappe.db.sql("update `tabRepost Item Valuation` set status = 'Completed' where status = 'Failed'")

	def tearDown(self):
		self._no_jobs.stop()
		self._no_commit.stop()
		frappe.local.message_log = []
		frappe.db.rollback()

	def test_invoice_with_update_stock_switched_on_but_no_stock_is_switched_off_and_linked(self):
		item = _item_with_free_stock()
		if not item:
			self.skipTest("no batch item with free stock in Finished Goods - MUPL")
		inv = _direct_invoice(1.0, item=item)
		frappe.db.set_value("Sales Invoice", inv, "update_stock", 1)  # switched on after submit, no stock records
		self.assertIn(inv, ffr.update_stock_without_stock())
		lpi.add_series()
		out = ffr.link_unstocked_invoices({}, commit=False)
		self.assertIn(inv, out["invoices"])
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv, "update_stock"), 0)
		note = frappe.db.get_value("Delivery Note Item", {"against_sales_invoice": inv, "docstatus": 1}, "parent")
		self.assertTrue(note)
		self.assertTrue(frappe.db.exists("Stock Ledger Entry", {"voucher_no": note, "is_cancelled": 0}))
		self.assertNotIn(inv, ffr.update_stock_without_stock())

	def test_stock_entry_row_without_expense_account_gets_stock_adjustment(self):
		row = frappe.db.sql("""select d.name, d.parent from `tabStock Entry Detail` d join `tabStock Entry` se
			on se.name = d.parent where se.docstatus = 1 and se.company = %s limit 1""", COMPANY, as_dict=True)[0]
		frappe.db.set_value("Stock Entry Detail", row.name, "expense_account", None)
		out = ffr.fill_stock_entry_expense()
		self.assertIn([row.parent, frappe.db.get_value("Stock Entry Detail", row.name, "idx")], out)
		self.assertEqual(frappe.db.get_value("Stock Entry Detail", row.name, "expense_account"),
			frappe.db.get_value("Company", COMPANY, "stock_adjustment_account"))

	def test_failed_revaluation_of_an_invoice_without_stock_runs_without_recreating_stock(self):
		inv = _direct_invoice(1.0)  # Update Stock off, no stock records
		riv = _failed_riv("Sales Invoice", inv)
		out = ffr.rerun(commit=False)
		self.assertEqual(out[riv][1], "Completed", out[riv])
		self.assertEqual(frappe.db.get_value(ffr.RIV, riv, "recreate_stock_ledgers"), 0)
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", {"voucher_no": inv, "is_cancelled": 0}))

	def test_a_voucher_with_stock_records_still_recreates_them(self):
		r = frappe._dict(recreate_stock_ledgers=1, voucher_type="Sales Invoice", voucher_no="x")
		with patch.object(ffr, "has_stock", return_value=True):
			self.assertFalse(ffr.needs_no_recreate(r))
		with patch.object(ffr, "has_stock", return_value=False):
			self.assertTrue(ffr.needs_no_recreate(r))
			self.assertFalse(ffr.needs_no_recreate(frappe._dict(r, voucher_type="Stock Entry")))

	def test_internal_credit_note_gets_the_unit_warehouse_and_stays_internal(self):
		inv = _direct_invoice(1.0)
		frappe.db.set_value("Sales Invoice", inv, "is_internal_customer", 1)
		source = frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Sales Invoice", "is_cancelled": 0,
			"actual_qty": ["<", 0], "stock_value_difference": ["<", 0]}, "voucher_no")
		qty, value = frappe.db.sql("""select sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry`
			where voucher_no = %s and is_cancelled = 0 and actual_qty < 0""", source)[0]
		with patch.dict(ffr.INTERNAL_RETURN, {inv: ("Raw Material U1 - MUPL", source)}, clear=True):
			out = ffr.fill_internal_return_warehouse()
		self.assertEqual(out[0][:2], [inv, "Raw Material U1 - MUPL"])
		row = frappe.db.get_value("Sales Invoice Item", {"parent": inv}, ["target_warehouse", "incoming_rate"], as_dict=True)
		self.assertEqual(row.target_warehouse, "Raw Material U1 - MUPL")
		self.assertAlmostEqual(row.incoming_rate, float(value) / float(qty), places=2)  # the source invoice's cost
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv, "is_internal_customer"), 1)

	def test_a_credit_note_no_longer_internal_is_left_alone(self):
		inv = _direct_invoice(1.0)
		with patch.dict(ffr.INTERNAL_RETURN, {inv: ("Raw Material U1 - MUPL", "x")}, clear=True):
			self.assertEqual(ffr.fill_internal_return_warehouse(), [])
		self.assertFalse(frappe.db.get_value("Sales Invoice Item", {"parent": inv}, "target_warehouse"))

	def test_cancelled_failed_revaluations_are_marked_cancelled(self):
		riv = _failed_riv("Sales Invoice", _direct_invoice(1.0), docstatus=2)
		self.assertIn(riv, ffr.mark_cancelled())
		self.assertEqual(frappe.db.get_value(ffr.RIV, riv, "status"), "Cancelled")
		self.assertEqual(ffr.failed(docstatus=2), [])

	def test_run_without_commit_leaves_nothing_failed(self):
		inv = _direct_invoice(1.0)
		_failed_riv("Sales Invoice", inv)
		_failed_riv("Sales Invoice", _direct_invoice(1.0), docstatus=2)
		with patch.object(ffr, "save_state"), patch.object(ffr, "load_state", return_value={}):
			s = ffr.run(commit=False)
		self.assertNotIn("error", s)
		self.assertEqual(s["failed after"], [])
		self.assertEqual(ffr.failed(docstatus=2), [])
		self.assertLessEqual(s["after"]["Cost of Goods Sold (cr)"] - s["before"]["Cost of Goods Sold (cr)"], 5)
