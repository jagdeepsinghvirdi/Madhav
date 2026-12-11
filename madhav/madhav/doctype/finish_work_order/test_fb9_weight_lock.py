# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 9 (4 Dec 2026), point 5 / Q9-3: when Deliver as Qty is off,
the weight can't be changed and the section weight is used.

Actual Ready Qty of a Sales Order row with Deliver as Qty off is set to the
section weight (Ready Pieces × Length × Standard Weight / 1000), the Calculated
Qty that is posted to stock. Before, the scale weight typed there (14.220 on
PEN-WO-00482, FG000521 of MU-SO26-00498) showed in Ready Qty while 14.150 was
posted. Extra pieces stay allowed (Harsh, 5 Dec).
"""

import unittest

import frappe

from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder
import unittest
from madhav.release_holds import HOLD_WEIGHT_LOCK


def _row(**kw):
	# PEN-WO-00482, FG000521: 88 pcs × 12 m × 13.4 kg/m = 14.1504 t; 14.220 on the scale.
	base = {
		"idx": 1, "item": "FG000521", "work_order": "WO-1", "make_it_unplanned": 0,
		"sales_order": "MU-SO26-00498", "deliver_as_qty": 0,
		"qty": 13.507, "pieces": 84, "ready_qty": 14.22, "ready_pieces": 88,
		"length_size": 12.0, "standard_weight": 13.4,
	}
	base.update(kw)
	return frappe._dict(base)


def _doc(rows):
	doc = FinishWorkOrder.__new__(FinishWorkOrder)
	doc.flags = frappe._dict()
	doc.pending_work_orders = rows
	doc.raw_materials = []
	doc.scrap_items = []
	return doc


@unittest.skipIf(HOLD_WEIGHT_LOCK, "MAD-187/188/198 held on live (madhav/release_holds.py)")
class TestReadyQtyIsSectionWeight(unittest.TestCase):
	def _calc(self, **kw):
		row = _row(**kw)
		_doc([row]).set_row_calculations()
		return row

	def test_deliver_as_qty_off_takes_section_weight(self):
		row = self._calc()
		self.assertEqual(row.ready_qty, 14.15)
		self.assertAlmostEqual(row.calculated_qty, 14.1504, places=4)

	def test_typed_weight_is_replaced(self):
		# Whatever is typed (or left from Fetch), the row keeps the section weight.
		self.assertEqual(self._calc(ready_qty=20.0).ready_qty, 14.15)
		self.assertEqual(self._calc(ready_qty=0).ready_qty, 14.15)

	def test_weight_follows_pieces(self):
		self.assertEqual(self._calc(ready_pieces=84).ready_qty, 13.507)

	def test_no_pieces_no_weight(self):
		self.assertEqual(self._calc(ready_pieces=0).ready_qty, 0)

	def test_deliver_as_qty_keeps_typed_weight(self):
		self.assertEqual(self._calc(deliver_as_qty=1).ready_qty, 14.22)

	def test_row_without_order_keeps_typed_weight(self):
		row = self._calc(sales_order="")
		self.assertEqual(row.ready_qty, 14.22)
		self.assertEqual(row.deliver_as_qty, 1)

	def test_unplanned_row_keeps_typed_weight(self):
		self.assertEqual(self._calc(make_it_unplanned=1).ready_qty, 14.22)


class TestExtraPiecesStillAllowed(unittest.TestCase):
	"""88 made where 84 were ordered: allowed within the overproduction allowance."""

	def setUp(self):
		orig_single = frappe.db.get_single_value
		orig_precision = frappe.get_precision
		frappe.db.get_single_value = lambda *a, **k: 10  # overproduction %
		frappe.get_precision = lambda *a, **k: 3
		self.addCleanup(setattr, frappe.db, "get_single_value", orig_single)
		self.addCleanup(setattr, frappe, "get_precision", orig_precision)

	def test_extra_pieces_pass(self):
		row = _row()
		doc = _doc([row])
		doc._action = "save"
		doc.set_row_calculations()
		doc._set_validation_mode(collect=True)
		doc.validate_entry_values()
		self.assertEqual(doc.flags.get("fwo_save_errors") or [], [])
