# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Stock Report-Sales (team, 30 Nov 2026): each batch's stock split into what
is reserved for an order line and what is free."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.stock_report_sales import stock_report_sales as srs

FM = "For Mill (EXTRA) - MUPL"
FG = "Finished Goods RD - MUPL"


def res(line, batch, wh, left, pcs, so="SO-1"):
	return frappe._dict(sales_order=so, so_detail=line, warehouse=wh, batch_no=batch, left_qty=left, left_pieces=pcs)


class TestSplitBatch(FrappeTestCase):
	def test_reserved_then_free(self):
		slices, free = srs.split_batch(10.0, 40, [res("L1", "B1", FG, 4.0, 16)])
		self.assertEqual([(s[1], s[2]) for s in slices], [(4.0, 16)])
		self.assertEqual(free, (6.0, 24))

	def test_reservation_never_takes_more_than_is_there(self):
		slices, free = srs.split_batch(3.0, 12, [res("L1", "B1", FG, 2.0, 8), res("L2", "B1", FG, 2.0, 8)])
		self.assertEqual([(s[1], s[2]) for s in slices], [(2.0, 8), (1.0, 4)])
		self.assertEqual(free, (0, 0))


class TestGetData(FrappeTestCase):
	def _run(self, filters):
		stock = {("FG1", "B1", FG): 10.0, ("FG1", "B2", FM): 2.0, ("FG2", "B3", FG): 5.0}
		pieces = {("B1", FG): 40, ("B2", FM): 8}  # B3 has no piece ledger rows
		reservations = [res("L1", "B1", FG, 4.0, 16), res("L2", "B3", FG, 5.0, 20, so="SO-2")]
		lines = [
			frappe._dict(name="L1", length_size=9.5, assorted_length=None, delivery_date=None,
				customer="C1", customer_name="Bravo", po_no="PO-1"),
			frappe._dict(name="L2", length_size=12, assorted_length="F/L", delivery_date=None,
				customer="C2", customer_name="Alpha", po_no="PO-2"),
		]
		batches = [frappe._dict(name="B1", average_length=9.4, pieces=40, batch_qty=10),
			frappe._dict(name="B2", average_length=6.0, pieces=8, batch_qty=2),
			frappe._dict(name="B3", average_length=12.0, pieces=20, batch_qty=5)]

		def get_all(doctype, *a, **k):
			if doctype == "Batch":
				return batches
			if doctype == "Item":
				return [("FG1", "A 120X120X12"), ("FG2", "A 100X100X10")]
			raise AssertionError(doctype)

		with patch.object(srs, "batch_stock", return_value=stock), \
			patch.object(srs, "batch_pieces", return_value=pieces), \
			patch.object(srs, "open_reservations", return_value=reservations), \
			patch.object(srs.frappe, "get_all", side_effect=get_all), \
			patch.object(srs.frappe.db, "sql", return_value=lines):
			return srs.get_data(frappe._dict(filters))

	def test_reserved_rows_carry_the_order_free_rows_do_not(self):
		rows = [(r.item_name, r.customer_name, r.sales_order, r.warehouse, r.pcs, r.qty) for r in self._run({})]
		self.assertEqual(rows, [
			("A 100X100X10", "Alpha", "SO-2", FG, 20, 5.0),  # pieces from the batch when no piece ledger rows
			("A 120X120X12", "Bravo", "SO-1", FG, 16, 4.0),
			("A 120X120X12", None, None, FM, 8, 2.0),  # free stock: shorter length (6.0 m) first
			("A 120X120X12", None, None, FG, 24, 6.0),
		])

	def test_customer_filter_shows_only_their_reserved_stock(self):
		rows = self._run({"customer": ["C1"]})
		self.assertEqual([(r.sales_order, r.qty) for r in rows], [("SO-1", 4.0)])

	def test_total_equals_stock(self):
		self.assertEqual(sum(r.qty for r in self._run({})), 17.0)
