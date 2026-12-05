# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Customer returns (team feedback 7, Q6, 3 Dec 2026).

Team: "Rejected material cannot be counted as delivered, either on the order or
in the PO Sheet." A return of an order line now starts in the Rejected
warehouse instead of the Finished Goods warehouse it was delivered from, and a
partial credit note with Update Stock takes back only its share of the pieces.
ERPNext itself lowers the line's Delivered Qty and leaves its reservations
alone; the real-data test below holds it to that, with Madhav's patches loaded.
"""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.override import sales_return as sr

MOD = "madhav.madhav.override.sales_return"


def _row(**kw):
	kw.setdefault("so_detail", None)
	return frappe._dict(kw)


def _doc(doctype="Delivery Note", is_return=1, update_stock=0, rows=None):
	return frappe._dict(doctype=doctype, is_return=is_return, update_stock=update_stock,
		company="MADHAV UDYOG PRIVATE LIMITED", items=rows or [])


class TestRejectedWarehouse(FrappeTestCase):
	def test_flagged_warehouse_wins(self):
		with patch(f"{MOD}.frappe.get_all", return_value=["QC Hold - MUPL"]):
			self.assertEqual(sr.rejected_warehouse("MADHAV UDYOG PRIVATE LIMITED"), "QC Hold - MUPL")

	def test_unflagged_rejected_by_name(self):
		# Production: Rejected - MUPL exists but is_rejected_warehouse = 0.
		with patch(f"{MOD}.frappe.get_all", return_value=[]), \
			patch(f"{MOD}.frappe.get_cached_value", return_value="MUPL"), \
			patch(f"{MOD}.frappe.db.exists", return_value=True):
			self.assertEqual(sr.rejected_warehouse("MADHAV UDYOG PRIVATE LIMITED"), "Rejected - MUPL")

	def test_no_rejected_warehouse(self):
		with patch(f"{MOD}.frappe.get_all", return_value=[]), \
			patch(f"{MOD}.frappe.get_cached_value", return_value="XYZ"), \
			patch(f"{MOD}.frappe.db.exists", return_value=False):
			self.assertIsNone(sr.rejected_warehouse("Other Co"))

	def test_local_site_finds_rejected_mupl(self):
		self.assertEqual(sr.rejected_warehouse("MADHAV UDYOG PRIVATE LIMITED"), "Rejected - MUPL")


class TestReturnRowsGoToRejected(FrappeTestCase):
	def setUp(self):
		p = patch(f"{MOD}.rejected_warehouse", return_value="Rejected - MUPL")
		p.start(); self.addCleanup(p.stop)

	def test_delivery_note_return_of_an_order_line(self):
		order_row = _row(warehouse="Finished Goods RD - MUPL", so_detail="LINE-1")
		g3_row = _row(warehouse="Finished Good (GI) U3 - MUPL")  # G3 unit: no order line
		sr.send_order_returns_to_rejected(_doc(rows=[order_row, g3_row]))
		self.assertEqual(order_row.warehouse, "Rejected - MUPL")
		self.assertEqual(g3_row.warehouse, "Finished Good (GI) U3 - MUPL")

	def test_a_delivery_is_not_touched(self):
		row = _row(warehouse="Finished Goods RD - MUPL", so_detail="LINE-1")
		sr.send_order_returns_to_rejected(_doc(is_return=0, rows=[row]))
		self.assertEqual(row.warehouse, "Finished Goods RD - MUPL")

	def test_credit_note_with_update_stock(self):
		row = _row(warehouse="Finished Goods RD - MUPL", so_detail="LINE-1")
		sr.send_order_returns_to_rejected(_doc("Sales Invoice", update_stock=1, rows=[row]))
		self.assertEqual(row.warehouse, "Rejected - MUPL")

	def test_credit_note_without_stock_keeps_its_warehouse(self):
		row = _row(warehouse="Finished Goods RD - MUPL", so_detail="LINE-1")
		sr.send_order_returns_to_rejected(_doc("Sales Invoice", update_stock=0, rows=[row]))
		self.assertEqual(row.warehouse, "Finished Goods RD - MUPL")

	def test_no_rejected_warehouse_leaves_rows(self):
		row = _row(warehouse="Finished Goods RD - MUPL", so_detail="LINE-1")
		with patch(f"{MOD}.rejected_warehouse", return_value=None):
			sr.send_order_returns_to_rejected(_doc(rows=[row]))
		self.assertEqual(row.warehouse, "Finished Goods RD - MUPL")


class TestHooks(FrappeTestCase):
	def test_return_buttons_keep_erpnext_on_live(self):
		# Live release of 5 Dec 2026: returns to Rejected wait for the team's test on demo.
		overrides = frappe.get_hooks("override_whitelisted_methods", app_name="madhav")
		self.assertNotIn("erpnext.stock.doctype.delivery_note.delivery_note.make_sales_return", overrides)
		self.assertNotIn("erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return", overrides)

	def test_invoice_return_pieces_hook(self):
		events = frappe.get_hooks("doc_events", app_name="madhav")
		self.assertIn(f"{MOD}.scale_invoice_return_pieces", events["Sales Invoice"]["before_validate"])


class TestInvoiceReturnPieces(FrappeTestCase):
	def _scale(self, row, update_stock=1, original=frappe._dict(pieces=8, qty=1.0)):
		doc = _doc("Sales Invoice", update_stock=update_stock, rows=[row])
		with patch(f"{MOD}.frappe.db.get_value", return_value=original):
			sr.scale_invoice_return_pieces(doc)
		return row.pieces

	def test_half_the_weight_half_the_pieces(self):
		self.assertEqual(self._scale(_row(sales_invoice_item="SII-1", qty=-0.5, pieces=8)), 4)  # was 8

	def test_whole_row_returned_keeps_all_pieces(self):
		self.assertEqual(self._scale(_row(sales_invoice_item="SII-1", qty=-1.0, pieces=8)), 8)

	def test_typed_count_is_kept(self):
		self.assertEqual(self._scale(_row(sales_invoice_item="SII-1", qty=-0.5, pieces=3)), 3)

	def test_credit_note_without_stock_is_not_touched(self):
		self.assertEqual(self._scale(_row(sales_invoice_item="SII-1", qty=-0.5, pieces=8), update_stock=0), 8)


class TestDeliveryNoteReturnOnRealData(FrappeTestCase):
	"""A partial return of a real delivered order line, through the Return button's method."""

	def tearDown(self):
		frappe.db.rollback()

	def _case(self):
		return frappe.db.sql(
			"""select dn.name dn, dni.name dni, dni.so_detail line, dni.qty, dni.pieces, dni.item_code
			from `tabDelivery Note Item` dni
			join `tabDelivery Note` dn on dn.name = dni.parent
			join `tabSales Order` so on so.name = dni.against_sales_order
			where dn.docstatus = 1 and dn.is_return = 0 and ifnull(dni.custom_deliver_as_qty, 0) = 0
				and ifnull(dn.per_returned, 0) = 0 and so.docstatus = 1 and so.status != 'Closed'
				and dni.qty >= 1 and dni.pieces >= 6 and ifnull(dni.serial_and_batch_bundle, '') != ''
			order by dn.posting_date desc, dn.name desc limit 1""", as_dict=True)

	def _line(self, line):
		from madhav.madhav.override.production_plan import get_delivered_pieces
		from madhav.madhav.report.po_sheet.po_sheet import get_line_dispatch

		soi = frappe.db.get_value("Sales Order Item", line, ["delivered_qty", "returned_qty"], as_dict=True)
		return frappe._dict(
			delivered=flt(soi.delivered_qty, 3), returned=flt(soi.returned_qty, 3),
			dispatch=get_line_dispatch(line), pp_pieces=get_delivered_pieces(line),
			sres=frappe.get_all("Stock Reservation Entry", {"voucher_detail_no": line, "docstatus": 1},
				["name", "status", "reserved_qty", "delivered_qty"], order_by="name"))

	def test_partial_return_is_not_delivered_and_sits_in_rejected(self):
		import madhav.hooks  # noqa: F401  Madhav's patches, as the web workers load them

		case = self._case()
		if not case:
			self.skipTest("no delivered order line to return")
		c = case[0]
		before = self._line(c.line)
		ret = sr.make_delivery_note_return(c.dn)
		ret.items = [r for r in ret.items if r.dn_detail == c.dni]
		back = flt(c.qty / 3, 3)
		ret.items[0].qty = -back
		ret.insert()
		ret.submit()
		row = ret.items[0]
		after = self._line(c.line)

		self.assertEqual(row.warehouse, "Rejected - MUPL")
		self.assertAlmostEqual(after.delivered, before.delivered - back, places=3)
		self.assertAlmostEqual(after.returned, before.returned + back, places=3)
		self.assertAlmostEqual(after.dispatch[1], before.dispatch[1] - back, places=3)
		self.assertEqual(after.dispatch[0], before.dispatch[0] - cint(row.pieces))
		self.assertEqual(after.pp_pieces, before.pp_pieces - cint(row.pieces))
		self.assertEqual(after.sres, before.sres)  # nothing reserved to the order again
		in_rejected = frappe.db.sql(
			"""select sum(actual_qty) from `tabStock Ledger Entry`
			where voucher_no = %s and warehouse = 'Rejected - MUPL' and is_cancelled = 0""", ret.name)[0][0]
		self.assertAlmostEqual(flt(in_rejected), back, places=3)

		ret.reload()
		ret.cancel()
		undone = self._line(c.line)
		self.assertEqual((undone.delivered, undone.returned, undone.dispatch, undone.sres),
			(before.delivered, before.returned, before.dispatch, before.sres))
