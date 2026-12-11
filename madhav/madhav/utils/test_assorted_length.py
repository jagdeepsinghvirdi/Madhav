# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""F/L 10-12 m and T/L 5-7 m (team feedback 11, 8 Dec 2026, point 1.3 / MAD-181).

The team: "FL means a length of 10-12 m ... TL means a length of 5-7 m ...
the system is currently allowing Sales Orders and reservations for lengths
that do not fall within the above ranges." Their example: MU-SO26-00671 (F/L)
got MAT-SRE-2026-04583 with batches of 10.27, 10.27, 11.75 and 3.555 m.

Covered here (the Sales Order's Reserve list is in
monkey_patch/test_reserve_stock_other_lengths.py):
- the ranges and their bounds (10, 12, 5, 7 in; 12.001 out);
- Sales Order: a draft, a submit and Update Items refuse a length outside the
  range; a submitted order is not touched; an old order copied or amended gets
  a plain message;
- Batch Wise Reservation Tool, Party Transfer and Stock Upload refuse a batch
  outside the range on an F/L / T/L line;
- the order's own production (Finish Work Order / Stock Transfer, sheet 9 T3)
  reserves bars inside the range and skips the others.

Everything runs on the local production copy and is rolled back.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from madhav.madhav.utils import assorted_length as al
import unittest
from madhav.release_holds import HOLD_ASSORTED_RANGE

PFX = "TFL11-"
BWRT = "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool"


class Reached(Exception):
	"""The reservation went on past the length rule."""


class TestRanges(FrappeTestCase):
	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_ranges_live_in_one_place(self):
		self.assertEqual(al.ASSORTED_LENGTH_RANGES, {"F/L": (10.0, 12.0), "T/L": (5.0, 7.0)})

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_bounds_are_included(self):
		for length, ok in ((10, True), (12, True), (11.75, True), (9.999, False), (12.001, False), (3.555, False), (0, False)):
			self.assertEqual(al.length_in_range(length, "F/L"), ok, length)
		for length, ok in ((5, True), (7, True), (6, True), (4.999, False), (7.001, False), (11, False)):
			self.assertEqual(al.length_in_range(length, "T/L"), ok, length)

	def test_other_lines_have_no_range(self):
		for assorted in ("", None, "R/L"):
			self.assertTrue(al.length_in_range(3.555, assorted))
			self.assertIsNone(al.assorted_range(assorted))

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_order_line_message(self):
		row = frappe._dict(idx=2, assorted_length="F/L", length_size=12.001)
		self.assertEqual(
			al.line_length_error(row),
			"Row #2: F/L means a length of 10 to 12 m, but the length is 12.001 m. "
			"Change the Length or the Assorted Length.",
		)
		for length in (10, 12):
			self.assertIsNone(al.line_length_error(frappe._dict(idx=1, assorted_length="F/L", length_size=length)))
		for length in (5, 7):
			self.assertIsNone(al.line_length_error(frappe._dict(idx=1, assorted_length="T/L", length_size=length)))
		for length in (0, 4.999, 7.001, 11):
			self.assertIn("5 to 7 m", al.line_length_error(frappe._dict(idx=1, assorted_length="T/L", length_size=length)))
		self.assertIsNone(al.line_length_error(frappe._dict(idx=1, assorted_length="", length_size=3.555)))


class FlLineCase(FrappeTestCase):
	"""An open F/L line of a batch item without QC on the local copy."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Hooks from this branch, not the shared Redis cache (FrappeTestCase
		# resets frappe.conf after each class).
		frappe.conf.developer_mode = 1
		frappe.local.doc_events_hooks = None
		no_qc = "and ifnull(soi.quality_required, 0) = 0" \
			if frappe.db.has_column("Sales Order Item", "quality_required") else ""
		rows = frappe.db.sql(
			f"""select soi.name, soi.parent, soi.idx, soi.item_code, soi.warehouse, soi.length_size
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			join tabItem i on i.name = soi.item_code
			where soi.docstatus = 1 and soi.assorted_length = 'F/L' and i.has_batch_no = 1 {no_qc}
				and so.status in ('To Deliver and Bill', 'To Deliver')
				and soi.delivered_qty < soi.qty
				and (select count(*) from `tabSales Order Item` x where x.parent = so.name) > 1
			order by soi.creation desc limit 1""",
			as_dict=True,
		)
		if not rows:
			raise cls.skipTest(cls, "no open F/L batch line on this site")
		cls.line = rows[0]

	def tearDown(self):
		frappe.db.rollback()

	def batch(self, suffix, length, assorted="F/L"):
		name = PFX + suffix
		frappe.db.sql(
			"""insert into tabBatch (name, batch_id, item, average_length, assorted_length,
				manufacturing_date, creation, modified, section_weight, pieces, batch_qty)
			values (%s, %s, %s, %s, %s, '2026-11-01', now(), now(), 20, 10, 5)""",
			(name, name, self.line.item_code, length, assorted),
		)
		return name

	def set_line(self, **values):
		frappe.db.set_value("Sales Order Item", self.line.name, values, update_modified=False)


class TestBatchRefusal(FlLineCase):
	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_names_batch_length_and_range(self):
		b = self.batch("A", 3.555)
		msg = al.batch_refusal(self.line.name, batch_no=b)
		for part in (b, "3.555 m", self.line.parent, "row #{0}".format(self.line.idx), "F/L", "10 to 12 m"):
			self.assertIn(part, msg)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_boundaries(self):
		for suffix, length, refused in (("A", 10, False), ("B", 12, False), ("C", 12.001, True), ("D", 9.999, True)):
			self.assertEqual(bool(al.batch_refusal(self.line.name, batch_no=self.batch(suffix, length))), refused, length)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_t_l_boundaries(self):
		self.set_line(assorted_length="T/L")
		for suffix, length, refused in (("A", 5, False), ("B", 7, False), ("C", 7.001, True), ("D", 4.999, True)):
			self.assertEqual(bool(al.batch_refusal(self.line.name, batch_no=self.batch(suffix, length))), refused, length)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_batch_length_wins_over_the_row(self):
		b = self.batch("A", 3.555)
		self.assertTrue(al.batch_refusal(self.line.name, batch_no=b, length=11))

	def test_exact_length_line_is_not_checked_here(self):
		self.set_line(assorted_length="")
		self.assertIsNone(al.batch_refusal(self.line.name, batch_no=self.batch("A", 3.555)))


class TestBatchWiseReservationTool(FlLineCase):
	def tool(self, batch_no, length):
		doc = frappe.new_doc("Batch Wise Reservation Tool")
		doc.append("reservation_batches", {
			"sales_order": self.line.parent, "sales_order_item": self.line.name,
			"item_code": self.line.item_code, "batch_no": batch_no, "length": length,
			"reserved_qty": 1, "reserved_pieces": 2,
		})
		return doc

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_staged_row_outside_the_range_is_refused(self):
		b = self.batch("A", 3.555)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.tool(b, 3.555)._validate_assorted_lengths()
		self.assertIn("10 to 12 m", str(caught.exception))

	def test_staged_row_inside_the_range_passes(self):
		for suffix, length in (("A", 10), ("B", 12), ("C", 10.27)):
			self.tool(self.batch(suffix, length), length)._validate_assorted_lengths()

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_reserve_button_refuses_before_staging(self):
		doc = frappe.get_doc({
			"doctype": "Batch Wise Reservation Tool", "company": frappe.db.get_value("Sales Order", self.line.parent, "company"),
			"sales_order": self.line.parent, "posting_date": nowdate(), "warehouse": self.line.warehouse,
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		b = self.batch("A", 3.555)
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import add_to_reservation_batches

		with self.assertRaises(frappe.ValidationError) as caught:
			add_to_reservation_batches(
				doc.name, self.line.parent, self.line.name, self.line.item_code, "x", b, 1,
				length=3.555, pieces=2, warehouse=self.line.warehouse,
			)
		self.assertIn("3.555 m", str(caught.exception))
		doc.reload()
		self.assertEqual(doc.reservation_batches, [])


class TestPartyTransfer(FlLineCase):
	def validate_rows(self, length, batch_no):
		from madhav.madhav.doctype.party_transfer import party_transfer as pt

		doc = frappe.get_doc({
			"doctype": "Party Transfer", "company": "C", "item_code": self.line.item_code,
			"to_sales_order": self.line.parent, "to_sales_order_item": self.line.name,
			"items": [{"stock_reservation_entry": "SRE-A", "batch_no": batch_no, "transfer_qty": 1.74, "transfer_pieces": 3}],
		})
		source = frappe._dict(
			item_code=self.line.item_code, sales_order="SO-A", sales_order_item="SOI-A", company="C",
			customer="A", customer_name="A", warehouse="W", length=length, section_weight=20,
			open_qty=1.74, open_pieces=3, from_voucher_type="Batch Wise Reservation Tool",
		)
		with patch.object(pt, "get_open_reservation", return_value=source), \
			patch.object(pt.PartyTransfer, "is_qc_hold", return_value=False), \
			patch.object(frappe, "has_permission", return_value=True):
			doc.validate_rows()
		return doc.items[0]

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_reservation_outside_the_range_cannot_move_to_an_f_l_line(self):
		b = self.batch("A", 3.555)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.validate_rows(3.555, b)
		self.assertIn("only 10 to 12 m", str(caught.exception))

	def test_reservation_inside_the_range_moves(self):
		row = self.validate_rows(10.27, self.batch("A", 10.27))
		self.assertEqual(row.transfer_qty, 1.74)

	def test_exact_line_still_takes_any_length(self):
		# Unchanged (team, 1 Dec: "party to party transfer: we can reserve any length").
		self.set_line(assorted_length="")
		row = self.validate_rows(3.555, self.batch("A", 3.555))
		self.assertEqual(row.other_length, 1)


class TestStockUpload(FlLineCase):
	def order_line(self, length):
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import get_so_line_allowance

		doc = frappe.new_doc("Stock Upload")
		row = frappe._dict(sales_order=self.line.parent, item_code=self.line.item_code, length=length, qty=1, pieces=5)
		return doc._order_line(row, {}, {}, get_so_line_allowance)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_f_l_line_with_a_length_outside_the_range_takes_nothing(self):
		# An old order line marked F/L at 6 m (production has two, both closed).
		self.set_line(length_size=6)
		reason, line = self.order_line(6)
		self.assertIsNone(line)
		self.assertIn("The row is 6 m long", reason)
		self.assertIn("only 10 to 12 m", reason)

	def test_f_l_line_inside_the_range_still_reserves(self):
		reason, line = self.order_line(self.line.length_size)
		self.assertEqual((reason, line.name), (None, self.line.name))


class TestOwnProduction(FlLineCase):
	"""Sheet 9 T3 (assumption): Finish Work Order / Stock Transfer still reserve
	the order's own production by themselves on F/L / T/L lines, but only bars
	inside the range; others are skipped with a message."""

	def fwo(self, batch_no, length):
		with patch(f"{BWRT}.validate_length_for_so_reservation", side_effect=Reached), \
			patch("frappe.msgprint") as msgprint:
			frappe.new_doc("Finish Work Order").create_fg_stock_reservation(
				item_code=self.line.item_code, warehouse=self.line.warehouse, qty=1, so_qty=1,
				name="FWO-T", stock_uom="Tonne", work_order="WO-T", sales_order=self.line.parent,
				sales_order_item=self.line.name, batch_no=batch_no, length=length,
				from_voucher_type="Finish Work Order",
			)
		return msgprint

	def transfer(self, batch_no, length):
		with patch(f"{BWRT}.get_auto_reserve_available_qty", side_effect=Reached), \
			patch("frappe.msgprint") as msgprint:
			frappe.new_doc("Stock Transfer").create_fg_stock_reservation(
				item_code=self.line.item_code, warehouse=self.line.warehouse, qty=1, so_qty=1,
				name="ST-T", stock_uom="Tonne", work_order="WO-T", sales_order=self.line.parent,
				sales_order_item=self.line.name, batch_no=batch_no, length=length,
			)
		return msgprint

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_finish_work_order_skips_bars_outside_the_range(self):
		msgprint = self.fwo(self.batch("A", 3.555), 3.555)
		self.assertIn("Stock reservation skipped", msgprint.call_args[0][0])
		self.assertIn("10 to 12 m", msgprint.call_args[0][0])

	def test_finish_work_order_reserves_bars_inside_the_range(self):
		for suffix, length in (("A", 10), ("B", 12)):
			with self.assertRaises(Reached):
				self.fwo(self.batch(suffix, length), length)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_stock_transfer_skips_bars_outside_the_range(self):
		msgprint = self.transfer(self.batch("A", 12.001), 12.001)
		self.assertIn("12.001 m", msgprint.call_args[0][0])

	def test_stock_transfer_reserves_bars_inside_the_range(self):
		with self.assertRaises(Reached):
			self.transfer(self.batch("A", 10.27), 10.27)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_t_l_line(self):
		self.set_line(assorted_length="T/L", length_size=6)
		self.fwo(self.batch("A", 7.001, "T/L"), 7.001)
		with self.assertRaises(Reached):
			self.fwo(self.batch("B", 7, "T/L"), 7)

	def test_exact_line_unchanged(self):
		# Exact-length lines keep their own check (validate_length_for_so_reservation).
		self.set_line(assorted_length="")
		with self.assertRaises(Reached):
			self.fwo(self.batch("A", 3.555, None), 3.555)


class TestSalesOrder(FlLineCase):
	def copy(self):
		so = frappe.copy_doc(frappe.get_doc("Sales Order", self.line.parent))
		so.po_no = PFX + frappe.generate_hash(length=6)
		so.set("payment_schedule", [])
		if so.meta.has_field("workflow_state"):
			so.workflow_state = "Draft"
		return so

	def draft(self, length, assorted="F/L"):
		"""A new order as the form makes it: a copy of the open order, dated today."""
		so = self.copy()
		so.transaction_date = nowdate()
		so.delivery_date = add_days(nowdate(), 7)
		for row in so.items:
			row.delivery_date = so.delivery_date
		target = so.items[self.line.idx - 1]
		target.assorted_length = assorted
		target.length_size = length
		return so

	def test_hooks_cover_drafts_and_submit_only(self):
		events = frappe.get_hooks("doc_events")["Sales Order"]
		fn = "madhav.madhav.utils.assorted_length.validate_sales_order_lengths"
		self.assertIn(fn, events.get("before_save"))
		self.assertIn(fn, events.get("before_submit"))
		self.assertNotIn(fn, events.get("before_update_after_submit") or [])

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_new_order_outside_the_range_is_refused(self):
		for length, assorted in ((12.001, "F/L"), (9.999, "F/L"), (7.001, "T/L"), (11, "T/L")):
			with self.assertRaises(frappe.ValidationError) as caught:
				self.draft(length, assorted).insert(ignore_permissions=True)
			self.assertIn("Change the Length or the Assorted Length", str(caught.exception))

	def test_new_order_inside_the_range_saves(self):
		for length, assorted in ((10, "F/L"), (12, "F/L"), (5, "T/L"), (7, "T/L")):
			so = self.draft(length, assorted).insert(ignore_permissions=True)
			self.assertTrue(so.name)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_submit_is_checked_too(self):
		# Submitting straight away runs before_submit, not before_save.
		so = self.draft(13)
		so.docstatus = 1
		with self.assertRaises(frappe.ValidationError) as caught:
			so.insert(ignore_permissions=True)
		self.assertIn("the length is 13 m", str(caught.exception))

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_old_order_copied_or_amended_gets_a_plain_message(self):
		# A submitted order whose F/L line is 6 m (two closed orders on production).
		self.set_line(length_size=6)
		with self.assertRaises(frappe.ValidationError) as caught:
			so = self.copy()
			so.amended_from = self.line.parent
			so.insert(ignore_permissions=True)
		self.assertIn("F/L means a length of 10 to 12 m, but the length is 6 m", str(caught.exception))

	def test_submitted_order_is_not_touched(self):
		self.set_line(length_size=6)
		so = frappe.get_doc("Sales Order", self.line.parent)
		so.save(ignore_permissions=True)  # update after submit: no length check

	# -- Update Items -------------------------------------------------------------

	def update_items(self, change):
		from madhav.api import update_child_qty_rate

		so = frappe.get_doc("Sales Order", self.line.parent)
		items = [
			{
				"docname": d.name, "name": d.name, "idx": d.idx, "item_code": d.item_code,
				"delivery_date": str(d.delivery_date), "conversion_factor": d.conversion_factor,
				"qty": d.qty, "pieces": d.pieces, "length_size": d.length_size, "rate": d.rate,
				"uom": d.uom, "assorted_length": d.assorted_length or "",
			}
			for d in so.items
		]
		change(items)
		# The order's workflow is not what is tested here.
		with patch("madhav.api.get_workflow_name", return_value=None):
			update_child_qty_rate("Sales Order", json.dumps(items), so.name)

	def mine(self, items):
		return next(i for i in items if i["docname"] == self.line.name)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_update_items_refuses_a_length_outside_the_range(self):
		with self.assertRaises(frappe.ValidationError) as caught:
			self.update_items(lambda items: self.mine(items).update(length_size=12.001))
		self.assertIn("F/L means a length of 10 to 12 m", str(caught.exception))

	def test_update_items_takes_a_length_inside_the_range(self):
		self.update_items(lambda items: self.mine(items).update(length_size=10))
		self.assertEqual(frappe.db.get_value("Sales Order Item", self.line.name, "length_size"), 10)

	def test_update_items_keeps_the_assorted_length_chosen(self):
		# T/L chosen in the dialog sets 6 m there; both are saved.
		self.update_items(lambda items: self.mine(items).update(assorted_length="T/L", length_size=6))
		self.assertEqual(
			frappe.db.get_value("Sales Order Item", self.line.name, ["assorted_length", "length_size"]), ("T/L", 6)
		)

	def test_update_items_leaves_an_old_line_alone(self):
		# Legacy F/L line at 6 m: Update Items on another line still works.
		self.set_line(length_size=6)

		def change_other(items):
			other = next(i for i in items if i["docname"] != self.line.name)
			other["rate"] = other["rate"] + 1

		self.update_items(change_other)

	@unittest.skipIf(HOLD_ASSORTED_RANGE, "MAD-181 held on live (madhav/release_holds.py)")
	def test_update_items_on_an_old_line_gives_a_plain_message(self):
		self.set_line(length_size=6)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.update_items(lambda items: self.mine(items).update(rate=self.mine(items)["rate"] + 1))
		self.assertIn("the length is 6 m", str(caught.exception))
