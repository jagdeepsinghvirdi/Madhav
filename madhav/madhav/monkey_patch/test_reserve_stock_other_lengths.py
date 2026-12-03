# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Sales Order "Reserve Stock", team feedback 7 Q2 (3 Dec 2026).

Team: "The system should first show a message that the length is outside
±2 m, and allow the reservation after the user accepts it. Further it should
reserve on FIFO basis."

- Batches inside the line's length window are taken oldest first (production
  date, then creation), as the Delivery Note's reserved pool does. Before:
  shortest first.
- When they don't cover the line, the preview lists the other lengths that
  would cover the rest, oldest first, and nothing is written.
- Stock at other lengths is reserved only with ``allow_outside_window`` on the
  row (the user accepted). Before: a default window that missed every batch
  was silently widened to all lengths.

Fake batches are inserted straight into tabBatch (rolled back); ERPNext's
free-stock lookup is mocked to return only them.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as sabb
from madhav.madhav.monkey_patch import stock_reservation_entry as sre_patch

PFX = "TQ2-"


class TestReserveStockOtherLengths(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		line = frappe.db.sql(
			"""select soi.name, soi.parent, soi.item_code, soi.warehouse, soi.idx
			from `tabSales Order Item` soi join tabItem i on i.name = soi.item_code
			where soi.docstatus = 1 and soi.length_size = 12 and i.has_batch_no = 1
			order by soi.creation desc limit 1""",
			as_dict=True,
		)
		if not line:
			raise cls.skipTest(cls, "no submitted 12 m batch line on this site")
		cls.line = line[0]

	def setUp(self):
		self.free = {}  # batch_no -> free qty, what the mocked ERPNext lookup returns
		frappe.flags.stock_reservation_item_ranges = {}

	def tearDown(self):
		frappe.flags.stock_reservation_item_ranges = {}
		frappe.db.rollback()

	# -- helpers ---------------------------------------------------------------

	def batch(self, suffix, length, made, qty, assorted=None):
		name = PFX + suffix
		frappe.db.sql(
			"""insert into tabBatch (name, batch_id, item, average_length, assorted_length,
				manufacturing_date, creation, modified, section_weight, pieces)
			values (%s, %s, %s, %s, %s, %s, %s, %s, 20, 1000)""",
			(name, name, self.line.item_code, length, assorted, made, made + " 10:00:00", made + " 10:00:00"),
		)
		self.free[name] = qty
		return name

	def auto_batch_nos(self, kwargs):
		return [
			frappe._dict(batch_no=b, qty=q, warehouse=kwargs.get("warehouse"))
			for b, q in self.free.items()
			if q > 0
		]

	def mocked(self):
		return patch.object(sabb, "get_auto_batch_nos", side_effect=self.auto_batch_nos)

	def row(self, qty, **extra):
		row = dict(
			sales_order_item=self.line.name,
			item_code=self.line.item_code,
			warehouse=self.line.warehouse,
			min_length=10,
			max_length=14,
			qty_to_reserve=qty,
		)
		row.update(extra)
		return row

	def picked_order(self, qty, allow=0):
		"""Batches auto_reserve_serial_and_batch hands ERPNext, in order."""
		frappe.flags.stock_reservation_item_ranges = {
			self.line.name: {"min_length": 10, "max_length": 14, "allow_outside_window": allow}
		}
		seen = []

		def fake_original(doc, based_on=None):
			seen.extend(
				(b.batch_no, flt(b.qty, 3))
				for b in sabb.get_auto_batch_nos(
					frappe._dict(item_code=doc.item_code, warehouse=doc.warehouse, qty=qty)
				)
			)

		doc = frappe._dict(
			voucher_type="Sales Order",
			voucher_detail_no=self.line.name,
			item_code=self.line.item_code,
			warehouse=self.line.warehouse,
			from_voucher_type=None,
			sb_entries=[],
		)
		with self.mocked(), patch.object(sre_patch, "_ORIGINAL_AUTO_RESERVE_SERIAL_AND_BATCH", fake_original), \
			patch.object(sre_patch, "_update_sb_entries_custom_fields"):
			sre_patch.auto_reserve_serial_and_batch(doc)
		return seen

	def create(self, rows):
		"""Run the Madhav create wrapper; return what reached ERPNext's create."""
		calls = []

		def fake_create(sales_order, items_details=None, from_voucher_type=None, notify=True):
			calls.append(
				(
					[dict(r) for r in items_details or []],
					{k: dict(v) for k, v in (frappe.flags.stock_reservation_item_ranges or {}).items()},
				)
			)

		so = frappe._dict(name=self.line.parent, items=[])
		# The old code widened a missed default window to this range (all stock).
		with self.mocked(), patch.object(sre_patch, "_ORIGINAL_CREATE_STOCK_RESERVATION_ENTRIES_FOR_SO_ITEMS", fake_create), \
			patch.object(sre_patch, "_get_actual_batch_length_range", return_value=(0.5, 30.0), create=True):
			result = sre_patch.create_stock_reservation_entries_for_so_items(so, items_details=rows, notify=False)
		return result, calls

	# -- FIFO ------------------------------------------------------------------

	def test_inside_window_oldest_first_not_shortest_first(self):
		new_short = self.batch("A", 11.0, "2026-11-20", 2.0)
		old_long = self.batch("B", 13.5, "2026-10-01", 2.0)
		self.assertEqual(sre_patch._get_eligible_batches_ordered([new_short, old_long], 10, 14), [old_long, new_short])
		self.assertEqual(self.picked_order(3.0), [(old_long, 2.0), (new_short, 1.0)])

	def test_same_production_date_goes_by_creation(self):
		a = self.batch("A", 11.0, "2026-11-01", 1.0)
		b = self.batch("B", 13.0, "2026-11-01", 1.0)
		frappe.db.set_value("Batch", b, "creation", "2026-11-01 08:00:00", update_modified=False)
		self.assertEqual(sre_patch._get_eligible_batches_ordered([a, b], 10, 14), [b, a])

	# -- no outside stock without the user's accept -------------------------------

	def test_auto_pick_never_takes_other_lengths_without_the_flag(self):
		inside = self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		self.assertEqual(self.picked_order(3.0), [(inside, 1.0)])

	def test_auto_pick_takes_window_first_then_other_lengths_oldest_first(self):
		inside = self.batch("A", 12.0, "2026-11-20", 1.0)
		out_new = self.batch("B", 7.0, "2026-11-01", 5.0)
		out_old = self.batch("C", 16.0, "2026-09-01", 1.5)
		no_len = self.batch("D", 0, "2026-08-01", 1.0)
		self.assertEqual(
			self.picked_order(3.0, allow=1), [(inside, 1.0), (no_len, 1.0), (out_old, 1.0)]
		)
		self.assertNotIn(out_new, [b for b, _q in self.picked_order(3.0, allow=1)])

	def test_only_other_lengths_and_no_accept_reserves_nothing(self):
		self.batch("A", 7.0, "2026-09-01", 5.0)
		for row in (self.row(3.0), self.row(3.0, min_length=None, max_length=None)):
			result, calls = self.create([row])
			self.assertEqual(calls, [], "nothing may reach ERPNext's create")
			self.assertEqual(result.get("status"), "no_eligible_items")

	def test_decline_caps_the_row_to_the_window(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		_result, calls = self.create([self.row(3.0)])
		self.assertEqual(len(calls), 1)
		rows, ranges = calls[0]
		self.assertAlmostEqual(flt(rows[0]["qty_to_reserve"]), 1.0, places=3)
		self.assertFalse(ranges[self.line.name].get("allow_outside_window"))

	def test_accept_reserves_the_rest_from_other_lengths(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		_result, calls = self.create([self.row(3.0, allow_outside_window=1)])
		rows, ranges = calls[0]
		self.assertAlmostEqual(flt(rows[0]["qty_to_reserve"]), 3.0, places=3)
		self.assertEqual(ranges[self.line.name]["allow_outside_window"], 1)
		c = sre_patch._get_batch_constraints("Sales Order", self.line.name)
		self.assertEqual((c.min_length, c.max_length), (10.0, 14.0))

	def test_constraints_carry_the_flag_only_when_set(self):
		frappe.flags.stock_reservation_item_ranges = {self.line.name: {"min_length": 10, "max_length": 14}}
		self.assertNotIn("allow_outside_window", sre_patch._get_batch_constraints("Sales Order", self.line.name))
		frappe.flags.stock_reservation_item_ranges[self.line.name]["allow_outside_window"] = 1
		self.assertEqual(sre_patch._get_batch_constraints("Sales Order", self.line.name).allow_outside_window, 1)

	# -- the preview the pop-up shows -------------------------------------------

	def preview(self, *rows):
		with self.mocked():
			return sre_patch.preview_reservation_rows(frappe._dict(name=self.line.parent), list(rows))

	def test_preview_lists_other_lengths_that_cover_the_rest_oldest_first(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 7.0, "2026-11-01", 5.0)
		self.batch("C", 16.0, "2026-09-01", 1.5)
		self.batch("D", 16.0, "2026-09-02", 4.0)
		(p,) = self.preview(self.row(4.0))
		self.assertEqual(p.needs_confirm, 1)
		self.assertEqual((p.requested_qty, p.inside_qty, p.shortfall, p.outside_qty), (4.0, 1.0, 3.0, 3.0))
		self.assertEqual([(g.length, g.qty) for g in p.outside_lengths], [(16.0, 3.0)])
		self.assertEqual(p.outside_lengths[0].batches, [PFX + "C", PFX + "D"])
		# 3 t of 16 m bars at 20 kg/m: 1.5 t → 5 bars (4.69 ceil) + 1.5 t → 5 bars
		self.assertEqual(p.outside_lengths[0].pieces, 10)

	def test_preview_writes_nothing(self):
		self.batch("A", 7.0, "2026-09-01", 5.0)
		before = frappe.db.count("Stock Reservation Entry")
		self.preview(self.row(3.0))
		self.assertEqual(frappe.db.count("Stock Reservation Entry"), before)

	def test_preview_no_question_when_window_covers_the_line(self):
		self.batch("A", 12.0, "2026-11-20", 5.0)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_confirm, p.inside_qty, p.outside_qty), (0, 3.0, 0.0))

	def test_preview_no_stock_at_all(self):
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_confirm, p.inside_qty, p.shortfall, p.outside_lengths), (0, 0.0, 3.0, []))

	def test_preview_only_other_lengths(self):
		self.batch("A", 7.0, "2026-09-01", 1.0, assorted="R/L")
		self.batch("B", 0, "2026-09-02", 1.0)
		(p,) = self.preview(self.row(3.0))
		self.assertEqual(p.needs_confirm, 1)
		self.assertEqual((p.inside_qty, p.outside_qty), (0.0, 2.0))
		self.assertEqual(
			[(g.length, g.assorted_length) for g in p.outside_lengths], [(7.0, "R/L"), (0.0, None)]
		)

	def test_preview_leaves_out_stock_held_by_other_orders(self):
		# ERPNext's lookup already takes other reservations off (free qty 0 here).
		self.batch("A", 7.0, "2026-09-01", 0)
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_confirm, p.outside_available_qty), (0, 0.0))

	def test_preview_default_window_is_two_metres(self):
		self.batch("A", 14.0, "2026-09-01", 1.0)
		self.batch("B", 14.01, "2026-09-01", 1.0)
		(p,) = self.preview(self.row(2.0, min_length=None, max_length=None))
		self.assertEqual((p.min_length, p.max_length, p.inside_qty, p.outside_qty), (10.0, 14.0, 1.0, 1.0))

	def test_preview_refuses_a_line_of_another_order(self):
		with self.assertRaises(frappe.ValidationError):
			with self.mocked():
				sre_patch.preview_reservation_rows(frappe._dict(name="NOT-THIS-SO"), [self.row(1.0)])
