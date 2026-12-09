# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 9 (4 Dec 2026), point 6 / Q9-4: the 20 % counts deliveries.

QC lines are not reserved at production and ship straight from accepted
stock, so a delivery above the ordered qty never used the order's 20 %
(MU-SO26-00498 line 13: 18.879 delivered against 18.105 ordered, no
reservation). A line's overflow is now the larger of base reserved and
delivered, above its ordered qty. Delivered against a tolerance reservation is
left out (the reservation already counts).
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt


class _FakeSql:
	"""Answers the queries of get_consumed_tolerance_qty from small tables."""

	def __init__(self, lines, base_reserved=None, tolerance_reserved=0, tolerance_delivered=None):
		self.lines = lines  # [(name, ordered, delivered)]
		self.base = base_reserved or {}
		self.tol = tolerance_reserved
		self.tol_delivered = tolerance_delivered or {}

	def __call__(self, query, values=None, as_dict=False, **kw):
		q = " ".join(query.split())
		if "from `tabSales Order Item`" in q:
			has_delivered = "delivered_qty" in q
			rows = [
				frappe._dict(name=n, ordered=o, **({"delivered": d} if has_delivered else {}))
				for n, o, d in self.lines
			]
			return rows if as_dict else [tuple(r.values()) for r in rows]
		if "sum(delivered_qty)" in q:
			return list(self.tol_delivered.items())
		if "custom_is_tolerance,0)=1" in q:
			return [(self.tol,)]
		if "group by voucher_detail_no" in q:
			return list(self.base.items())
		raise AssertionError(q)


class TestToleranceCountsDeliveries(FrappeTestCase):
	def _used(self, **kw):
		with patch.object(bwrt.frappe.db, "sql", side_effect=_FakeSql(**kw)), \
			patch.object(bwrt.frappe.db, "has_column", return_value=True), \
			patch.object(bwrt, "_held", return_value=0), patch.object(bwrt, "held_by_line", return_value={}):
			return round(bwrt.get_consumed_tolerance_qty("SO-1"), 3)

	def test_unreserved_over_delivery_counts(self):
		# MU-SO26-00498 line 13: no reservation, 18.879 delivered, 18.105 ordered.
		self.assertEqual(self._used(lines=[("L13", 18.105, 18.879)]), 0.774)

	def test_reserved_and_delivered_counts_once(self):
		# 10.5 reserved, the same 10.5 delivered: 0.5 over, not 1.0.
		self.assertEqual(self._used(lines=[("L1", 10.0, 10.5)], base_reserved={"L1": 10.5}), 0.5)

	def test_reserved_above_delivered_still_counts(self):
		self.assertEqual(self._used(lines=[("L1", 10.0, 4.0)], base_reserved={"L1": 11.0}), 1.0)

	def test_delivery_on_a_tolerance_reservation_not_counted_twice(self):
		# 10 base + 2 tolerance reserved, all 12 delivered: 2 used, not 4.
		used = self._used(
			lines=[("L1", 10.0, 12.0)], base_reserved={"L1": 10.0},
			tolerance_reserved=2.0, tolerance_delivered={"L1": 2.0},
		)
		self.assertEqual(used, 2.0)

	def test_under_delivered_line_uses_nothing(self):
		self.assertEqual(self._used(lines=[("L1", 10.0, 9.0)]), 0)

	def test_return_after_over_delivery(self):
		# ERPNext's delivered qty is net of returns: 10.6 delivered, 0.6 back.
		self.assertEqual(self._used(lines=[("L1", 10.0, 10.0)]), 0)

	def test_lines_add_up(self):
		used = self._used(
			lines=[("L1", 10.0, 10.3), ("L2", 5.0, 0), ("L3", 8.0, 8.0)],
			base_reserved={"L2": 5.4, "L3": 8.0}, tolerance_reserved=1.0,
		)
		self.assertEqual(used, 1.7)
