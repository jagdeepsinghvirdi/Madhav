"""One-off clean-up link_past_invoices (Harsh, 16 Dec 2026): a past direct invoice gets a Delivery Note made
from it that takes the oldest free batches and counts as billed. Runs on the local copy of live (real items,
batches and customers); every test rolls back."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate

from madhav.madhav.cleanup import link_past_invoices as lpi

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
CUSTOMER = "STP00577"
OTHER_CUSTOMER = "STP00491"
ITEM = "FS000531"  # TRADING, batch-wise, in Finished Goods - MUPL
WAREHOUSE = "Finished Goods - MUPL"
GSTIN = "03AACCM7698B1ZI"
RATE = 59000


def _free_batches(all_warehouses=False):
	"""[(batch, free qty)] of ITEM in WAREHOUSE (or every unit warehouse), oldest first, as the job sees them."""
	out = []
	for b, w in lpi.pool(ITEM, GSTIN):
		if w != WAREHOUSE and not all_warehouses:
			continue
		have = lpi.steps.weight(ITEM, w, b)
		free = flt(min(have, lpi.steps.batch_total(b)) - sum(lpi.steps.reserved_on(w, b).values()), 3)
		n = lpi.steps.bars(ITEM, w, b)
		if free > 0.001 and (n is None or n > 0):
			out.append((b, free))
	return out


def _direct_invoice(qty, item=ITEM, batch_no=None):
	"""A submitted invoice with Update Stock off and no Delivery Note, as billing made them since June.
	Marked submitted in the database (no ledger, no GST call): the job only reads it."""
	si = frappe.new_doc("Sales Invoice")
	si.update({"company": COMPANY, "customer": CUSTOMER, "naming_series": "MU/RM/26-27/.####",
		"posting_date": nowdate(), "set_posting_time": 1, "update_stock": 0, "cost_center": "Rolling Division - MUPL"})
	if si.meta.has_field("branch"):
		si.branch = "Rolling Division"
	si.append("items", {"item_code": item, "qty": qty, "rate": RATE, "cost_center": "Rolling Division - MUPL",
		"batch_no": batch_no})
	si.set_missing_values()
	for d in si.items:
		d.qty, d.rate = qty, RATE
		if d.meta.has_field("branch"):
			d.branch = "Rolling Division"
	si.flags.ignore_validate = True
	si.flags.ignore_mandatory = True
	si.flags.ignore_permissions = True
	si.insert()
	frappe.db.set_value("Sales Invoice", si.name, {"docstatus": 1, "company_gstin": GSTIN})
	for d in si.items:
		frappe.db.set_value("Sales Invoice Item", d.name, {"docstatus": 1, "stock_qty": qty, "batch_no": batch_no})
	return si.name


def _bundle(dn_name):
	return [
		(r.batch_no, flt(abs(r.qty), 3))
		for r in frappe.db.sql(
			"""select sbe.batch_no, sum(sbe.qty) qty from `tabDelivery Note Item` d
			join `tabSerial and Batch Entry` sbe on sbe.parent = d.serial_and_batch_bundle
			where d.parent = %s group by d.idx, sbe.batch_no order by d.idx""", dn_name, as_dict=True)
	]


class TestLinkPastInvoices(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Item", {"name": ITEM, "has_batch_no": 1}) or not frappe.db.exists("Customer", CUSTOMER):
			self.skipTest("needs the local copy of live")
		self.batches = _free_batches()
		if len(self.batches) < 2:
			self.skipTest(f"{ITEM} has fewer than two free batches")
		# Delivery Note first (on feature/round4) refuses the invoice we build: off for the test.
		if frappe.get_meta("Selling Settings").has_field("madhav_dn_first_from"):
			frappe.db.set_single_value("Selling Settings", "madhav_dn_first_from", None)
		self._no_commit = patch.object(frappe.db, "commit")
		self._no_commit.start()
		self._no_jobs = patch.object(frappe, "enqueue")
		self._no_jobs.start()
		frappe.set_user("Administrator")
		frappe.local.message_log = []

	def tearDown(self):
		self._no_jobs.stop()
		self._no_commit.stop()
		frappe.local.message_log = []
		frappe.db.rollback()

	def _link(self, *invoices):
		state = {}
		lpi.add_series()
		return lpi.link_all(state, commit=False, invoices=list(invoices))

	def _note_for(self, invoice):
		return frappe.db.get_value("Delivery Note Item", {"against_sales_invoice": invoice, "docstatus": 1}, "parent")

	def test_invoice_gets_a_billed_note_from_the_oldest_batches(self):
		(first, first_qty), (second, second_qty) = self.batches[:2]
		take = flt(first_qty + min(1, second_qty / 2), 3)
		inv = _direct_invoice(take)
		b = self._link(inv)
		self.assertEqual((b["notes"], b["full"], b["failed"]), (1, 1, []))
		dn = frappe.get_doc("Delivery Note", self._note_for(inv))
		self.assertTrue(dn.name.startswith("DNL/"))
		self.assertEqual(dn.status, "Completed")  # made from the invoice: billed
		self.assertEqual(_bundle(dn.name), [(first, first_qty), (second, flt(take - first_qty, 3))])
		cogs = flt(frappe.db.sql("""select sum(debit - credit) from `tabGL Entry` where voucher_no = %s
			and account = %s and is_cancelled = 0""", (dn.name, lpi.COGS))[0][0])
		self.assertGreater(cogs, 0)
		self.assertAlmostEqual(b["cost"], cogs, places=0)
		# the invoice row points at its note (the invoice's Connections show it)
		self.assertEqual(frappe.db.get_value("Sales Invoice Item", {"parent": inv}, "delivery_note"), dn.name)

	def test_running_again_links_nothing_more(self):
		inv = _direct_invoice(1)
		self.assertEqual(self._link(inv)["notes"], 1)
		self.assertEqual(lpi.candidates([inv]), {})
		self.assertEqual(self._link(inv)["notes"], 0)

	def test_more_than_the_stock_links_what_there_is(self):
		total = flt(sum(q for _, q in _free_batches(all_warehouses=True)), 3)
		inv = _direct_invoice(flt(total + 50, 3))
		b = self._link(inv)
		self.assertEqual((b["notes"], b["part"]), (1, 1))
		self.assertGreater(b["t linked"], 0)
		self.assertLessEqual(b["t linked"], total + 0.001)

	def test_stock_reserved_for_an_open_order_is_not_taken(self):
		(first, _), (second, _) = self.batches[:2]
		real = lpi.steps.reserved_on

		def held(w, b, exclude_orders=()):
			return {"MU-SO-OPEN": 10_000.0} if b == first else real(w, b, exclude_orders)

		inv = _direct_invoice(1)
		with patch.object(lpi.steps, "reserved_on", side_effect=held):
			self._link(inv)
		self.assertNotIn(first, [b for b, _ in _bundle(self._note_for(inv))])

	def test_the_invoices_own_batch_goes_first(self):
		(first, _), (second, second_qty) = self.batches[:2]
		inv = _direct_invoice(min(1, second_qty), batch_no=second)
		self._link(inv)
		self.assertEqual(_bundle(self._note_for(inv))[0][0], second)

	def test_scrap_and_by_products_are_left_to_the_count(self):
		scrap = frappe.db.get_value("Item", {"item_group": "SCRAP", "is_stock_item": 1, "disabled": 0})
		if not scrap:
			self.skipTest("no scrap item")
		inv = _direct_invoice(1, item=scrap)
		b = self._link(inv)
		self.assertEqual(b["notes"], 0)
		self.assertIsNone(self._note_for(inv))
		# also when the scrap row is a candidate (an old invoice with Update Stock off): it is skipped
		rows = [frappe._dict(invoice=inv, item_group="SCRAP", company_gstin=GSTIN, item_code=scrap, stock_qty=1,
			si_detail="x")]
		self.assertIsNone(lpi.link_invoice(inv, rows))

	def test_address_of_another_customer_is_replaced(self):
		other = frappe.db.get_value("Dynamic Link", {"link_doctype": "Customer", "link_name": OTHER_CUSTOMER,
			"parenttype": "Address"}, "parent")
		if not other:
			self.skipTest("no address for the other customer")
		inv = _direct_invoice(1)
		frappe.db.set_value("Sales Invoice", inv, "customer_address", other)
		b = self._link(inv)
		self.assertEqual(b["failed"], [])
		self.assertNotEqual(frappe.db.get_value("Delivery Note", self._note_for(inv), "customer_address"), other)

	def test_run_without_commit_does_all_steps(self):
		with patch.object(lpi, "candidates", side_effect=lambda invoices=None: lpi.collections.OrderedDict()):
			state = lpi.run(commit=False)
		self.assertTrue(state["done"])
		self.assertIn("A", state)
		self.assertIn("E", state)


class TestTrialRun(FrappeTestCase):
	def test_a_trial_does_not_mark_the_site_done(self):
		with patch.object(frappe.db, "commit"), patch.object(frappe, "enqueue"), \
			patch.object(lpi, "candidates", side_effect=lambda invoices=None: lpi.collections.OrderedDict()):
			state = lpi.run(commit=False, limit=5, only_link=True)
		frappe.db.rollback()
		self.assertNotIn("done", state)
		self.assertEqual(state["trial"], {"limit": 5, "only_link": True})
		self.assertNotIn("A", state)


class TestBatchBelowZero(FrappeTestCase):
	def test_a_batch_below_zero_in_any_warehouse_is_skipped(self):
		bad = frappe.db.sql("""select sbe.batch_no from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.is_cancelled = 0 group by sbe.batch_no, sle.warehouse
			having sum(sign(sle.actual_qty) * abs(sbe.qty)) < -0.000001 limit 1""")
		if not bad:
			self.skipTest("no batch below zero on this site")
		self.assertTrue(lpi.below_zero_somewhere(bad[0][0]))
		ok = frappe.db.get_value("Batch", {"disabled": 0, "batch_qty": [">", 1]})
		if ok:
			self.assertFalse(lpi.below_zero_somewhere(ok))


class TestDebitNotes(FrappeTestCase):
	def test_debit_notes_are_not_linked(self):
		"""A debit note (rate difference on an earlier invoice, e.g. DN/RM/26-27/0001) sends no goods."""
		dn = frappe.db.sql("""select si.name from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
			join tabItem i on i.name = sii.item_code
			where si.docstatus = 1 and si.is_debit_note = 1 and si.update_stock = 0 and si.is_return = 0
				and si.posting_date >= %s and i.is_stock_item = 1 and ifnull(sii.delivery_note, '') = ''
				and sii.stock_qty > 0
				and not exists (select 1 from `tabDelivery Note Item` d where d.si_detail = sii.name and d.docstatus = 1)
			limit 1""", lpi.SINCE)
		dn = dn[0][0] if dn else None
		if not dn:
			self.skipTest("no debit note on this site")
		self.assertEqual(lpi.candidates([dn]), {})
