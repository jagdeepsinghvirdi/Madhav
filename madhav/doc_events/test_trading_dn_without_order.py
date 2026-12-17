# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Trading goods under "Delivery Note first" (MAD-216 / MAD-158, from 21 Dec 2026).

Trading items (item group TRADING, all batch-tracked, in Finished Goods - MUPL) are sold without a
Sales Order: 255 invoices since 1 Nov, none with an order or a note. From the start date the billing
team makes a Delivery Note by hand (no order), submits it, then Create > Sales Invoice.

What these tests hold:
- a hand-made note for a trading item submits with no batch typed: ERPNext picks the batches
  itself, oldest Batch first (Stock Settings: auto-create outward bundle on, FIFO), from the row's
  warehouse only;
- the invoice made from it passes the "Delivery Note first" check and submits; the same invoice
  typed without the note is refused;
- no "Invoice qty 0.0 is not equal to Delivery qty" message after a good Submit of a hand-made row
  (a typed batch, or the one batch ERPNext fills on Save); rows from an order keep the message;
- the paths around it: more than the stock, more than a typed batch holds, no Cost Center.

Real data from the 12 Dec copy of live (FS000531 "A 90X90X6 HT TESTED", H.S. Engineering Works
Unit-II STP00577, invoiced it on MU/RM/26-27/3959 without a note on 29 Nov). Every test rolls back.
"""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from erpnext.accounts.party import get_party_details
from erpnext.controllers.accounts_controller import get_taxes_and_charges
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
from erpnext.stock.get_item_details import get_item_details
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate

from madhav.doc_events import delivery_note as dn_events
from madhav.doc_events import sales_invoice as si_rules
from madhav.doc_events.test_direct_invoice_guard import _no_finance_head, _reset_hooks

_dev_mode = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
WAREHOUSE = "Finished Goods - MUPL"
ITEM = "FS000531"
CUSTOMER = "STP00577"
COST_CENTER = "Rolling Division - MUPL"
BRANCH = "Rolling Division"
SERIES = "DCA/26-27/.####"
RATE = 59000
FIELD = "madhav_dn_first_from"


def _batches_oldest_first(item_code, warehouse):
	"""[(batch_no, qty)] with stock, by Batch creation: the order ERPNext's FIFO picks in."""
	return [
		(r.batch_no, flt(r.qty, 3))
		for r in frappe.db.sql(
			"""select sbe.batch_no, sum(sbe.qty) qty
			from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			join `tabBatch` b on b.name = sbe.batch_no
			where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and b.disabled = 0
			group by sbe.batch_no, b.creation having sum(sbe.qty) > 0.0005
			order by b.creation""",
			(item_code, warehouse),
			as_dict=True,
		)
	]


def _hand_made_note(qty, batch_no=None, cost_center=COST_CENTER):
	"""A Delivery Note as the form makes it with no order: customer first (address, taxes),
	then the row (item details, warehouse from Set Source Warehouse, Cost Center and Branch
	from the header's Accounting Dimensions)."""
	dn = frappe.new_doc("Delivery Note")
	dn.update(
		{
			"company": COMPANY,
			"naming_series": SERIES,
			"posting_date": nowdate(),
			"set_warehouse": WAREHOUSE,
			"customer": CUSTOMER,
			"cost_center": cost_center,
			"branch": BRANCH,
		}
	)
	party = get_party_details(
		party=CUSTOMER, party_type="Customer", company=COMPANY, doctype="Delivery Note", posting_date=nowdate()
	)
	for key, value in party.items():
		if dn.meta.has_field(key) and value is not None and not dn.get(key):
			dn.set(key, value)
	if dn.taxes_and_charges and not dn.get("taxes"):
		for tax in get_taxes_and_charges("Sales Taxes and Charges Template", dn.taxes_and_charges):
			dn.append("taxes", tax)
	for tax in dn.taxes:
		tax.cost_center = tax.cost_center or cost_center
		if tax.meta.has_field("branch"):
			tax.branch = tax.get("branch") or BRANCH

	row = dn.append(
		"items",
		{"item_code": ITEM, "warehouse": WAREHOUSE, "use_serial_batch_fields": 1, "cost_center": cost_center},
	)
	details = get_item_details(
		frappe._dict(
			item_code=ITEM, company=COMPANY, doctype="Delivery Note", customer=CUSTOMER, currency="INR",
			conversion_rate=1, price_list=dn.selling_price_list, price_list_currency="INR",
			plc_conversion_rate=1, warehouse=WAREHOUSE, qty=qty, stock_qty=qty, transaction_date=nowdate(),
			posting_date=nowdate(), child_docname=row.name, is_pos=0, update_stock=0, conversion_factor=1,
			cost_center=cost_center,
		)
	)
	for key, value in details.items():
		if row.meta.has_field(key) and value is not None and key != "qty":
			row.set(key, value)
	row.update({"qty": qty, "stock_qty": qty, "rate": RATE, "warehouse": WAREHOUSE, "cost_center": cost_center})
	if row.meta.has_field("branch"):
		row.branch = BRANCH
	if batch_no:
		row.batch_no = batch_no
	return dn


def _bundle_batches(row):
	return [
		(e.batch_no, flt(-e.qty, 3))
		for e in frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": row.serial_and_batch_bundle},
			fields=["batch_no", "qty", "warehouse"],
			order_by="idx",
		)
	]


def _invoice_from(note):
	"""Delivery Note > Create > Sales Invoice; the form copies Cost Center and Branch into the
	tax rows (accounting dimensions)."""
	inv = make_sales_invoice(note)
	for tax in inv.get("taxes") or []:
		tax.cost_center = tax.cost_center or inv.get("cost_center") or inv.items[0].cost_center
		if tax.meta.has_field("branch"):
			tax.branch = tax.get("branch") or inv.get("branch") or inv.items[0].get("branch")
	return inv


def _qty_messages():
	return [str(m) for m in frappe.local.message_log or [] if "is not equal to Delivery qty" in str(m)]


class TestTradingDeliveryNoteWithoutOrder(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Item", {"name": ITEM, "item_group": "TRADING", "has_batch_no": 1}):
			self.skipTest(f"{ITEM} not on this site")
		if not frappe.db.exists("Customer", CUSTOMER):
			self.skipTest(f"{CUSTOMER} not on this site")
		self.batches = _batches_oldest_first(ITEM, WAREHOUSE)
		if len(self.batches) < 2:
			self.skipTest(f"{ITEM} has fewer than two batches in {WAREHOUSE}")
		if frappe.get_meta("Selling Settings").has_field(FIELD):
			frappe.db.set_single_value("Selling Settings", FIELD, nowdate())  # plays 21 Dec 2026
		self._no_commit = patch.object(frappe.db, "commit")
		self._no_commit.start()
		frappe.local.message_log = []

	def tearDown(self):
		self._no_commit.stop()
		frappe.local.message_log = []
		frappe.db.rollback()

	# --- the path -------------------------------------------------------------

	def test_note_without_order_picks_oldest_batches_and_invoice_passes_dn_first(self):
		(first, first_qty), (second, second_qty) = self.batches[:2]
		take = flt(first_qty + min(1, second_qty / 2), 3)  # all of the oldest batch, part of the next
		dn = _hand_made_note(take)
		dn.insert()
		dn.submit()
		dn.reload()

		row = dn.items[0]
		self.assertFalse(row.against_sales_order)
		self.assertTrue(row.serial_and_batch_bundle)
		self.assertEqual(
			_bundle_batches(row), [(first, first_qty), (second, flt(take - first_qty, 3))]
		)
		self.assertEqual(frappe.db.get_value("Serial and Batch Bundle", row.serial_and_batch_bundle, "warehouse"), WAREHOUSE)
		self.assertEqual(dn.status, "To Bill")

		inv = _invoice_from(dn.name)
		self.assertTrue(all(d.delivery_note == dn.name and d.dn_detail for d in inv.items))
		with _no_finance_head():
			inv.insert()
			inv.submit()
		self.assertEqual(inv.docstatus, 1)
		self.assertEqual(flt(inv.items[0].qty, 3), take)
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "Completed")

	def test_same_invoice_typed_without_the_note_is_refused(self):
		if not frappe.get_meta("Selling Settings").has_field(FIELD):
			self.skipTest("Selling Settings has no 'Delivery Note first from'")
		dn = _hand_made_note(1)
		dn.insert()
		dn.submit()
		inv = _invoice_from(dn.name)
		for d in inv.items:
			d.delivery_note = d.dn_detail = None
		self.assertEqual(len(si_rules.rows_without_delivery_note(inv)), len(inv.items))
		with self.assertRaises(frappe.ValidationError) as cm:
			si_rules.delivery_note_first(inv)
		self.assertIn("every sales invoice is made from a Delivery Note", str(cm.exception))
		with _no_finance_head(), self.assertRaises(frappe.ValidationError):
			inv.insert()  # (the waiting-note guard may speak first)

	def test_two_rows_of_the_item_take_different_batches(self):
		(first, first_qty) = self.batches[0]
		dn = _hand_made_note(first_qty)
		extra = frappe.copy_doc(dn.items[0])
		extra.idx = None
		dn.append("items", extra)
		dn.insert()
		dn.submit()
		dn.reload()
		taken = [b for row in dn.items for b, _qty in _bundle_batches(row)]
		self.assertEqual(taken[0], first)
		self.assertNotIn(first, taken[1:])

	# --- no misleading message after Submit -----------------------------------

	def test_typed_batch_submits_without_invoice_qty_message(self):
		batch, batch_qty = self.batches[0]
		dn = _hand_made_note(min(1, batch_qty), batch_no=batch)
		dn.insert()
		dn.submit()
		self.assertEqual(_bundle_batches(dn.items[0]), [(batch, flt(min(1, batch_qty), 3))])
		self.assertEqual(_qty_messages(), [])

	def test_batch_filled_on_save_submits_without_invoice_qty_message(self):
		"""One batch holds the Qty: ERPNext fills Batch No on Save."""
		batch, batch_qty = self.batches[0]
		dn = _hand_made_note(batch_qty)
		dn.insert()
		self.assertEqual(dn.items[0].batch_no, batch)
		dn.submit()
		self.assertEqual(_qty_messages(), [])

	def test_order_and_invoice_rows_keep_the_message(self):
		"""Unchanged for notes from a Sales Order or a Sales Invoice: Invoice Qty 0 vs Qty is still shown."""
		def row(idx, **kw):
			base = dict(
				idx=idx, item_code=ITEM, warehouse=WAREHOUSE, batch_no=self.batches[0][0], qty=1,
				invoice_qty=0, custom_deliver_as_qty=0, against_sales_order=None, so_detail=None,
				against_sales_invoice=None, si_detail=None, serial_and_batch_bundle=None, pieces=0,
			)
			base.update(kw)
			return frappe._dict(base)

		doc = SimpleNamespace(
			name="TEST-DN", is_return=0,
			items=[
				row(1),  # by hand
				row(2, against_sales_order="SO-X", so_detail="so-row"),
				row(3, against_sales_invoice="SI-X", si_detail="si-row"),
				row(4, custom_deliver_as_qty=1, invoice_qty=0.9),
			],
		)
		with patch.object(dn_events, "release_fully_delivered_so_reservations"), patch.object(
			dn_events, "stamp_bundle_pieces_from_rows"
		), patch.object(dn_events, "sync_batch_master_qty_from_delivery"):
			dn_events._on_submit(doc)
		shown = _qty_messages()
		self.assertEqual(len(shown), 3)
		self.assertFalse(any("Row 1:" in m for m in shown))
		for idx in (2, 3, 4):
			self.assertTrue(any(f"Row {idx}:" in m for m in shown))

	# --- the paths around it --------------------------------------------------

	def test_more_than_the_stock_is_refused(self):
		stock = sum(q for _b, q in self.batches)
		dn = _hand_made_note(flt(stock + 100, 3))
		dn.insert()
		with self.assertRaises(frappe.ValidationError):
			dn.submit()

	def test_typed_batch_cannot_go_below_zero(self):
		# A short typed batch is cleared on Save (TestShortBatchClearedWithoutOrder); more than all
		# the batches hold together is still refused.
		batch, _ = self.batches[0]
		dn = _hand_made_note(flt(sum(q for _, q in self.batches) + 1, 3), batch_no=batch)
		dn.insert()
		with self.assertRaises(frappe.ValidationError):
			dn.submit()

	def test_no_cost_center_is_refused_on_submit(self):
		dn = _hand_made_note(1, cost_center=None)
		dn.insert()
		with self.assertRaises(frappe.ValidationError) as cm:
			dn.submit()
		self.assertIn("Cost Center", str(cm.exception))


class TestShortBatchClearedWithoutOrder(FrappeTestCase):
	"""Demo, 15 Dec 2026: picking the item fills Batch No for Qty 1 (the oldest batch); raising Qty
	past that batch then failed on Submit with 'negative stock'. The short batch is now cleared on Save."""

	def setUp(self):
		if not frappe.db.exists("Item", {"name": ITEM, "item_group": "TRADING", "has_batch_no": 1}):
			self.skipTest(f"{ITEM} not on this site")
		if not frappe.db.exists("Customer", CUSTOMER):
			self.skipTest(f"{CUSTOMER} not on this site")
		self.batches = _batches_oldest_first(ITEM, WAREHOUSE)
		if len(self.batches) < 2:
			self.skipTest(f"{ITEM} has fewer than two batches in {WAREHOUSE}")
		self._no_commit = patch.object(frappe.db, "commit")
		self._no_commit.start()
		frappe.local.message_log = []

	def tearDown(self):
		self._no_commit.stop()
		frappe.local.message_log = []
		frappe.db.rollback()

	def test_short_prefilled_batch_is_cleared_and_oldest_batches_taken(self):
		(first, first_qty), (second, second_qty) = self.batches[:2]
		take = flt(first_qty + min(1, second_qty / 2), 3)
		dn = _hand_made_note(take, batch_no=first)
		dn.insert()
		self.assertFalse(dn.items[0].batch_no)
		self.assertIn("Batch cleared", str(frappe.local.message_log))
		dn.submit()
		dn.reload()
		self.assertEqual(_bundle_batches(dn.items[0]), [(first, first_qty), (second, flt(take - first_qty, 3))])

	def test_batch_that_holds_the_qty_is_kept(self):
		first, first_qty = self.batches[0]
		dn = _hand_made_note(min(1, first_qty), batch_no=first)
		dn.insert()
		self.assertEqual(dn.items[0].batch_no, first)

	def test_order_rows_are_left_alone(self):
		from madhav.doc_events.delivery_note import clear_short_batch_on_rows_without_order

		first, first_qty = self.batches[0]
		dn = _hand_made_note(flt(first_qty + 5, 3), batch_no=first)
		dn.items[0].against_sales_order = "MU-SO-ANY"
		clear_short_batch_on_rows_without_order(dn)
		self.assertEqual(dn.items[0].batch_no, first)
