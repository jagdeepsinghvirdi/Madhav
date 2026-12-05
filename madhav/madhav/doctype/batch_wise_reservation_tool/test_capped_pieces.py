# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""A reservation capped at Submit gets the pieces of the capped qty (team
feedback 7, BWRT 3 follow-up, 3 Dec 2026).

create_fg_stock_reservation (the tool's Submit, Stock Upload) cuts the qty
when the line or the stock changed between Save and Submit. It kept the
staged pieces: 3 pieces with one piece's weight.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.doctype.batch_wise_reservation_tool.test_batch_wise_reservation_tool import (
	COMPANY,
	free_batch_for_open_line,
)


class TestCappedQtyGetsItsPieces(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.case = free_batch_for_open_line()

	def setUp(self):
		if not self.case:
			self.skipTest("no free batch of 3+ pieces for an open order line on this site")
		import madhav.hooks  # noqa: F401  Madhav's patches, as the web workers load them

		self.line, self.wh, self.b = self.case
		self.qty = flt(self.b["available_qty"], 3)
		self.pieces = cint(self.b["pieces"])
		self.tool = self._new_tool()
		self.other = self._new_tool()

	def _new_tool(self):
		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company = COMPANY
		t.posting_date = today()
		t.sales_order = self.line.so
		t.warehouse = self.wh
		t.insert()
		t._reservation_warnings = []
		return t

	def tearDown(self):
		frappe.db.rollback()

	def _reserve(self, qty, pieces):
		line = self.line
		self.tool.create_fg_stock_reservation(
			item_code=line.item_code, warehouse=self.wh, qty=qty, so_qty=line.qty,
			stock_uom=frappe.get_cached_value("Item", line.item_code, "stock_uom"),
			sales_order=line.so, sales_order_item=line.line, batch_no=self.b["batch"], pieces=pieces,
			from_voucher_type="Batch Wise Reservation Tool", from_voucher_no=self.tool.name,
		)
		return frappe.db.sql(
			"""select sre.reserved_qty, sbe.pieces from `tabStock Reservation Entry` sre
			join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
			where sre.from_voucher_no = %s and sre.docstatus = 1""", self.tool.name, as_dict=True)

	def test_line_allowance_shrank_after_save(self):
		# Staged: the whole batch. By Submit the line can take one piece's weight.
		one = bwrt.qty_for_pieces(1, self.qty, self.pieces)
		with patch.object(bwrt, "get_so_line_allowance", return_value=one):
			sre = self._reserve(self.qty, self.pieces)
		self.assertEqual([(flt(s.reserved_qty, 3), cint(s.pieces)) for s in sre], [(one, 1)])  # was 3 pieces
		self.assertTrue(any("Row capped" in w for w in self.tool._reservation_warnings))

	def test_capped_to_part_of_the_pieces(self):
		# Two pieces' weight and a little more: the nearest piece is 2.
		two = bwrt.floor_qty(self.qty / self.pieces * 2.2, 3)
		with patch.object(bwrt, "get_so_line_allowance", return_value=two):
			sre = self._reserve(self.qty, self.pieces)
		self.assertEqual([(flt(s.reserved_qty, 3), cint(s.pieces)) for s in sre], [(two, 2)])

	def test_another_order_took_a_piece(self):
		# Between Save and Submit another order reserved one piece of the batch.
		one = bwrt.qty_for_pieces(1, self.qty, self.pieces)
		self.other.create_fg_stock_reservation(
			item_code=self.line.item_code, warehouse=self.wh, qty=one, so_qty=self.line.qty,
			stock_uom=frappe.get_cached_value("Item", self.line.item_code, "stock_uom"),
			sales_order=self.line.so, sales_order_item=self.line.line, batch_no=self.b["batch"], pieces=1,
			from_voucher_type="Batch Wise Reservation Tool", from_voucher_no=self.other.name,
		)
		sre = self._reserve(self.qty, self.pieces)
		self.assertEqual([(flt(s.reserved_qty, 3), cint(s.pieces)) for s in sre],
			[(flt(self.qty - one, 3), self.pieces - 1)])

	def test_not_capped_keeps_the_staged_pieces(self):
		two = bwrt.qty_for_pieces(2, self.qty, self.pieces)
		sre = self._reserve(two, 2)
		self.assertEqual([(flt(s.reserved_qty, 3), cint(s.pieces)) for s in sre], [(two, 2)])


class TestPiecesForCappedQty(FrappeTestCase):
	"""The sum on its own: MUBT-11879 had 3 pcs / 1.74 t (0.58 t a piece)."""

	def _pieces(self, qty, free_qty=1.74, free_pieces=3):
		f = getattr(bwrt, "pieces_for_capped_qty", None)
		if not f:
			self.fail("no pieces_for_capped_qty")
		with patch.object(bwrt, "batch_piece_limit", return_value=free_pieces):
			return f(qty, "B-1", free_qty)

	def test_nearest_piece(self):
		self.assertEqual(self._pieces(0.58), 1)
		self.assertEqual(self._pieces(1.16), 2)
		self.assertEqual(self._pieces(0.9), 2)
		self.assertEqual(self._pieces(0.2), 0)

	def test_all_the_free_qty_is_all_the_free_pieces(self):
		self.assertEqual(self._pieces(1.74), 3)
		self.assertEqual(self._pieces(1.7396), 3)

	def test_nothing_reserved(self):
		self.assertEqual(self._pieces(0), 0)
