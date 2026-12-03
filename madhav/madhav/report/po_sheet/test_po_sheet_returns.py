# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet Dispatch after a customer return (team feedback 7, Q6, 3 Dec 2026).

The team: returned (rejected) material is not delivered, on the order or in the
PO Sheet. A return row carries its weight negative but its pieces as a positive
count (copied from the note), so Dispatch PCS went up on a return: 147 pcs
delivered on DCA/26-27/1631, 37 returned, showed 184.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import bulk as po_bulk
from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.test_po_sheet import _fake_get_all

ROWS = [
	# Line A: 40.06 t / 147 pcs delivered, 10 t / 37 pcs returned by a Delivery Note return.
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-A", docstatus=1, qty=40.06, pieces=147, parent="DN-1"),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-A", docstatus=1, qty=-10.0, pieces=37, parent="DN-RET"),
	# The return was cancelled once before being made again: a cancelled return does not count.
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-A", docstatus=2, qty=-10.0, pieces=37, parent="DN-RET-0"),
	# Line B: an Update Stock invoice of 1 t / 8 pcs, then a credit note of 0.5 t / 4 pcs.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-B", docstatus=1, qty=1.0, pieces=8,
		parent="SINV-STOCK", dn_detail=None, delivery_note=None),
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-B", docstatus=1, qty=-0.5, pieces=4,
		parent="SINV-RET", dn_detail=None, delivery_note=None),
	frappe._dict(doctype="Sales Invoice", name="SINV-STOCK", update_stock=1),
	frappe._dict(doctype="Sales Invoice", name="SINV-RET", update_stock=1),
	# Line C: an extra bar delivered over the order (68 + 2 pcs), the extra bar returned.
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-C", docstatus=1, qty=11.663, pieces=68, parent="DN-2"),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-C", docstatus=1, qty=0.343, pieces=2, parent="DN-2"),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-C", docstatus=1, qty=-0.343, pieces=2, parent="DN-RET-2"),
]


class TestDispatchNetsReturnedPieces(FrappeTestCase):
	def _single(self, line):
		with patch.object(po_sheet.frappe, "get_all", side_effect=_fake_get_all(ROWS)):
			return po_sheet.get_line_dispatch(line)

	def _bulk(self, line):
		with patch.object(po_bulk.frappe, "get_all", side_effect=_fake_get_all(ROWS)):
			return po_bulk.LineDispatch([line]).dispatch(line)

	def test_delivery_note_return_takes_its_pieces_off(self):
		pcs, qty = self._single("LINE-A")
		self.assertEqual(pcs, 110)  # was 184
		self.assertAlmostEqual(qty, 30.06)

	def test_update_stock_credit_note_takes_its_pieces_off(self):
		pcs, qty = self._single("LINE-B")
		self.assertEqual(pcs, 4)  # was 12
		self.assertAlmostEqual(qty, 0.5)

	def test_returned_extra_bar_leaves_the_ordered_pieces(self):
		pcs, qty = self._single("LINE-C")
		self.assertEqual(pcs, 68)  # was 72
		self.assertAlmostEqual(qty, 11.663)

	def test_bulk_loader_gives_the_same_figures(self):
		for line in ("LINE-A", "LINE-B", "LINE-C"):
			pcs, qty = self._bulk(line)
			s_pcs, s_qty = self._single(line)
			self.assertEqual(pcs, s_pcs, line)
			self.assertAlmostEqual(qty, s_qty, msg=line)

	def test_dispatched_pieces_sign(self):
		f = po_bulk.dispatched_pieces
		self.assertEqual(f(frappe._dict(qty=2.0, pieces=8)), 8)
		self.assertEqual(f(frappe._dict(qty=-0.5, pieces=2)), -2)
		# A return row that already carries negative pieces is taken off once, not added back.
		self.assertEqual(f(frappe._dict(qty=-0.5, pieces=-2)), -2)
		self.assertEqual(f(frappe._dict(qty=0, pieces=None)), 0)
