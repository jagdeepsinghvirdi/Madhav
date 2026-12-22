"""Stock Report-Sales: stock in For Mill (EXTRA) is free stock (MAD-253, team,
21 Dec 2026). A bar made under an order's Work Order (or an unplanned row's Old
Sales Order) and sent to For Mill showed that order and customer (Kp Green
Engineering FG000465 6.80 m, Reliance FG002541, Namdhari FG003870, Action
Construction FG002295). Customer, PO and order are now blank there; the same
bar in another warehouse still shows the order it was made for."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.stock_report_sales import stock_report_sales as srs

FG = "Finished Goods RD - MUPL"
FOR_MILL = "For Mill (EXTRA) - MUPL"


class TestForMillIsFreeStock(FrappeTestCase):
	def _run(self, stock, reservations=(), made_for=None, filters=None):
		batches = [frappe._dict(name=b, average_length=6.8, pieces=4, batch_qty=q) for (_, b, _), q in stock.items()]
		lines = [frappe._dict(name="L1", length_size=6.8, assorted_length=None, delivery_date=None,
			customer="C1", customer_name="Bravo", po_no="PO-1")]
		heads = {"SO-1": frappe._dict(name="SO-1", customer="C2", customer_name="Kp Green Engineering",
			po_no="PO-KP", delivery_date="2026-12-30")}
		asked = []

		def made_for_orders(bs, include_closed=False):
			asked.extend(bs)
			return {b: v for b, v in (made_for or {}).items() if b in bs}

		def get_all(doctype, *a, **k):
			if doctype == "Batch":
				return batches
			if doctype == "Item":
				return [("FG000465", "A 60X60X5")]
			raise AssertionError(doctype)

		with patch.object(srs, "batch_stock", return_value=stock), \
			patch.object(srs, "batch_pieces", return_value={}), \
			patch.object(srs, "open_reservations", return_value=list(reservations)), \
			patch.object(srs, "made_for_orders", side_effect=made_for_orders), \
			patch.object(srs, "made_for_details", return_value=(heads, {})), \
			patch.object(srs.frappe, "get_all", side_effect=get_all), \
			patch.object(srs.frappe.db, "sql", return_value=lines):
			data = srs.get_data(frappe._dict(filters or {}, show_batch_no=1))
		return data, asked

	def rows(self, data):
		return sorted((r.batch_no, r.warehouse, r.customer_name, r.po_no, r.sales_order, r.reserved) for r in data)

	def test_free_stock_in_for_mill_shows_no_order(self):
		stock = {("FG000465", "B1", FOR_MILL): 0.5, ("FG000465", "B2", FG): 0.5}
		data, asked = self._run(stock, made_for={"B1": ("SO-1", None), "B2": ("SO-1", None)})
		self.assertEqual(self.rows(data), [
			("B1", FOR_MILL, None, None, None, 0),
			("B2", FG, "Kp Green Engineering", "PO-KP", "SO-1", 0),
		])
		self.assertNotIn("B1", asked)

	def test_same_batch_in_for_mill_and_elsewhere(self):
		# Part of the batch was moved out of For Mill: only that part shows the order.
		stock = {("FG000465", "B1", FOR_MILL): 0.3, ("FG000465", "B1", FG): 0.2}
		data, asked = self._run(stock, made_for={"B1": ("SO-1", None)})
		self.assertEqual(self.rows(data), [
			("B1", FG, "Kp Green Engineering", "PO-KP", "SO-1", 0),
			("B1", FOR_MILL, None, None, None, 0),
		])

	def test_customer_or_order_filter_leaves_for_mill_out(self):
		stock = {("FG000465", "B1", FOR_MILL): 0.5}
		made_for = {"B1": ("SO-1", None)}
		self.assertEqual(self._run(stock, made_for=made_for, filters={"customer": ["C2"]})[0], [])
		self.assertEqual(self._run(stock, made_for=made_for, filters={"sales_order": "SO-1"})[0], [])

	def test_reserved_stock_in_for_mill_shows_no_order_but_stays_reserved(self):
		"""Team feedback 22 (22 Dec): FG001063, 0.865 t reserved in For Mill for MU-SO26-00946 before MAD-255,
		still showed Modern Metals. Blank now; Reserved ticked and the bar's own length."""
		stock = {("FG000465", "B1", FOR_MILL): 0.5}
		res = [frappe._dict(sales_order="SO-R", so_detail="L1", warehouse=FOR_MILL, batch_no="B1",
			left_qty=0.5, left_pieces=4)]
		data, _ = self._run(stock, reservations=res, made_for={"B1": ("SO-1", None)})
		self.assertEqual(self.rows(data), [("B1", FOR_MILL, None, None, None, 1)])
		self.assertEqual((data[0].length, data[0].delivery_date, data[0].customer), (6.8, None, None))
		for filters in ({"customer": ["C1"]}, {"sales_order": "SO-R"}):
			self.assertEqual(self._run(stock, reservations=res, filters=filters)[0], [])
		# The same reservation outside For Mill still shows its order.
		stock = {("FG000465", "B1", FG): 0.5}
		res[0].warehouse = FG
		self.assertEqual(self.rows(self._run(stock, reservations=res)[0]), [("B1", FG, "Bravo", "PO-1", "SO-R", 1)])


class TestForMillOnRealData(FrappeTestCase):
	"""Real batches the report maps to an open order, put in For Mill."""

	def test_real_made_for_batches_show_blank_in_for_mill(self):
		rows = frappe.db.sql("""
			select b.name, b.item from tabBatch b
			join `tabStock Entry` se on se.name = b.reference_name and b.reference_doctype = 'Stock Entry'
			join `tabWork Order` wo on wo.name = se.work_order
			join `tabSales Order` so on so.name = wo.sales_order
			where so.docstatus = 1 and so.status != 'Closed'
			order by b.creation desc limit 20""", as_dict=True)
		if not rows:
			self.skipTest("no batch made for an open order")
		made_for = srs.made_for_orders([r.name for r in rows])
		self.assertTrue(made_for)
		stock = {}
		for r in rows:
			stock[(r.item, r.name, FOR_MILL)] = 0.5
			stock[(r.item, r.name, FG)] = 0.5
		with patch.object(srs, "batch_stock", return_value=stock), \
			patch.object(srs, "open_reservations", return_value=[]):
			data = srs.get_data(frappe._dict(show_batch_no=1))
		in_for_mill = [d for d in data if d.warehouse == FOR_MILL]
		elsewhere = [d for d in data if d.warehouse == FG]
		self.assertEqual(len({d.batch_no for d in in_for_mill}), len(rows))
		self.assertEqual([d for d in in_for_mill if d.customer or d.sales_order or d.po_no], [])
		# The same batches outside For Mill still show the order they were made for.
		self.assertEqual({d.batch_no for d in elsewhere if d.sales_order}, set(made_for))
