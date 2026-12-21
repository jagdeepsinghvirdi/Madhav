# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-229: goods between our own units are internal transfers, not sales.

Stand-ins of the team's own invoices, on the local copy of live (16 Dec):

* Unit 3 -> Unit 1, Update Stock (like MU/G3/26-27/1522): FGG00001 Towers Parts from
  Finished Good (GI) U3 to RFG U1, at the transfer price Rs 80,000 / t, 18 % GST;
* Rolling -> Unit 3, Delivery Note first (like DCA/26-27/1747 and MU/RM/26-27/4329): FS000687
  MC 100X50, batch MUBT-16724, 10 pieces, from Finished Goods to Raw Material U3, then the
  invoice from the note.

The receiving unit then makes its Purchase Invoice from the invoice (Create > Internal Purchase
Invoice). Every test runs the patch's set-up and the start date inside its own transaction and
rolls back. The site's approval workflows are not what is tested (bypassed).
"""

from unittest.mock import patch

import frappe
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, nowdate

from madhav.patches.v1_0 import mad229_own_units_internal as setup_patch

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
UNITS_CUSTOMER = "STP00578"  # the internal customer (was "Madhav Udyog Pvt. Ltd. (Unit-3)")
UNITS_SUPPLIER = "RAW00066"  # the internal supplier "Madhav Udyog Pvt Ltd"
OLD_UNIT1_CUSTOMER = "STP00231"
OLD_UNIT3_SUPPLIER = "GEN00329"
UNIT1_GSTIN, UNIT3_GSTIN = "03AACCM7698B1ZI", "03AACCM7698B2ZH"
UNREALIZED = "INTERUNIT - MUPL"

TOWERS = "FGG00001"
FROM_U3, TO_U1 = "Finished Good (GI) U3 - MUPL", "RFG U1 - MUPL"
SECTION, SECTION_BATCH = "FS000687", "MUBT-16724"
FROM_RD, TO_U3 = "Finished Goods - MUPL", "Raw Material U3 - MUPL"

PI_METHOD = "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_inter_company_purchase_invoice"
_dev_mode = None
_saved = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode, _saved
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()
	_saved = _own_units_state()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()
	_check_nothing_left(_saved)


# --- the set-up must never stay on the site ----------------------------------
# Every test runs the patch's set-up and rolls it back. On 21 Dec it was found committed on the
# local site (STP00578 / RAW00066 internal, start date set), so the next tests and the browser
# checks ran with MAD-229 on. A rollback cannot undo a commit, so the module records what the
# set-up touches before its tests, compares after them, and if anything stayed it puts the old
# values back and fails the run.


def _own_units_state():
	parties = [u[1] for u in setup_patch.UNITS]
	single = lambda doctype, field: frappe.db.sql(
		"select value from `tabSingles` where doctype = %s and field = %s", (doctype, field)
	)
	return {
		"start": single("Accounts Settings", setup_patch.DATE_FIELD),
		"arms_length": single("Stock Settings", "allow_internal_transfer_at_arms_length_price"),
		"customer": frappe.db.get_value(
			"Customer", UNITS_CUSTOMER, ["is_internal_customer", "represents_company", "customer_name"], as_dict=True
		),
		"supplier": frappe.db.get_value(
			"Supplier", UNITS_SUPPLIER, ["is_internal_supplier", "represents_company"], as_dict=True
		),
		"unrealized": frappe.db.get_value("Company", COMPANY, "unrealized_profit_loss_account"),
		"address_links": set(
			frappe.get_all(
				"Dynamic Link", {"parenttype": "Address", "link_name": ["in", parties]}, pluck="name"
			)
		),
		"allowed": set(
			frappe.get_all("Allowed To Transact With", {"parent": ["in", parties]}, pluck="name")
		),
		"repack": {
			f.name: (f.depends_on, f.mandatory_depends_on)
			for f in frappe.get_all(
				"Custom Field",
				{"name": ["in", setup_patch.REPACK_FIELDS]},
				["name", "depends_on", "mandatory_depends_on"],
			)
		},
	}


def _check_nothing_left(before):
	if before is None:
		return
	frappe.db.rollback()
	after = _own_units_state()
	left = sorted(k for k in before if before[k] != after[k])
	if not left:
		return
	_put_back(before, after)
	frappe.db.commit()
	frappe.clear_cache()
	raise AssertionError(f"MAD-229 set-up was committed by a test ({', '.join(left)}): put back as before")


def _put_back(before, after):
	for doctype, field, key in (
		("Accounts Settings", setup_patch.DATE_FIELD, "start"),
		("Stock Settings", "allow_internal_transfer_at_arms_length_price", "arms_length"),
	):
		frappe.db.sql("delete from `tabSingles` where doctype = %s and field = %s", (doctype, field))
		for (value,) in before[key]:
			frappe.db.sql(
				"insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)", (doctype, field, value)
			)
	for doctype, name, key in (("Customer", UNITS_CUSTOMER, "customer"), ("Supplier", UNITS_SUPPLIER, "supplier")):
		if before[key]:
			frappe.db.set_value(doctype, name, dict(before[key]), update_modified=False)
	frappe.db.set_value("Company", COMPANY, "unrealized_profit_loss_account", before["unrealized"], update_modified=False)
	for doctype, key in (("Dynamic Link", "address_links"), ("Allowed To Transact With", "allowed")):
		for name in after[key] - before[key]:
			frappe.db.delete(doctype, {"name": name})
	for name, (depends_on, mandatory) in before["repack"].items():
		frappe.db.set_value(
			"Custom Field", name, {"depends_on": depends_on, "mandatory_depends_on": mandatory}, update_modified=False
		)


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def _whitelisted(cmd):
	"""The method the browser's button runs (after override_whitelisted_methods), from this
	checkout's hooks (developer mode reads them fresh; a test class may have reloaded the site
	config since setUpModule)."""
	frappe.conf.developer_mode = 1
	for hook in reversed(frappe.get_hooks("override_whitelisted_methods", {}).get(cmd, [])):
		cmd = hook
		break
	return frappe.get_attr(cmd)


def _gl(voucher_type, voucher_no):
	"""{account: debit - credit} of the voucher's live GL rows."""
	out = {}
	for g in frappe.get_all(
		"GL Entry",
		{"voucher_type": voucher_type, "voucher_no": voucher_no, "is_cancelled": 0},
		["account", "debit", "credit"],
	):
		out[g.account] = flt(out.get(g.account, 0) + g.debit - g.credit, 2)
	return {a: v for a, v in out.items() if v}


def _sle(voucher_type, voucher_no):
	return {
		s.warehouse: (flt(s.actual_qty, 3), flt(s.stock_value_difference, 2))
		for s in frappe.get_all(
			"Stock Ledger Entry",
			{"voucher_type": voucher_type, "voucher_no": voucher_no, "is_cancelled": 0},
			["warehouse", "actual_qty", "stock_value_difference"],
		)
	}


def _template(doctype, filters):
	name = frappe.get_all(doctype, filters, pluck="name", order_by="posting_date desc", limit=1)
	return frappe.get_doc(doctype, name[0]) if name else None


def _set_start(value):
	frappe.db.set_single_value("Accounts Settings", setup_patch.DATE_FIELD, value)


class OwnUnitsTestCase(FrappeTestCase):
	def setUp(self):
		for doctype, name in (
			("Company", COMPANY),
			("Customer", UNITS_CUSTOMER),
			("Supplier", UNITS_SUPPLIER),
			("Item", TOWERS),
			("Item", SECTION),
			("Batch", SECTION_BATCH),
			("Account", UNREALIZED),
		):
			if not frappe.db.exists(doctype, name):
				self.skipTest(f"{doctype} {name} not on this site")
		self.unit3_template = _template(
			"Sales Invoice",
			{"customer": OLD_UNIT1_CUSTOMER, "docstatus": 1, "update_stock": 1, "is_return": 0, "company": COMPANY},
		)
		self.rolling_template = _template(
			"Delivery Note",
			{"customer": UNITS_CUSTOMER, "docstatus": 1, "is_return": 0, "name": ["like", "DCA/%"], "company": COMPANY},
		)
		if not (self.unit3_template and self.rolling_template):
			self.skipTest("no Unit 3 invoice to Unit 1 / Rolling note to Unit-3 to copy")
		# Cleanups, not tearDown: they also run when setUp fails after the set-up below (a
		# skipped tearDown left the set-up and the patches open for the next test). Last in, first
		# out: the patches stop, then the rollback.
		self.addCleanup(frappe.db.rollback)
		self._workflow = patch.object(Document, "validate_workflow", lambda self: None)
		self._workflow.start()
		self.addCleanup(self._workflow.stop)
		# ERPNext reads the arm's-length setting from the shared document cache; another process on
		# the shared site can cache the committed value (off) while this test's set-up is
		# uncommitted. Read it from this transaction instead.
		_cached = frappe.get_cached_value

		def _cached_value(doctype, name, *args, **kwargs):
			if doctype == "Stock Settings" and args and args[0] == "allow_internal_transfer_at_arms_length_price":
				return frappe.db.get_single_value("Stock Settings", args[0])
			return _cached(doctype, name, *args, **kwargs)

		self._settings = patch.object(frappe, "get_cached_value", _cached_value)
		self._settings.start()
		self.addCleanup(self._settings.stop)
		setup_patch.set_up(COMPANY)
		_set_start(nowdate())

	# --- the team's two kinds of document --------------------------------

	def unit3_invoice(self, customer=UNITS_CUSTOMER, qty=10, target=TO_U1, **kw):
		"""Unit 3's Update Stock invoice to Unit 1, as the form fills it from the customer and
		the last real one (addresses, taxes, cost center, branch)."""
		t = self.unit3_template
		si = frappe.new_doc("Sales Invoice")
		si.update(
			{
				"company": COMPANY,
				"customer": customer,
				"naming_series": t.naming_series,
				"posting_date": nowdate(),
				"set_posting_time": 1,
				"update_stock": 1,
				"company_address": t.company_address,
				"customer_address": t.customer_address,  # Unit 1's address (03AACCM7698B1ZI)
				"shipping_address_name": t.customer_address,
				"cost_center": t.cost_center,
				"branch": t.get("branch"),
				"taxes_and_charges": t.taxes_and_charges,
				"set_warehouse": FROM_U3,
			}
		)
		si.append(
			"items",
			{
				"item_code": TOWERS,
				"qty": qty,
				"rate": 80000,
				"warehouse": FROM_U3,
				"target_warehouse": target,
				"cost_center": t.cost_center,
				"branch": t.get("branch"),
			},
		)
		for tax in t.taxes:
			si.append("taxes", self._tax_row(tax, t))
		si.update(kw)
		return si

	def rolling_note(self, naming_series=None, target=TO_U3, **kw):
		"""Rolling's Delivery Note to Unit-3 (DCA series), as the last real one."""
		t = self.rolling_template
		dn = frappe.new_doc("Delivery Note")
		dn.update(
			{
				"company": COMPANY,
				"customer": UNITS_CUSTOMER,
				"naming_series": naming_series or t.naming_series,
				"posting_date": nowdate(),
				"set_posting_time": 1,
				"customer_address": t.customer_address,  # Unit-3 (03AACCM7698B2ZH)
				"shipping_address_name": t.shipping_address_name,
				"company_address": t.company_address,
				"cost_center": t.cost_center,
				"branch": t.get("branch"),
				"taxes_and_charges": t.taxes_and_charges,
				"set_target_warehouse": target,
			}
		)
		dn.append(
			"items",
			{
				"item_code": SECTION,
				"qty": 5,
				"rate": 50000,
				"warehouse": FROM_RD,
				"use_serial_batch_fields": 1,
				"batch_no": SECTION_BATCH,
				"pieces": 10,
				"cost_center": t.cost_center,
				"branch": t.get("branch"),
			},
		)
		for tax in t.taxes:
			dn.append("taxes", self._tax_row(tax, t))
		dn.update(kw)
		return dn

	def invoice_of(self, note):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		si = make_sales_invoice(note.name)
		si.naming_series = "MU/RM/26-27/.####"
		for row in si.get("taxes") or []:
			row.cost_center = row.cost_center or si.cost_center
			if row.meta.has_field("branch"):
				row.branch = row.get("branch") or si.get("branch")
		return si

	def purchase_of(self, invoice):
		return _whitelisted(PI_METHOD)(invoice.name)

	@staticmethod
	def _tax_row(tax, parent):
		row = {k: tax.get(k) for k in ("charge_type", "account_head", "rate", "description", "gst_tax_type")}
		row["cost_center"] = tax.cost_center or parent.cost_center
		if tax.get("branch") or parent.get("branch"):
			row["branch"] = tax.get("branch") or parent.get("branch")
		return row

	def assertNoSaleOrPurchase(self, gl):
		for account in gl:
			for word in ("Sales", "Debtors", "Creditors", "Cost of Goods Sold", "Stock Received But Not Billed"):
				self.assertNotIn(word, account, gl)


class TestUnit3ToUnit1(OwnUnitsTestCase):
	def test_invoice_books_only_the_gst(self):
		si = self.unit3_invoice()
		si.insert()
		self.assertEqual(si.is_internal_customer, 1)
		self.assertEqual(si.billing_address_gstin, UNIT1_GSTIN)
		self.assertEqual(si.company_gstin, UNIT3_GSTIN)
		self.assertEqual(flt(si.items[0].rate), 80000)  # the transfer price stays on the GST invoice
		si.submit()

		tax = flt(si.total_taxes_and_charges, 2)
		self.assertEqual(tax, 144000)
		gl = _gl("Sales Invoice", si.name)
		self.assertNoSaleOrPurchase(gl)
		self.assertEqual(gl[UNREALIZED], tax)
		self.assertEqual(gl["Output Tax CGST - MUPL"] + gl["Output Tax SGST - MUPL"], -tax)
		self.assertEqual(si.status, "Internal Transfer")
		self.assertEqual(flt(si.outstanding_amount), 0)

		# the goods move at cost: what leaves Unit 3 arrives at Unit 1
		sle = _sle("Sales Invoice", si.name)
		self.assertEqual(sle[FROM_U3][0], -10)
		self.assertEqual(sle[TO_U1][0], 10)
		self.assertAlmostEqual(sle[TO_U1][1], -sle[FROM_U3][1], places=0)

	def test_purchase_invoice_from_the_invoice(self):
		si = self.unit3_invoice()
		si.insert()
		si.submit()
		pi = self.purchase_of(si)
		self.assertEqual(pi.supplier, UNITS_SUPPLIER)
		self.assertEqual(pi.update_stock, 0)  # the invoice already put the goods in RFG U1
		self.assertEqual(pi.bill_no, si.name)
		self.assertEqual(pi.cost_center, "Unit 1 - MUPL")
		self.assertTrue(pi.naming_series.startswith("MUP/"))
		pi.insert()
		self.assertEqual(pi.is_internal_supplier, 1)
		self.assertEqual(pi.company_gstin, UNIT1_GSTIN)
		self.assertEqual(pi.supplier_gstin, UNIT3_GSTIN)
		pi.submit()

		gl = _gl("Purchase Invoice", pi.name)
		self.assertNoSaleOrPurchase(gl)
		tax = flt(pi.total_taxes_and_charges, 2)
		self.assertEqual(tax, flt(si.total_taxes_and_charges, 2))
		self.assertEqual(gl[UNREALIZED], -tax)
		self.assertEqual(gl["Input Tax CGST - MUPL"] + gl["Input Tax SGST - MUPL"], tax)
		self.assertFalse(_sle("Purchase Invoice", pi.name))
		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "inter_company_invoice_reference"), pi.name)

		# both sides together: INTERUNIT back to nothing
		self.assertEqual(_gl("Sales Invoice", si.name)[UNREALIZED] + gl[UNREALIZED], 0)

		# cancel the purchase, then the invoice: nothing is left
		pi.reload()
		pi.cancel()
		si.reload()
		si.cancel()
		self.assertFalse(_gl("Sales Invoice", si.name))
		self.assertFalse(_sle("Sales Invoice", si.name))

	def test_a_second_purchase_invoice_is_refused(self):
		si = self.unit3_invoice()
		si.insert()
		si.submit()
		self.purchase_of(si).insert().submit()
		with self.assertRaises(frappe.ValidationError):
			self.purchase_of(si)

	def test_target_warehouse_is_needed(self):
		si = self.unit3_invoice(target=None)
		with self.assertRaises(frappe.ValidationError) as cm:
			si.insert()
		self.assertIn("Target Warehouse", str(cm.exception))

	def test_target_warehouse_at_the_billed_unit(self):
		si = self.unit3_invoice(target="Raw Material U3 - MUPL")  # Unit 3's own, billed to Unit 1
		with self.assertRaises(frappe.ValidationError) as cm:
			si.insert()
		self.assertIn(UNIT3_GSTIN, str(cm.exception))

	def test_return_puts_the_goods_back(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		si = self.unit3_invoice()
		si.insert()
		si.submit()
		ret = _whitelisted("erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return")(si.name)
		ret.items[0].qty = -4
		ret.insert()
		self.assertEqual(ret.is_internal_customer, 1)
		ret.submit()
		gl = _gl("Sales Invoice", ret.name)
		self.assertNoSaleOrPurchase(gl)
		self.assertEqual(gl[UNREALIZED], flt(ret.total_taxes_and_charges, 2))  # negative: GST reversed
		self.assertLess(gl[UNREALIZED], 0)
		sle = _sle("Sales Invoice", ret.name)
		self.assertEqual(sle[TO_U1][0], -4)
		self.assertEqual(sle[FROM_U3][0], 4)
		ret.reload()
		ret.cancel()
		si.reload()
		si.cancel()

	def test_old_unit1_customer_is_refused(self):
		si = self.unit3_invoice(customer=OLD_UNIT1_CUSTOMER)
		with self.assertRaises(frappe.ValidationError) as cm:
			si.insert()
		self.assertIn(UNITS_CUSTOMER, str(cm.exception))


class TestRollingToUnit3(OwnUnitsTestCase):
	def test_note_invoice_and_purchase(self):
		dn = self.rolling_note()
		dn.insert()
		self.assertEqual(dn.is_internal_customer, 1)
		self.assertEqual(dn.items[0].target_warehouse, TO_U3)  # from Set Target Warehouse
		dn.submit()
		self.assertEqual(dn.status, "To Bill")  # DCA notes are invoiced, not closed
		gl = _gl("Delivery Note", dn.name)
		self.assertNoSaleOrPurchase(gl)
		sle = _sle("Delivery Note", dn.name)
		self.assertEqual(sle[FROM_RD][0], -5)
		self.assertEqual(sle[TO_U3][0], 5)
		self.assertAlmostEqual(sle[TO_U3][1], -sle[FROM_RD][1], places=0)
		# the pieces follow the stock
		pieces = dict(
			frappe.db.sql(
				"""select warehouse, sum(actual_qty) from `tabPiece Stock Ledger Entry`
				where voucher_no = %s and is_cancelled = 0 group by warehouse""",
				dn.name,
			)
		)
		self.assertEqual(flt(pieces.get(FROM_RD)), -10)
		self.assertEqual(flt(pieces.get(TO_U3)), 10)

		si = self.invoice_of(dn)
		si.insert()
		self.assertEqual(si.is_internal_customer, 1)
		si.submit()
		gl = _gl("Sales Invoice", si.name)
		self.assertNoSaleOrPurchase(gl)
		self.assertEqual(gl[UNREALIZED], flt(si.total_taxes_and_charges, 2))
		self.assertFalse(_sle("Sales Invoice", si.name))

		pi = self.purchase_of(si)
		self.assertEqual(pi.cost_center, "Unit 3 - MUPL")
		self.assertEqual(pi.update_stock, 0)
		pi.insert()
		self.assertEqual(pi.company_gstin, UNIT3_GSTIN)
		self.assertEqual(pi.supplier_gstin, UNIT1_GSTIN)
		pi.submit()
		gl = _gl("Purchase Invoice", pi.name)
		self.assertNoSaleOrPurchase(gl)
		self.assertEqual(gl[UNREALIZED], -flt(si.total_taxes_and_charges, 2))

		for doc in (pi, si, dn):
			doc.reload()
			doc.cancel()
		self.assertFalse(_sle("Delivery Note", dn.name))

	def test_no_purchase_receipt_after_the_note(self):
		"""The note put the goods in Raw Material U3: an Internal Purchase Receipt would move them again."""
		from erpnext.stock.doctype.delivery_note.delivery_note import make_inter_company_purchase_receipt

		dn = self.rolling_note()
		dn.insert()
		dn.submit()
		pr = make_inter_company_purchase_receipt(dn.name)
		with self.assertRaises(frappe.ValidationError) as cm:
			pr.insert()
		self.assertIn("no Purchase Receipt is needed", str(cm.exception))

	def test_note_needs_a_target_warehouse(self):
		dn = self.rolling_note(target=None)
		with self.assertRaises(frappe.ValidationError) as cm:
			dn.insert()
		self.assertIn("Target Warehouse", str(cm.exception))

	def test_challan_stays_as_before(self):
		dn = self.rolling_note(naming_series="TRF1/2627/.####", target=None, taxes_and_charges=None, taxes=[])
		dn.insert()
		self.assertEqual(dn.is_internal_customer, 0)

	def test_invoice_moves_the_goods(self):
		"""An internal invoice of a stock item comes from a note or uses Update Stock."""
		si = self.unit3_invoice(update_stock=0)
		with self.assertRaises(frappe.ValidationError) as cm:
			si.insert()
		self.assertIn("Delivery Note", str(cm.exception))

	def test_unit3_invoice_is_not_blocked_by_rollings_waiting_note(self):
		from madhav.doc_events.sales_invoice import notes_waiting_to_be_billed

		dn = self.rolling_note()
		dn.insert()
		dn.submit()
		si = self.unit3_invoice()
		si.items[0].item_code = SECTION
		si.is_internal_customer = 1
		si.company_gstin = UNIT3_GSTIN
		self.assertEqual(notes_waiting_to_be_billed(si), [])
		si.company_gstin = UNIT1_GSTIN  # Rolling's own invoice still sees its note
		self.assertEqual([n.name for n in notes_waiting_to_be_billed(si)], [dn.name])


class TestStartDate(OwnUnitsTestCase):
	def test_before_the_start_it_is_a_sale(self):
		_set_start(add_days(nowdate(), 1))
		si = self.unit3_invoice(target=None)
		si.items[0].target_warehouse = None
		si.insert()
		self.assertEqual(si.is_internal_customer, 0)
		si.submit()
		gl = _gl("Sales Invoice", si.name)
		self.assertIn("Debtors - MUPL", gl)
		self.assertNotIn(UNREALIZED, gl)

	def test_empty_date_is_off(self):
		_set_start(None)
		si = self.unit3_invoice(target=None)
		si.insert()
		self.assertEqual(si.is_internal_customer, 0)

	def test_invoice_follows_its_old_note(self):
		_set_start(add_days(nowdate(), 1))
		dn = self.rolling_note(target=None, set_target_warehouse=None)
		dn.insert()
		self.assertEqual(dn.is_internal_customer, 0)
		dn.submit()
		_set_start(nowdate())
		si = self.invoice_of(dn)
		si.insert()
		self.assertEqual(si.is_internal_customer, 0)

	def test_return_of_an_old_sale_stays_a_sale(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		_set_start(add_days(nowdate(), 1))
		si = self.unit3_invoice(target=None)
		si.insert()
		si.submit()
		_set_start(nowdate())
		ret = make_sales_return(si.name)
		ret.insert()
		self.assertEqual(ret.is_internal_customer, 0)


class TestPurchaseSide(OwnUnitsTestCase):
	def _typed_purchase(self, supplier=UNITS_SUPPLIER, bill_no="X/1"):
		"""A purchase from the unit typed by hand, like the 249 Update Stock ones since October
		(no Purchase Receipt or Order behind it)."""
		name = frappe.db.sql(
			"""select pi.name from `tabPurchase Invoice` pi
			where pi.supplier = %s and pi.docstatus = 1 and pi.is_return = 0 and pi.update_stock = 1
				and not exists (select 1 from `tabPurchase Invoice Item` i where i.parent = pi.name
					and (ifnull(i.purchase_receipt, '') != '' or ifnull(i.purchase_order, '') != ''))
			order by pi.posting_date desc limit 1""",
			UNITS_SUPPLIER,
		)
		if not name:
			self.skipTest("no purchase from the unit to copy")
		t = frappe.get_doc("Purchase Invoice", name[0][0])
		pi = frappe.copy_doc(t)
		pi.docstatus = 0  # a new draft, as typed
		if pi.meta.has_field("workflow_state"):
			pi.workflow_state = None
		pi.supplier = supplier
		pi.posting_date = nowdate()
		pi.set_posting_time = 1
		pi.bill_no = bill_no
		pi.bill_date = nowdate()
		pi.due_date = nowdate()
		pi.payment_schedule = []
		pi.payment_terms_template = None
		return pi

	def test_a_typed_purchase_is_refused(self):
		pi = self._typed_purchase()
		with self.assertRaises(frappe.ValidationError) as cm:
			pi.insert()
		self.assertIn("Internal Purchase Invoice", str(cm.exception))

	def test_the_old_unit3_supplier_is_refused(self):
		pi = self._typed_purchase(supplier=OLD_UNIT3_SUPPLIER)
		pi.supplier_address = None
		with self.assertRaises(frappe.ValidationError) as cm:
			pi.insert()
		self.assertIn("Internal Purchase Invoice", str(cm.exception))

	def test_purchase_for_an_old_sale_stays_a_purchase(self):
		_set_start(add_days(nowdate(), 1))
		si = self.unit3_invoice(target=None)
		si.insert()
		si.submit()
		_set_start(nowdate())
		pi = self._typed_purchase(bill_no=si.name)
		pi.insert()
		self.assertEqual(pi.is_internal_supplier, 0)


class TestSetUpPatch(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_units_become_the_internal_customer_and_supplier(self):
		if not frappe.db.exists("Customer", UNITS_CUSTOMER):
			self.skipTest("unit customer not on this site")
		setup_patch.set_up(COMPANY)
		c = frappe.db.get_value(
			"Customer", UNITS_CUSTOMER, ["is_internal_customer", "represents_company", "customer_name"], as_dict=True
		)
		self.assertEqual((c.is_internal_customer, c.represents_company), (1, COMPANY))
		self.assertEqual(c.customer_name, "Madhav Udyog Pvt. Ltd.")
		s = frappe.db.get_value("Supplier", UNITS_SUPPLIER, ["is_internal_supplier", "represents_company"], as_dict=True)
		self.assertEqual((s.is_internal_supplier, s.represents_company), (1, COMPANY))
		# the old unit parties are left as they are
		self.assertEqual(frappe.db.get_value("Customer", OLD_UNIT1_CUSTOMER, "is_internal_customer"), 0)
		self.assertEqual(frappe.db.get_value("Supplier", OLD_UNIT3_SUPPLIER, "is_internal_supplier"), 0)
		# an address for each GSTIN
		for doctype, party, gstin in (("Customer", UNITS_CUSTOMER, UNIT1_GSTIN), ("Supplier", UNITS_SUPPLIER, UNIT3_GSTIN)):
			self.assertTrue(
				frappe.db.sql(
					"""select 1 from `tabAddress` a join `tabDynamic Link` dl on dl.parent = a.name
					where dl.link_doctype = %s and dl.link_name = %s and a.gstin = %s""",
					(doctype, party, gstin),
				),
				(party, gstin),
			)
		self.assertEqual(
			frappe.db.get_single_value("Stock Settings", "allow_internal_transfer_at_arms_length_price"), 1
		)
		self.assertEqual(frappe.db.get_value("Company", COMPANY, "unrealized_profit_loss_account"), UNREALIZED)

		links = frappe.db.count("Dynamic Link", {"parenttype": "Address"})
		setup_patch.set_up(COMPANY)  # again: nothing changes
		self.assertEqual(frappe.db.count("Dynamic Link", {"parenttype": "Address"}), links)
