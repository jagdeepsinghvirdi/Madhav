# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

import unittest
from unittest.mock import patch

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
import frappe

from madhav.madhav.doctype.party_transfer import party_transfer as pt
from madhav.madhav.doctype.party_transfer.party_transfer import length_fits, proportional_pieces, suggested_pieces
from madhav.madhav.utils.production_demand import is_free_stock_source


class TestPartyTransferHelpers(unittest.TestCase):
	def test_pieces_follow_qty(self):
		self.assertEqual(proportional_pieces(2, 10, 100), 20)

	def test_full_qty_moves_all_pieces(self):
		self.assertEqual(proportional_pieces(10, 10, 99), 99)
		self.assertEqual(proportional_pieces(9.9998, 10, 99), 99)

	def test_pieces_never_exceed_reserved(self):
		self.assertEqual(proportional_pieces(9.99, 10, 3), 3)

	def test_no_pieces_on_source(self):
		self.assertEqual(proportional_pieces(5, 10, 0), 0)
		self.assertEqual(proportional_pieces(5, 0, 10), 0)

	def test_rounding_is_to_nearest(self):
		self.assertEqual(proportional_pieces(1.04, 10, 100), 10)
		self.assertEqual(proportional_pieces(1.06, 10, 100), 11)

	def test_source_type_classes(self):
		from madhav.madhav.utils.production_demand import source_type_for

		self.assertEqual(source_type_for("Finish Work Order"), "Production")
		self.assertEqual(source_type_for("Stock Transfer"), "Production")
		self.assertEqual(source_type_for("Batch Wise Reservation Tool"), "Spare")
		self.assertEqual(source_type_for("Party Transfer"), "Spare")
		self.assertEqual(source_type_for(None), "Other")
		self.assertEqual(source_type_for("Pick List"), "Other")

	def test_source_types(self):
		self.assertTrue(is_free_stock_source("Batch Wise Reservation Tool"))
		self.assertTrue(is_free_stock_source("Party Transfer"))
		self.assertFalse(is_free_stock_source("Finish Work Order"))
		self.assertFalse(is_free_stock_source("Stock Transfer"))
		self.assertFalse(is_free_stock_source(None))

	def test_suggested_pieces_rules(self):
		self.assertEqual(suggested_pieces(10, 10, 99), 99)  # all qty, all pieces
		self.assertEqual(suggested_pieces(9.5, 10, 3), 2)  # part qty leaves a piece
		self.assertEqual(suggested_pieces(0.001, 10, 50), 1)  # at least one piece
		self.assertEqual(suggested_pieces(2, 10, 100), 20)
		self.assertEqual(suggested_pieces(5, 10, 0), 0)  # source has no pieces
		self.assertEqual(suggested_pieces(5, 10, 1), 1)  # a single piece can't be split


class TestOtherLength(unittest.TestCase):
	"""Party Transfer takes any length of the same item and marks the others."""

	def fits(self, so_length, length):
		window = (so_length - 2, so_length + 2, so_length) if so_length else (None, None, 0)
		with patch.object(bwrt, "get_so_length_window", return_value=window):
			return length_fits("SOI-1", length)

	def test_inside_window(self):
		# MU-SO26-00594 line FG001394 length 8.8: 8.5, 8.8, 9.0 fit.
		self.assertTrue(self.fits(8.8, 8.5))
		self.assertTrue(self.fits(8.8, 10.8))

	def test_outside_window_is_other_length(self):
		# 6.4 and 11.7 were hidden before; now listed as other length.
		self.assertFalse(self.fits(8.8, 6.4))
		self.assertFalse(self.fits(8.8, 11.7))

	def test_line_without_length_takes_anything(self):
		self.assertTrue(self.fits(0, 6.4))


class TestPiecesGiveQty(unittest.TestCase):
	"""Team feedback 7, BWRT 3: pieces -> qty as well as qty -> pieces.
	A reservation of 3 pieces, 1.74 t (batch MUBT-11879)."""

	def test_qty_for_pieces(self):
		self.assertEqual(pt.qty_for_moved_pieces(1, 1.74, 3), 0.58)
		self.assertEqual(pt.qty_for_moved_pieces(2, 1.74, 3), 1.16)
		self.assertEqual(pt.qty_for_moved_pieces(3, 1.74, 3), 1.74)  # all pieces, all the qty
		self.assertEqual(pt.qty_for_moved_pieces(3, 1.7449, 3), 1.745)  # counts as full on the server
		self.assertEqual(pt.qty_for_moved_pieces(0, 1.74, 3), 0)
		self.assertEqual(pt.qty_for_moved_pieces(1, 0.62, 1), 0.62)  # single piece

	def test_what_either_direction_fills_in_matches(self):
		for qty in (0.001, 0.3, 0.58, 1.0, 1.16, 1.5, 1.7, 1.74):
			pieces = suggested_pieces(qty, 1.74, 3)
			self.assertTrue(pt.pieces_match_qty(qty, pieces, 1.74, 3), (qty, pieces))
		for pieces in (1, 2, 3):
			self.assertTrue(pt.pieces_match_qty(pt.qty_for_moved_pieces(pieces, 1.74, 3), pieces, 1.74, 3))

	def test_pieces_changed_without_the_qty_do_not_match(self):
		self.assertFalse(pt.pieces_match_qty(1.5, 1, 1.74, 3))
		self.assertFalse(pt.pieces_match_qty(0.58, 2, 1.74, 3))

	def test_reservation_without_pieces_is_not_checked(self):
		self.assertTrue(pt.pieces_match_qty(1.0, 0, 1.74, 0))


class TestRowsWithPieces(unittest.TestCase):
	"""validate_rows on a fake reservation of 3 pieces, 1.74 t."""

	def _doc(self, qty, pieces):
		return frappe.get_doc({
			"doctype": "Party Transfer",
			"company": "C",
			"item_code": "FG-X",
			"to_sales_order": "SO-B",
			"to_sales_order_item": "SOI-B",
			"items": [{
				"stock_reservation_entry": "SRE-A", "batch_no": "MUBT-11879",
				"transfer_qty": qty, "transfer_pieces": pieces,
			}],
		})

	def _validate_rows(self, doc):
		source = frappe._dict(
			item_code="FG-X", sales_order="SO-A", sales_order_item="SOI-A", company="C",
			customer="A", customer_name="A", warehouse="W", length=9.6, section_weight=59.96,
			open_qty=1.74, open_pieces=3, from_voucher_type="Batch Wise Reservation Tool",
		)
		with patch.object(pt, "get_open_reservation", return_value=source), \
			patch.object(pt, "length_fits", return_value=True), \
			patch.object(frappe, "has_permission", return_value=True):
			doc.validate_rows()
		return doc.items[0]

	def test_pieces_alone_give_the_qty(self):
		row = self._validate_rows(self._doc(0, 2))
		self.assertEqual((row.transfer_qty, row.transfer_pieces), (1.16, 2))

	def test_all_pieces_alone_move_everything(self):
		row = self._validate_rows(self._doc(0, 3))
		self.assertEqual((row.transfer_qty, row.transfer_pieces), (1.74, 3))

	def test_qty_alone_still_gives_the_pieces(self):
		row = self._validate_rows(self._doc(1.0, 0))
		self.assertEqual(row.transfer_pieces, 2)

	def test_pieces_out_of_step_with_the_qty_are_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._validate_rows(self._doc(1.5, 1))

	def test_a_pieces_only_row_is_kept(self):
		doc = self._doc(0, 2)
		with patch.object(pt.PartyTransfer, "set_destination_details"), \
			patch.object(pt.PartyTransfer, "validate_rows"), \
			patch.object(pt.PartyTransfer, "validate_destination_allowance"):
			doc.validate()
		self.assertEqual(len(doc.items), 1)


class TestOrderLineLabel(unittest.TestCase):
	"""Team feedback 14 (15 Dec): the To Order Line picker shows the item name beside the item code."""

	def line(self, **kw):
		base = frappe._dict(
			idx=1, item_code="FG001118", item_name="A 150X150X12 HT E410 BR", stock_qty=2.912,
			delivered_qty=0, conversion_factor=1, stock_reserved_qty=0, length_size=8.25,
		)
		base.update(kw)
		return base

	def test_item_name_beside_code(self):
		self.assertEqual(
			pt.order_line_label(self.line()),
			"#1 FG001118 A 150X150X12 HT E410 BR | pending 2.912 | reserved 0 | len 8.25",
		)

	def test_pending_after_delivery_and_reserved(self):
		label = pt.order_line_label(self.line(idx=2, stock_qty=10, delivered_qty=7.882, stock_reserved_qty=0.715, length_size=8))
		self.assertEqual(label, "#2 FG001118 A 150X150X12 HT E410 BR | pending 2.118 | reserved 0.715 | len 8")

	def test_no_length_no_name(self):
		self.assertEqual(
			pt.order_line_label(self.line(item_name="", length_size=0)),
			"#1 FG001118 | pending 2.912 | reserved 0",
		)
		# a name equal to the code is not repeated
		self.assertEqual(
			pt.order_line_label(self.line(item_name="FG001118", length_size=0)),
			"#1 FG001118 | pending 2.912 | reserved 0",
		)

	def test_long_name_is_shortened_and_label_fits_select(self):
		label = pt.order_line_label(self.line(item_name="X" * 200, idx=123))
		self.assertLessEqual(len(label), 140)
		self.assertIn("X" * 39 + "…", label)
		self.assertTrue(label.endswith("| len 8.25"))

	def test_get_order_lines_gives_labels(self):
		so = frappe.db.get_value(
			"Sales Order Item", {"docstatus": 1, "item_name": ["!=", ""], "length_size": [">", 0]}, "parent"
		)
		if not so:
			self.skipTest("no submitted order line with a length")
		res = pt.get_order_lines(so)
		self.assertTrue(res["lines"])
		for l in res["lines"]:
			self.assertEqual(l["label"], pt.order_line_label(l))
			if l.item_name and l.item_name != l.item_code:
				self.assertIn(l.item_name[:20], l["label"])
