# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Unit tests: Work Order progress restored when a Finish Work Order is cancelled."""

from types import SimpleNamespace
from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder


class FakeWorkOrder(SimpleNamespace):
	def db_set(self, field, value):
		setattr(self, field, value)


def _row(**kwargs):
	defaults = {
		"work_order": "MFG-WO-2026-03609",
		"ready_qty": 1.05,
		"calculated_qty": 0.0,
		"ready_pieces": 61,
		"deliver_as_qty": 1,
	}
	defaults.update(kwargs)
	return SimpleNamespace(**defaults)


def _wo(**kwargs):
	defaults = {
		"docstatus": 1,
		"qty": 32.009,
		"pieces": 61,
		"completed_pcs": 61,
		"pending_pcs": 0,
		"pending_qty": 30.959,
	}
	defaults.update(kwargs)
	return FakeWorkOrder(**defaults)


def _restore(row, wo, exists=True):
	# The order-line recount reads the database; with frappe mocked it got
	# mock values in its SQL, so it is mocked here too and checked by the test
	# that shrinks the Work Order.
	with patch(
		"madhav.madhav.doctype.finish_work_order.finish_work_order.frappe"
	) as mock_frappe, patch(
		"madhav.madhav.doctype.finish_work_order.finish_work_order._recount_sales_order_line"
	) as recount:
		mock_frappe.db.exists.return_value = exists
		mock_frappe.get_doc.return_value = wo
		FinishWorkOrder._restore_work_order_progress(SimpleNamespace(), row)
	wo.recounted = [c.args for c in recount.call_args_list]
	return wo


class TestFwoCancelRestore(FrappeTestCase):
	def test_restores_pending_qty_and_pieces(self):
		# The Manufacture Stock Entry's cancel hook has already taken the 61
		# bars off completed_pcs (doc_events/stock_entry.on_cancel).
		wo = _restore(_row(), _wo(completed_pcs=0))
		self.assertEqual(wo.pending_qty, 32.009)
		self.assertEqual(wo.completed_pcs, 0)
		self.assertEqual(wo.pending_pcs, 61)

	def test_never_exceeds_work_order_qty(self):
		wo = _restore(_row(), _wo(pending_qty=32.009, completed_pcs=0, pending_pcs=61))
		self.assertEqual(wo.pending_qty, 32.009)

	def test_uses_calculated_qty_when_not_deliver_as_qty(self):
		row = _row(deliver_as_qty=0, ready_qty=1.05, calculated_qty=2.5)
		wo = _restore(row, _wo(pending_qty=29.509))
		self.assertEqual(wo.pending_qty, 32.009)

	def test_shrinks_mill_expanded_wo_qty_on_cancel(self):
		row = _row(
			deliver_as_qty=0,
			qty=0.2,
			ready_qty=0.2,
			calculated_qty=0.218,
			ready_pieces=1,
		)
		wo = _restore(
			row,
			_wo(qty=0.218, pending_qty=0, produced_qty=0, pieces=1, completed_pcs=1, pending_pcs=0),
		)
		self.assertEqual(wo.qty, 0.2)
		self.assertEqual(wo.pending_qty, 0.2)
		self.assertEqual(wo.recounted, [("MFG-WO-2026-03609",)])

	def test_bars_are_not_taken_off_twice(self):
		# MAD-208: the Stock Entry's cancel hook took this row's 10 bars off
		# (61 -> 51); taking them off again left 41.
		wo = _restore(_row(ready_pieces=10), _wo(completed_pcs=51))
		self.assertEqual(wo.completed_pcs, 51)
		self.assertEqual(wo.pending_pcs, 10)

	def test_skips_draft_work_order(self):
		wo = _restore(_row(), _wo(docstatus=0))
		self.assertEqual(wo.pending_qty, 30.959)
		self.assertEqual(wo.completed_pcs, 61)

	def test_skips_missing_work_order(self):
		wo = _restore(_row(), _wo(), exists=False)
		self.assertEqual(wo.pending_qty, 30.959)

	def test_skips_row_without_work_order(self):
		wo = _restore(_row(work_order=None), _wo())
		self.assertEqual(wo.pending_qty, 30.959)
