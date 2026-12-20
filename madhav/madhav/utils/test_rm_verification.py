# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-244 (team, 17 Dec 2026): raw-material Purchase Receipts and Purchase Invoices are checked
by Tilak ji (role Raw Material Verifier) before Submit.

Real documents of the 16 Dec copy of live, copied as new drafts dated today; every test rolls
back. The site has not run the patch (shared local database), so the settings are patched in:
the check switched on (Harsh, 18 Dec: on as soon as deployed, anyone may Verify), the default
item groups. The Verified by / on fields are not columns here, so
their values live on the document in memory (as the form sends them back after Verify).
"""

from unittest.mock import patch

import frappe
from frappe.model.workflow import apply_workflow
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate

from madhav.madhav.utils import rm_verification as rv

_dev_mode = None


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


VERIFIER = "tilak@madhavudyog.com"  # Stock roles on the copy, no role that reads invoices
RECEIPT = "RDPRRM26-00603"  # billet RM000085 (RM BILLET/BLOOM) into Raw Material RD, 12 Dec
RECEIPT_RETURN = "RET-RM26-0026"  # return of RM000068
INVOICE_UPDATE_STOCK = "MUP/26-27-06168"  # Unit 3, RM000428 (RAW MATERIAL), Update Stock, Approved
INVOICE_FROM_RECEIPT = "RDPRM/26-27-00822"  # RM000068 from RDPRRM26-00601 (12 Dec)
DEBIT_NOTE = "RMDN/26-27-0044"  # return of RM000068
ACCOUNTS_USER = "erp@madhavudyog.com"  # may Review and Approve in the Purchase Invoice Workflow
OTHER_RM_ITEM = "RM000068"


def _receipt(**kw):
	"""A new draft like the real receipt: same supplier and row, dated today. Its batch bundle and
	QI belong to the real receipt, so they are left off; QC is not part of this check."""
	src = frappe.get_doc("Purchase Receipt", RECEIPT)
	doc = frappe.copy_doc(src)
	doc.docstatus = 0
	doc.posting_date = nowdate()
	doc.set_posting_time = 1
	doc.create_quality_inspection = 0
	doc.supplier_delivery_note = "T-MAD244-" + frappe.generate_hash(length=6)
	for row in doc.items:
		row.serial_and_batch_bundle = None
		row.rejected_serial_and_batch_bundle = None
		row.batch_no = None
		row.quality_inspection = None
	doc.update(kw)
	return doc


def _invoice(name, **kw):
	src = frappe.get_doc("Purchase Invoice", name)
	doc = frappe.copy_doc(src)
	doc.docstatus = 0
	doc.posting_date = nowdate()
	doc.set_posting_time = 1
	doc.bill_no = "T-MAD244-" + frappe.generate_hash(length=6)
	doc.workflow_state = "Draft"
	for row in doc.items:
		row.serial_and_batch_bundle = None
		row.rejected_serial_and_batch_bundle = None
		row.batch_no = None
	doc.update(kw)
	return doc


def _second_row(doc, item_code):
	"""Another raw-material row, not tied to the purchase order."""
	row = frappe.copy_doc(doc.items[0])
	row.name = None
	row.item_code = item_code
	row.purchase_order = row.purchase_order_item = None
	row.material_request = row.material_request_item = None
	return row


def _mark_verified(doc):
	"""What Verify writes (the fields are not columns on this site)."""
	rm_rows, _needed = rv.check_state(doc)
	doc.set(rv.VERIFIED_BY, "tilak@madhavudyog.com")
	doc.set(rv.VERIFIED_ON, frappe.utils.now_datetime())
	doc.set(rv.VERIFIED_ROWS, rv.rows_key(rm_rows))


class TestRawMaterialCheck(FrappeTestCase):
	def setUp(self):
		for doctype, name in (
			("Purchase Receipt", RECEIPT),
			("Purchase Receipt", RECEIPT_RETURN),
			("Purchase Invoice", INVOICE_UPDATE_STOCK),
			("Purchase Invoice", INVOICE_FROM_RECEIPT),
			("Purchase Invoice", DEBIT_NOTE),
		):
			if not frappe.db.exists(doctype, name):
				self.skipTest(f"{name} not on this site")
		self.patches = [
			patch.object(rv, "check_on", return_value=True),
			patch.object(rv, "check_item_groups", return_value=set(rv.DEFAULT_ITEM_GROUPS)),
			patch.object(rv, "receipt_checked", return_value=False),
			# QC is its own step (ERPNext's and Madhav's QI checks): not part of this one
			patch("erpnext.controllers.stock_controller.StockController.validate_inspection"),
			patch("madhav.doc_events.purchase_receipt.ensure_quality_inspections_submitted"),
		]
		self.mocks = [p.start() for p in self.patches]
		self.receipt_checked = self.mocks[2]

	def tearDown(self):
		for p in reversed(self.patches):
			p.stop()
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _refused(self, fn):
		with self.assertRaises(frappe.ValidationError) as cm:
			fn()
		return str(cm.exception)

	# --- Purchase Receipt ------------------------------------------------------

	def test_receipt_submit_refused_until_verified(self):
		doc = _receipt()
		doc.insert()
		msg = self._refused(doc.submit)
		self.assertIn("Raw material receipts must be verified", msg)
		self.assertIn("RM000085", msg)
		self.assertIn("Verify", msg)
		self.assertEqual(frappe.db.get_value("Purchase Receipt", doc.name, "docstatus"), 0)

	def test_message_names_the_verifiers(self):
		doc = _receipt()
		doc.insert()
		with patch.object(rv, "verifier_names", return_value=["Tilak Sharma"]):
			msg = self._refused(doc.submit)
		self.assertIn("Raw material receipts must be verified (Tilak Sharma) before Submit", msg)

	def _verify_as(self, user, doctype, name):
		"""Verify as this user; returns what it writes (the fields are not columns here)."""
		written = {}

		def _write(dt, dn, values, update_modified=True):
			self.assertEqual((dt, dn), (doctype, name))
			written.update(values)

		frappe.set_user(user)
		try:
			with patch.object(rv.frappe.db, "set_value", side_effect=_write):
				rv.verify(doctype, name)
		finally:
			frappe.set_user("Administrator")
		return written

	def test_verify_then_submit(self):
		"""Tilak ji verifies with his own roles: no special role is needed (Harsh, 18 Dec)."""
		if not frappe.db.get_value("User", VERIFIER, "enabled"):
			self.skipTest(f"{VERIFIER} not on this site")
		self.assertNotIn(rv.ROLE, frappe.get_roles(VERIFIER))
		doc = _receipt()
		doc.insert()
		written = self._verify_as(VERIFIER, "Purchase Receipt", doc.name)
		self.assertEqual(written[rv.VERIFIED_BY], VERIFIER)
		self.assertTrue(written[rv.VERIFIED_ON])
		self.assertEqual(written[rv.VERIFIED_ROWS], '["RM000085"]')
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{"reference_doctype": "Purchase Receipt", "reference_name": doc.name, "content": ["like", "%checked by%RM000085%"]},
			)
		)
		doc.update(written)  # the form reloads with the check
		doc.submit()
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.get(rv.VERIFIED_BY), VERIFIER)  # Submit keeps the check

	def test_anyone_who_can_open_it_may_verify(self):
		"""Administrator (any user who can open the draft) verifies; a user who cannot open
		the document cannot (Tilak ji has no read on Purchase Invoice until the patch gives
		his role read)."""
		doc = _receipt()
		doc.insert()
		self.assertEqual(self._verify_as("Administrator", "Purchase Receipt", doc.name)[rv.VERIFIED_BY], "Administrator")
		if not frappe.db.get_value("User", VERIFIER, "enabled") or frappe.has_permission(
			"Purchase Invoice", "read", user=VERIFIER
		):
			return
		inv = _invoice(INVOICE_UPDATE_STOCK)
		inv.insert()
		with self.assertRaises(frappe.PermissionError):
			self._verify_as(VERIFIER, "Purchase Invoice", inv.name)

	def test_verify_without_raw_material_rows_is_refused(self):
		doc = _receipt()
		doc.insert()
		with patch.object(rv, "check_item_groups", return_value={"GASES"}):
			msg = self._refused(lambda: rv.verify("Purchase Receipt", doc.name))
		self.assertIn("No raw-material rows", msg)

	def test_changing_the_item_code_clears_the_check(self):
		doc = _receipt()
		doc.insert()
		_mark_verified(doc)
		row = doc.items[0]
		row.purchase_order = row.purchase_order_item = None  # ERPNext keeps the order's item
		row.item_code = OTHER_RM_ITEM
		doc.save()
		self.assertFalse(doc.get(rv.VERIFIED_BY))
		self.assertFalse(doc.get(rv.VERIFIED_ON))
		self.assertTrue(
			frappe.db.exists(
				"Comment", {"reference_name": doc.name, "content": ["like", "%cleared%"]}
			)
		)
		self.assertIn("must be verified", self._refused(doc.submit))

	def test_adding_a_raw_material_row_clears_the_check(self):
		doc = _receipt()
		doc.insert()
		_mark_verified(doc)
		doc.append("items", _second_row(doc, OTHER_RM_ITEM))
		doc.save()
		self.assertFalse(doc.get(rv.VERIFIED_BY))

	def test_removing_a_raw_material_row_after_save_clears_the_check(self):
		doc = _receipt()
		doc.append("items", _second_row(doc, OTHER_RM_ITEM))
		doc.insert()
		_mark_verified(doc)
		doc.items = [doc.items[0]]
		doc.save()
		self.assertFalse(doc.get(rv.VERIFIED_BY))

	def test_quantity_change_keeps_the_check(self):
		"""QC changes the quantity after the check; the item code is what Tilak ji checks."""
		doc = _receipt()
		doc.insert()
		_mark_verified(doc)
		row = doc.items[0]
		row.qty = row.qty - 1
		row.received_qty = row.qty + row.rejected_qty
		doc.save()
		self.assertEqual(doc.get(rv.VERIFIED_BY), "tilak@madhavudyog.com")
		doc.submit()
		self.assertEqual(doc.docstatus, 1)

	def test_off_when_switched_off(self):
		with patch.object(rv, "check_on", return_value=False):
			doc = _receipt()
			doc.insert()
			doc.submit()
		self.assertEqual(doc.docstatus, 1)

	def test_no_start_date_older_posting_dates_are_checked_too(self):
		"""On as soon as deployed: a draft dated before the deploy is checked too."""
		doc = _receipt(posting_date="2026-11-30")
		self.assertEqual(len(rv.check_state(doc)[1]), 1)

	def test_other_item_groups_are_left_alone(self):
		with patch.object(rv, "check_item_groups", return_value={"RM PLATE"}):
			doc = _receipt()
			doc.insert()
			doc.submit()
		self.assertEqual(doc.docstatus, 1)

	def test_returns_are_left_alone(self):
		ret = frappe.copy_doc(frappe.get_doc("Purchase Receipt", RECEIPT_RETURN))
		ret.posting_date = nowdate()
		self.assertTrue(ret.is_return)
		self.assertEqual(rv.check_state(ret), ([], []))
		rv.before_submit(ret)  # no error
		note = frappe.copy_doc(frappe.get_doc("Purchase Invoice", DEBIT_NOTE))
		note.posting_date = nowdate()
		self.assertTrue(note.is_return)
		self.assertEqual(rv.check_state(note), ([], []))

	def test_internal_supplier_is_left_alone(self):
		doc = _receipt(is_internal_supplier=1)
		self.assertEqual(rv.check_state(doc), ([], []))

	def test_submitted_documents_are_not_touched(self):
		"""validate does nothing on update after submit or cancel; the real receipt keeps its
		values."""
		doc = frappe.get_doc("Purchase Receipt", RECEIPT)
		doc.set(rv.VERIFIED_BY, "x@example.com")
		doc._action = "update_after_submit"
		rv.validate(doc)
		self.assertEqual(doc.get(rv.VERIFIED_BY), "x@example.com")
		doc._action = "cancel"
		rv.validate(doc)
		self.assertEqual(doc.get(rv.VERIFIED_BY), "x@example.com")

	# --- Purchase Invoice ------------------------------------------------------

	def test_invoice_with_update_stock_needs_the_check(self):
		doc = _invoice(INVOICE_UPDATE_STOCK)
		self.assertTrue(doc.update_stock)
		_rm, needed = rv.check_state(doc)
		self.assertEqual([d.item_code for d in needed], ["RM000428"])

	def test_invoice_from_a_checked_receipt_needs_no_second_check(self):
		doc = _invoice(INVOICE_FROM_RECEIPT)
		self.assertEqual(doc.items[0].purchase_receipt, "RDPRRM26-00601")
		_rm, needed = rv.check_state(doc)
		self.assertEqual(len(needed), 1)  # the receipt was not checked
		self.receipt_checked.return_value = True
		rm_rows, needed = rv.check_state(doc)
		self.assertEqual((len(rm_rows), needed), (1, []))
		# ...but not when the invoice row has another item code than the receipt row
		doc.items[0].item_code = "RM000085"
		_rm, needed = rv.check_state(doc)
		self.assertEqual(len(needed), 1)

	def test_workflow_approve_refused_until_verified(self):
		"""Purchase Invoice Workflow: Review, then Approve (submits) is refused with the same
		message; after the check, Approve submits."""
		if not frappe.db.get_value("Workflow", "Purchase Invoice Workflow", "is_active"):
			self.skipTest("Purchase Invoice Workflow not active here")
		if not frappe.db.get_value("User", ACCOUNTS_USER, "enabled"):
			self.skipTest(f"{ACCOUNTS_USER} not on this site")
		doc = _invoice(INVOICE_UPDATE_STOCK)
		doc.insert()
		frappe.set_user(ACCOUNTS_USER)
		doc = apply_workflow(doc, "Review")
		self.assertEqual(doc.workflow_state, "Reviewed")
		msg = self._refused(lambda: apply_workflow(doc, "Approve"))
		self.assertIn("Raw material receipts must be verified", msg)
		self.assertIn("RM000428", msg)
		self.assertEqual(frappe.db.get_value("Purchase Invoice", doc.name, "docstatus"), 0)
		# Verified (the workflow reloads the document from the database, where this site has
		# no Verified by column: the check is taken as done)
		with patch.object(rv, "is_verified", return_value=True):
			doc = apply_workflow(doc, "Approve")
		self.assertEqual((doc.docstatus, doc.workflow_state), (1, "Approved"))


class TestRawMaterialCheckPatch(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_default_groups_exist_on_live_copy(self):
		missing = [g for g in rv.DEFAULT_ITEM_GROUPS if not frappe.db.exists("Item Group", g)]
		self.assertEqual(missing, [])

	def test_patch_parts(self):
		from madhav.patches.v1_0 import mad244_raw_material_check as p

		inserted = []

		class _Row:
			def __init__(self, d):
				self.d = d

			def db_insert(self):
				inserted.append(self.d["item_group"])

		# the child table is not installed on this site (no migrate): rows are not written
		with patch.object(p.frappe, "get_all", return_value=[]), patch.object(p.frappe, "get_doc", _Row):
			p.ensure_default_groups()
		self.assertEqual(inserted, list(rv.DEFAULT_ITEM_GROUPS))
		# an existing list is kept
		inserted.clear()
		with patch.object(p.frappe, "get_all", return_value=["x"]), patch.object(p.frappe, "get_doc", _Row):
			p.ensure_default_groups()
		self.assertEqual(inserted, [])
		# the role goes to Tilak ji only if he exists and is enabled
		from unittest.mock import MagicMock

		user = MagicMock()
		with patch.object(p.frappe, "get_doc", return_value=user):
			with patch.object(p.frappe.db, "get_value", return_value=0):
				p.ensure_verifier()
			user.add_roles.assert_not_called()
			with patch.object(p.frappe.db, "get_value", return_value=1), patch.object(
				p.frappe.db, "exists", return_value=False
			):
				p.ensure_verifier()
			user.add_roles.assert_called_once_with(rv.ROLE)
		# team, 20 Dec: Verify dropped; the patch no longer switches it on
		with patch.object(p.frappe.db, "set_single_value") as set_single:
			p.switch_on()
		set_single.assert_not_called()
		# every field of the patch is in the fixtures
		import json
		import os

		path = os.path.join(os.path.dirname(p.__file__), "..", "..", "fixtures", "custom_field.json")
		names = {f["name"] for f in json.load(open(path))}
		for dt, fields in p.CUSTOM_FIELDS.items():
			for f in fields:
				self.assertIn(f"{dt}-{f['fieldname']}", names)
