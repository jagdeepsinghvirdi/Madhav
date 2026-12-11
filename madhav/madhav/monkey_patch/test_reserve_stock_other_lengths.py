# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Sales Order "Reserve Stock": team feedback 7 Q2 (3 Dec 2026) and team
feedback 9, point 1 (4 Dec 2026).

Team, feedback 9: "Selection of length to be done manually by the user while
reserving the stock. No auto-selection of ±2 m." On demo, MU-SO26-00668 (5.62 m)
got 5.15 m and 10.5 m bars.

- Reserve takes only batches of the exact ordered length, oldest first
  (production date, then creation).
- Team feedback 11, 1.3 (8 Dec 2026): F/L (10-12 m) and T/L (5-7 m) lines
  take nothing by themselves; the list opens with the batches inside the
  range only, and a batch outside it is refused (was: any length, oldest
  first; MU-SO26-00671 got a 3.555 m batch on an F/L line).
- When that doesn't cover the line, the preview lists every free batch of the
  item at other lengths; the user ticks some and can change the pieces
  (``picked_batches`` on the row). Nothing else is taken.
- Batches with no whole bar free ("crumbs") are never offered or taken.

Fake batches are inserted straight into tabBatch (rolled back); ERPNext's
free-stock lookup is mocked to return only them.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as sabb
from madhav.madhav.monkey_patch import stock_reservation_entry as sre_patch
import unittest
from madhav.release_holds import HOLD_ASSORTED_RANGE

PFX = "TQ2-"


class TestReserveStockOtherLengths(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Reserve refuses a line with Quality Required (MAD-147): these tests
		# are about the length rule on the lines it still reserves.
		no_qc = "and ifnull(soi.quality_required, 0) = 0" \
			if frappe.db.has_column("Sales Order Item", "quality_required") else ""
		line = frappe.db.sql(
			f"""select soi.name, soi.parent, soi.item_code, soi.warehouse, soi.idx
			from `tabSales Order Item` soi join tabItem i on i.name = soi.item_code
			where soi.docstatus = 1 and soi.length_size = 12 and i.has_batch_no = 1
				and ifnull(soi.assorted_length, '') = '' {no_qc}
			order by soi.creation desc limit 1""",
			as_dict=True,
		)
		if not line:
			raise cls.skipTest(cls, "no submitted 12 m batch line on this site")
		cls.line = line[0]
		fl = frappe.db.sql(
			f"""select soi.name, soi.parent, soi.item_code, soi.warehouse, soi.idx
			from `tabSales Order Item` soi join tabItem i on i.name = soi.item_code
			join `tabSales Order` so on so.name = soi.parent
			where soi.docstatus = 1 and soi.assorted_length = 'F/L' and i.has_batch_no = 1 {no_qc}
				and so.status not in ('Closed', 'Completed', 'On Hold')
			order by soi.creation desc limit 1""",
			as_dict=True,
		)
		cls.fl_line = fl[0] if fl else None

	def setUp(self):
		self.free = {}  # batch_no -> free qty, what the mocked ERPNext lookup returns
		frappe.flags.stock_reservation_item_ranges = {}

	def tearDown(self):
		frappe.flags.stock_reservation_item_ranges = {}
		frappe.db.rollback()

	# -- helpers ---------------------------------------------------------------

	def batch(self, suffix, length, made, qty, assorted=None, pieces=1000, batch_qty=0, item=None):
		name = PFX + suffix
		frappe.db.sql(
			"""insert into tabBatch (name, batch_id, item, average_length, assorted_length,
				manufacturing_date, creation, modified, section_weight, pieces, batch_qty)
			values (%s, %s, %s, %s, %s, %s, %s, %s, 20, %s, %s)""",
			(name, name, item or self.line.item_code, length, assorted, made, made + " 10:00:00",
				made + " 10:00:00", pieces, batch_qty),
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

	def row(self, qty, line=None, **extra):
		line = line or self.line
		row = dict(
			sales_order_item=line.name,
			item_code=line.item_code,
			warehouse=line.warehouse,
			qty_to_reserve=qty,
		)
		row.update(extra)
		return row

	def picked_order(self, qty, picked=None, line=None):
		"""Batches auto_reserve_serial_and_batch hands ERPNext, in order."""
		line = line or self.line
		frappe.flags.stock_reservation_item_ranges = {line.name: {"picked_batches": picked or {}}}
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
			voucher_detail_no=line.name,
			item_code=line.item_code,
			warehouse=line.warehouse,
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

	# -- exact length, oldest first ---------------------------------------------

	def test_exact_length_oldest_first(self):
		new = self.batch("A", 12.0, "2026-11-20", 2.0)
		old = self.batch("B", 12.0, "2026-10-01", 2.0)
		self.batch("C", 11.0, "2026-09-01", 5.0)  # inside the old ±2 m
		self.assertEqual(self.picked_order(3.0), [(old, 2.0), (new, 1.0)])

	def test_same_production_date_goes_by_creation(self):
		a = self.batch("A", 11.0, "2026-11-01", 1.0)
		b = self.batch("B", 13.0, "2026-11-01", 1.0)
		frappe.db.set_value("Batch", b, "creation", "2026-11-01 08:00:00", update_modified=False)
		self.assertEqual(sre_patch._get_eligible_batches_ordered([a, b], 10, 14), [b, a])

	def test_never_other_lengths_without_a_tick(self):
		# MU-SO26-00668: a 5.62 m line got 5.15 m (inside ±2 m) and 10.5 m bars.
		exact = self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 11.5, "2026-09-01", 5.0)
		self.batch("C", 7.0, "2026-09-01", 5.0)
		self.assertEqual(self.picked_order(3.0), [(exact, 1.0)])

	def test_ticked_batches_come_after_the_exact_length(self):
		exact = self.batch("A", 12.0, "2026-11-20", 1.0)
		ticked = self.batch("B", 7.0, "2026-11-01", 5.0)
		self.batch("C", 16.0, "2026-09-01", 1.5)  # older, not ticked
		self.assertEqual(self.picked_order(3.0, picked={ticked: 1.5}), [(exact, 1.0), (ticked, 1.5)])

	def test_crumbs_are_never_taken(self):
		# 0.002 t left on a 10-bar, 10 t batch: no whole bar.
		self.batch("A", 12.0, "2026-09-01", 0.002, pieces=10, batch_qty=10)
		real = self.batch("B", 12.0, "2026-11-20", 2.0)
		self.assertEqual(self.picked_order(3.0), [(real, 2.0)])

	# -- F/L and T/L lines (team feedback 11, 1.3) -------------------------------

	def fl(self):
		if not self.fl_line:
			self.skipTest("no open F/L batch line on this site")
		return self.fl_line

	def test_assorted_line_takes_nothing_by_itself(self):
		line = self.fl()
		self.batch("A", 7.0, "2026-09-01", 1.0, item=line.item_code)
		self.batch("B", 11.0, "2026-10-01", 1.0, item=line.item_code)
		self.batch("C", 12.0, "2026-11-01", 1.0, item=line.item_code)
		self.assertEqual(self.picked_order(1.5, line=line), [])

	def test_assorted_line_takes_the_ticked_batch_inside_the_range(self):
		line = self.fl()
		self.batch("A", 11.0, "2026-09-01", 1.0, item=line.item_code)
		ticked = self.batch("B", 10.27, "2026-11-01", 2.0, item=line.item_code)
		self.assertEqual(self.picked_order(1.5, picked={ticked: 1.5}, line=line), [(ticked, 1.5)])

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_assorted_line_refuses_a_batch_outside_the_range(self):
		# MU-SO26-00671 (F/L) got MUBT batches of 10.27, 10.27, 11.75 and 3.555 m.
		line = self.fl()
		short = self.batch("A", 3.555, "2026-09-01", 2.0, item=line.item_code)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.create([self.row(1.0, line=line, picked_batches=[{"batch_no": short, "qty": 1.0}])])
		message = str(caught.exception)
		for part in (short, "3.555 m", "F/L", "10 to 12 m"):
			self.assertIn(part, message)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_assorted_line_refuses_just_past_the_range(self):
		line = self.fl()
		past = self.batch("A", 12.001, "2026-09-01", 2.0, item=line.item_code)
		with self.assertRaises(frappe.ValidationError):
			self.picked_order(1.0, picked={past: 1.0}, line=line)

	def test_assorted_line_ticked_pieces_reserve_whole_bars(self):
		line = self.fl()
		b = self.batch("A", 10.0, "2026-09-01", 5.0, pieces=10, batch_qty=5.0, item=line.item_code)
		_result, calls = self.create([self.row(3.0, line=line, picked_batches=[{"batch_no": b, "pieces": 4}])])
		rows, ranges = calls[0]
		self.assertAlmostEqual(flt(rows[0]["qty_to_reserve"]), 2.0, places=3)
		self.assertEqual(ranges[line.name]["picked_batches"], {b: 2.0})

	def test_assorted_line_more_ticked_than_needed_is_refused(self):
		line = self.fl()
		b = self.batch("A", 12.0, "2026-09-01", 5.0, pieces=10, batch_qty=5.0, item=line.item_code)
		with self.assertRaises(frappe.ValidationError):
			self.create([self.row(3.0, line=line, picked_batches=[{"batch_no": b, "pieces": 10}])])

	def test_assorted_line_no_tick_reserves_nothing(self):
		line = self.fl()
		self.batch("A", 11.0, "2026-09-01", 5.0, item=line.item_code)
		result, calls = self.create([self.row(3.0, line=line)])
		self.assertEqual((calls, result.get("status")), ([], "no_eligible_items"))
		self.assertIn("Tick the batches", result["filtered_out"][0]["message"])

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_assorted_line_without_stock_in_range_says_so(self):
		line = self.fl()
		self.batch("A", 3.555, "2026-09-01", 5.0, item=line.item_code)
		result, calls = self.create([self.row(3.0, line=line)])
		self.assertEqual(calls, [])
		self.assertIn("inside F/L (10 to 12 m)", result["filtered_out"][0]["message"])

	# -- the Reserve button --------------------------------------------------------

	def test_only_other_lengths_and_no_tick_reserves_nothing(self):
		self.batch("A", 7.0, "2026-09-01", 5.0)
		result, calls = self.create([self.row(3.0)])
		self.assertEqual(calls, [], "nothing may reach ERPNext's create")
		self.assertEqual(result.get("status"), "no_eligible_items")

	def test_no_tick_caps_the_row_to_the_exact_length(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		_result, calls = self.create([self.row(3.0)])
		rows, ranges = calls[0]
		self.assertAlmostEqual(flt(rows[0]["qty_to_reserve"]), 1.0, places=3)
		self.assertEqual(ranges[self.line.name]["picked_batches"], {})

	def test_range_typed_in_the_dialog_takes_nothing_more(self):
		# The old dialog sent min/max (±2 m); they are ignored now.
		self.batch("A", 11.0, "2026-09-01", 5.0)
		result, calls = self.create([self.row(3.0, min_length=10, max_length=14)])
		self.assertEqual((calls, result.get("status")), ([], "no_eligible_items"))

	def test_ticked_pieces_reserve_whole_bars(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		b = self.batch("B", 7.0, "2026-09-01", 5.0, pieces=10, batch_qty=5.0)
		_result, calls = self.create([self.row(3.0, picked_batches=[{"batch_no": b, "pieces": 4}])])
		rows, ranges = calls[0]
		self.assertAlmostEqual(flt(rows[0]["qty_to_reserve"]), 3.0, places=3)
		self.assertEqual(ranges[self.line.name]["picked_batches"], {b: 2.0})

	def test_more_ticked_than_needed_is_refused(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		b = self.batch("B", 7.0, "2026-09-01", 5.0, pieces=10, batch_qty=5.0)
		with self.assertRaises(frappe.ValidationError):
			self.create([self.row(3.0, picked_batches=[{"batch_no": b, "pieces": 10}])])

	def test_a_batch_not_offered_cannot_be_ticked(self):
		exact = self.batch("A", 12.0, "2026-11-20", 1.0)
		crumb = self.batch("B", 7.0, "2026-09-01", 0.002, pieces=10, batch_qty=10)
		for b in (exact, crumb, "NOT-A-BATCH"):
			with self.assertRaises(frappe.ValidationError):
				self.create([self.row(3.0, picked_batches=[{"batch_no": b, "qty": 0.5}])])

	# -- the preview the tick list shows ------------------------------------------

	def preview(self, *rows):
		with self.mocked():
			return sre_patch.preview_reservation_rows(frappe._dict(name=self.line.parent), list(rows))

	def test_preview_lists_every_other_length_oldest_first(self):
		self.batch("A", 12.0, "2026-11-20", 1.0)
		self.batch("B", 7.0, "2026-11-01", 5.0)
		self.batch("C", 16.0, "2026-09-01", 1.5)
		self.batch("D", 16.0, "2026-09-02", 4.0)
		(p,) = self.preview(self.row(4.0))
		self.assertEqual(p.needs_pick, 1)
		self.assertEqual((p.requested_qty, p.inside_qty, p.shortfall), (4.0, 1.0, 3.0))
		self.assertEqual(
			[(b.batch_no, b.length, b.qty) for b in p.other_batches],
			[(PFX + "C", 16.0, 1.5), (PFX + "D", 16.0, 4.0), (PFX + "B", 7.0, 5.0)],
		)
		self.assertTrue(all(b.pieces and b.warehouse and b.batch_date for b in p.other_batches))

	def test_preview_writes_nothing(self):
		self.batch("A", 7.0, "2026-09-01", 5.0)
		before = frappe.db.count("Stock Reservation Entry")
		self.preview(self.row(3.0))
		self.assertEqual(frappe.db.count("Stock Reservation Entry"), before)

	def test_preview_no_list_when_exact_covers_the_line(self):
		self.batch("A", 12.0, "2026-11-20", 5.0)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_pick, p.inside_qty, p.other_batches), (0, 3.0, []))

	def test_preview_no_stock_at_all(self):
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_pick, p.inside_qty, p.shortfall, p.other_batches), (0, 0.0, 3.0, []))

	def test_preview_no_list_for_weighing_dust(self):
		# Less than half a bar short (MU-SO26-00509 row 45: 0.002 t on 8 m bars).
		self.batch("A", 12.0, "2026-11-20", 2.998)
		self.batch("B", 7.0, "2026-09-01", 5.0)
		with patch.object(sre_patch.frappe, "get_cached_value", side_effect=lambda dt, n, f: 1 if f == "has_batch_no" else 20):
			(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_pick, p.other_batches), (0, []))

	def test_preview_leaves_out_crumbs(self):
		self.batch("A", 7.0, "2026-09-01", 0.002, pieces=10, batch_qty=10)
		self.batch("B", 12.0, "2026-09-01", 0.001, pieces=10, batch_qty=10)
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_pick, p.inside_qty, p.other_batches), (0, 0.0, []))

	def test_preview_leaves_out_stock_held_by_other_orders(self):
		# ERPNext's lookup already takes other reservations off (free qty 0 here).
		self.batch("A", 7.0, "2026-09-01", 0)
		(p,) = self.preview(self.row(3.0))
		self.assertEqual((p.needs_pick, p.other_batches), (0, []))

	def preview_fl(self, qty, assorted="F/L"):
		line = self.fl()
		if assorted != "F/L":
			frappe.db.set_value("Sales Order Item", line.name, "assorted_length", assorted, update_modified=False)
		with self.mocked():
			(p,) = sre_patch.preview_reservation_rows(frappe._dict(name=line.parent), [self.row(qty, line=line)])
		return p

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_preview_assorted_line_opens_the_list_with_the_range_only(self):
		# Boundaries included: 10 and 12 listed; 9.999, 12.001 and 3.555 not.
		item = self.fl().item_code
		self.batch("A", 12.0, "2026-11-01", 1.0, item=item)
		self.batch("B", 10.0, "2026-09-01", 1.0, item=item)
		self.batch("C", 12.001, "2026-08-01", 1.0, item=item)
		self.batch("D", 9.999, "2026-08-01", 1.0, item=item)
		self.batch("E", 3.555, "2026-08-01", 1.0, item=item)
		p = self.preview_fl(1.5)
		self.assertEqual((p.pick_only, p.needs_pick, p.inside_qty, p.shortfall), (1, 1, 0.0, 1.5))
		self.assertEqual([b.batch_no for b in p.other_batches], [PFX + "B", PFX + "A"])
		self.assertEqual(p.range_text, "10 to 12 m")

	def test_preview_assorted_line_lists_even_when_stock_covers_it(self):
		# Nothing is taken by itself, however much stock there is.
		self.batch("A", 11.0, "2026-09-01", 50.0, item=self.fl().item_code)
		p = self.preview_fl(1.0)
		self.assertEqual((p.needs_pick, p.inside_qty, len(p.other_batches)), (1, 0.0, 1))

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_preview_t_l_line_lists_5_to_7_m(self):
		item = self.fl().item_code
		self.batch("A", 5.0, "2026-09-01", 1.0, item=item)
		self.batch("B", 7.0, "2026-10-01", 1.0, item=item)
		self.batch("C", 7.001, "2026-08-01", 1.0, item=item)
		self.batch("D", 4.999, "2026-08-01", 1.0, item=item)
		self.batch("E", 11.0, "2026-08-01", 1.0, item=item)
		p = self.preview_fl(1.5, assorted="T/L")
		self.assertEqual([b.batch_no for b in p.other_batches], [PFX + "A", PFX + "B"])
		self.assertEqual(p.range_text, "5 to 7 m")

	def test_preview_assorted_line_leaves_out_crumbs(self):
		item = self.fl().item_code
		self.batch("A", 11.0, "2026-09-01", 0.002, pieces=10, batch_qty=10, item=item)
		p = self.preview_fl(1.0)
		self.assertEqual((p.needs_pick, p.other_batches), (0, []))

	def test_preview_refuses_a_line_of_another_order(self):
		with self.assertRaises(frappe.ValidationError):
			with self.mocked():
				sre_patch.preview_reservation_rows(frappe._dict(name="NOT-THIS-SO"), [self.row(1.0)])


class TestSkippedRowsSayWhy(FrappeTestCase):
	"""Browser check 5 Dec: closing the tick list on a line with nothing at the
	exact length showed "Please adjust the length". The summary now shows the
	row's own reason: tick batches of other lengths."""

	def test_summary_shows_each_reason(self):
		html = sre_patch._build_stock_reservation_summary(
			[],
			[
				{"item_code": "FG000531", "message": "Row #3: No free stock of Item FG000531 at 10.0 m. Tick batches of other lengths in the Reserve dialog if the customer accepts them."},
				{"item_code": "FG000531", "message": "Row #3: No free stock of Item FG000531 at 10.0 m. Tick batches of other lengths in the Reserve dialog if the customer accepts them."},
				{"item_code": "FG000999"},
			],
			[],
		)
		self.assertIn("at 10.0 m. Tick batches of other lengths", html)
		self.assertEqual(html.count("Row #3"), 1)
		self.assertIn("FG000999: no free stock.", html)
		self.assertNotIn("adjust the length", html)
