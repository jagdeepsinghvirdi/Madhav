# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""A return with a typed Batch No is not held to the batch's pieces in stock
(team feedback 7 demo check, 3 Dec 2026).

The Delivery Note form checks Length/Pieces against the batch's pieces in the
row's warehouse (get_max_pieces_for_dn_item). On a return the pieces come
back in, to Rejected, where the batch usually has none: typing the batch on
DCA/26-27/1555's return gave "Batch MUBT-12378 has 0 pieces. Length/Pieces
cannot be 10", reset the pieces to 0 and blocked Save.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.doc_events.delivery_note import get_max_pieces_for_dn_item

AVAILABLE = "madhav.doc_events.delivery_note._batch_available_pieces_for_row"


def _rows(pieces=10, batch_no="MUBT-TEST"):
	return [
		{
			"name": "row-1",
			"idx": 1,
			"item_code": "FG002240",
			"warehouse": "Rejected - MUPL",
			"batch_no": batch_no,
			"serial_and_batch_bundle": None,
			"pieces": pieces,
		}
	]


class TestReturnPieceLimit(FrappeTestCase):
	def test_return_has_no_limit(self):
		with patch(AVAILABLE, return_value=0):
			self.assertIsNone(get_max_pieces_for_dn_item(_rows(), "row-1", is_return=1))

	def test_return_flag_as_sent_by_the_form(self):
		# frappe.call sends arguments as strings, and items as JSON.
		with patch(AVAILABLE, return_value=0):
			self.assertIsNone(get_max_pieces_for_dn_item(json.dumps(_rows()), "row-1", is_return="1"))

	def test_return_does_not_read_stock(self):
		with patch(AVAILABLE, side_effect=AssertionError("stock read on a return")):
			self.assertIsNone(get_max_pieces_for_dn_item(_rows(), "row-1", is_return=1))

	def test_delivery_is_still_limited(self):
		with patch(AVAILABLE, return_value=4):
			self.assertEqual(get_max_pieces_for_dn_item(_rows(), "row-1", is_return=0), 4)
			self.assertEqual(get_max_pieces_for_dn_item(_rows(), "row-1", is_return="0"), 4)

	def test_delivery_without_the_flag_is_still_limited(self):
		# Callers that don't send is_return keep the old limit.
		with patch(AVAILABLE, return_value=0):
			self.assertEqual(get_max_pieces_for_dn_item(_rows(), "row-1"), 0)


QTY_NOTE = "is not equal to Delivery qty"


def _notes(doc):
	"""Messages on_submit shows for this note (its stock helpers stubbed)."""
	from madhav.doc_events import delivery_note as dn

	shown = []
	with patch.object(dn, "release_fully_delivered_so_reservations"), patch.object(
		dn, "stamp_bundle_pieces_from_rows"
	), patch.object(dn, "sync_batch_master_qty_from_delivery"), patch.object(
		dn.frappe.db, "sql", return_value=[]
	), patch.object(dn.frappe, "msgprint", side_effect=lambda msg, *a, **k: shown.append(msg)):
		dn.on_submit(doc)
	return [m for m in shown if QTY_NOTE in m]


def _note_doc(is_return, qty, invoice_qty):
	row = frappe._dict(
		idx=1, item_code="FG002240", warehouse="Rejected - MUPL", batch_no="MUBT-TEST", qty=qty, invoice_qty=invoice_qty
	)
	# Not a frappe._dict: its .items would be the dict method.
	return SimpleNamespace(is_return=is_return, items=[row])


class TestInvoiceQtyNoteOnReturns(FrappeTestCase):
	def test_return_with_a_batch_shows_no_qty_note(self):
		# Invoice Qty keeps the original's 4.76 while 1.587 comes back.
		self.assertEqual(_notes(_note_doc(1, -1.587, 4.76)), [])

	def test_delivery_still_shows_the_qty_note(self):
		notes = _notes(_note_doc(0, 4.716, 4.76))
		self.assertEqual(len(notes), 1)
		self.assertIn("Row 1", notes[0])

	def test_delivery_with_equal_qty_shows_nothing(self):
		self.assertEqual(_notes(_note_doc(0, 4.76, 4.76)), [])


def _delivered_batch_row():
	"""A submitted delivery row of an order line, one batch in its bundle, not returned yet."""
	rows = frappe.db.sql(
		"""
		select dni.name, dni.parent, dni.pieces, dni.qty, sbe.batch_no
		from `tabDelivery Note Item` dni
		join `tabDelivery Note` dn on dn.name = dni.parent
		join `tabSerial and Batch Entry` sbe on sbe.parent = dni.serial_and_batch_bundle
		where dn.docstatus = 1 and ifnull(dn.is_return, 0) = 0 and dn.status != 'Closed'
			and dni.against_sales_order is not null and dni.pieces >= 3 and dni.qty > 0
			and ifnull(dni.returned_qty, 0) = 0
			and (select count(*) from `tabSerial and Batch Entry` x
				where x.parent = dni.serial_and_batch_bundle) = 1
			and (select count(*) from `tabDelivery Note Item` y where y.parent = dn.name) = 1
		order by (dn.name = 'DCA/26-27/1555') desc, dn.posting_date desc
		limit 1
		""",
		as_dict=True,
	)
	return rows[0] if rows else None


class TestReturnWithTypedBatchOnRealData(FrappeTestCase):
	"""DCA/26-27/1555 when the site has it: a third of the pieces back, Batch No typed."""

	def setUp(self):
		import madhav.hooks  # noqa: F401  Madhav's patches, as the web workers load them

		self.case = _delivered_batch_row()
		if not self.case:
			self.skipTest("no single-batch delivery of an order line on this site")

	def tearDown(self):
		frappe.db.rollback()

	def _return_with_typed_batch(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		c = self.case
		ret = make_sales_return(c.parent)
		row = ret.items[0]
		self.pieces = max(1, cint(c.pieces) // 3)
		self.qty = flt(flt(c.qty) * self.pieces / cint(c.pieces), 3)
		row.qty = -self.qty
		row.batch_no = c.batch_no
		row.pieces = self.pieces
		if not ret.naming_series:
			ret.naming_series = frappe.db.get_value("Delivery Note", c.parent, "naming_series")
		return ret, row

	def test_the_form_check_allows_the_typed_pieces(self):
		ret, row = self._return_with_typed_batch()
		items = [
			{
				"name": "row-1",
				"idx": 1,
				"item_code": row.item_code,
				"warehouse": row.warehouse,
				"batch_no": row.batch_no,
				"serial_and_batch_bundle": None,
				"pieces": row.pieces,
			}
		]
		# What the form sends: no limit on the return.
		self.assertIsNone(get_max_pieces_for_dn_item(json.dumps(items), "row-1", is_return=cint(ret.is_return)))
		# The same row as a delivery from that warehouse would be held to its stock.
		self.assertIsNotNone(get_max_pieces_for_dn_item(json.dumps(items), "row-1", is_return=0))

	def test_return_with_typed_batch_saves_submits_and_cancels(self):
		ret, row = self._return_with_typed_batch()
		ret.insert()
		row = ret.items[0]
		self.assertEqual(cint(row.pieces), self.pieces, "typed pieces kept")
		self.assertEqual(row.batch_no, self.case.batch_no)
		shown = []
		real_msgprint = frappe.msgprint

		def keep(msg, *a, **k):
			shown.append(str(msg))
			return real_msgprint(msg, *a, **k)

		with patch.object(frappe, "msgprint", side_effect=keep):
			ret.submit()
		self.assertFalse([m for m in shown if QTY_NOTE in m], "no 'Error with Qty' note on a return")

		sle = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": ret.name, "is_cancelled": 0},
			fields=["warehouse", "actual_qty", "serial_and_batch_bundle"],
		)
		self.assertEqual(len(sle), 1)
		self.assertAlmostEqual(flt(sle[0].actual_qty), self.qty, places=3)
		self.assertEqual(sle[0].warehouse, row.warehouse)
		entries = frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": sle[0].serial_and_batch_bundle},
			fields=["batch_no", "qty"],
		)
		self.assertEqual([e.batch_no for e in entries], [self.case.batch_no])

		ret.reload()
		ret.cancel()
		self.assertFalse(
			frappe.get_all("Stock Ledger Entry", filters={"voucher_no": ret.name, "is_cancelled": 0})
		)
