# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Sales Order "Reserve Stock" (usage review, 26 Nov 2026; exact length since
team feedback 9, 4 Dec 2026).

_get_batch_constraints returned None for every Sales Order line with a length
since 10 Sep, so the reserve path crashed with "'NoneType' object has no
attribute 'get'" (demo Error Log, 25 Nov).
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.monkey_patch import stock_reservation_entry as sre_patch
import unittest
from madhav.release_holds import HOLD_ASSORTED_RANGE

MOD = "madhav.madhav.monkey_patch.stock_reservation_entry"


class TestBatchConstraints(FrappeTestCase):
	def _constraints(self, length, ranges=None, assorted=None):
		frappe.flags.stock_reservation_item_ranges = ranges or {}
		line = frappe._dict(length_size=length, assorted_length=assorted)
		try:
			with patch.object(sre_patch.frappe.db, "has_column", return_value=True), \
				patch.object(sre_patch.frappe.db, "get_value", return_value=line):
				return sre_patch._get_batch_constraints("Sales Order", "LINE-1", "FG000873", "Sales Order")
		finally:
			frappe.flags.stock_reservation_item_ranges = None

	def test_line_with_a_length_gets_the_exact_length(self):
		# Team feedback 9, point 1: exact length (was ±2 m).
		c = self._constraints(12.0)
		self.assertIsNotNone(c)
		self.assertEqual((round(c.min_length, 3), round(c.max_length, 3)), (11.995, 12.005))

	def test_range_typed_in_the_dialog_is_ignored(self):
		# Other lengths only as ticked batches, never as a wider range.
		c = self._constraints(12.0, {"LINE-1": {"min_length": 10, "max_length": 14}})
		self.assertEqual((round(c.min_length, 3), round(c.max_length, 3)), (11.995, 12.005))

	def test_ticked_batches_are_carried(self):
		c = self._constraints(12.0, {"LINE-1": {"picked_batches": {"B1": 1.5}}})
		self.assertEqual(c.picked_batches, {"B1": 1.5})

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_assorted_line_gets_its_range_and_takes_nothing_by_itself(self):
		# Team feedback 11, 1.3 (was: any length, oldest first).
		for assorted, bounds in (("F/L", (10.0, 12.0)), ("T/L", (5.0, 7.0)), (" f/l ", (10.0, 12.0))):
			c = self._constraints(11.0, assorted=assorted)
			self.assertEqual((c.min_length, c.max_length, c.pick_only), bounds + (1,))

	def test_r_l_line_keeps_its_length(self):
		c = self._constraints(12.0, assorted="R/L")
		self.assertEqual(round(c.min_length, 3), 11.995)

	def test_line_without_length_has_no_window(self):
		c = self._constraints(0)
		self.assertEqual((c.min_length, c.max_length), (None, None))
		self.assertFalse(c.get("pick_only"))

	def test_reservation_tool_is_not_filtered(self):
		c = sre_patch._get_batch_constraints("Sales Order", "LINE-1", "FG000873", "Batch Wise Reservation Tool")
		self.assertEqual((c.min_length, c.max_length), (None, None))
