# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""F/L and T/L lines and Variation Allowed: no length range anywhere.

Team feedback 12 (10 Dec 2026), MAD-181: "we Do not want to restrict by the
range of 10-12 or 5-7 in any where because it all depends upon customer
approval and physical stock availability. Further if system auto reserve it
will not be aligned with customer approval and physical stock availability.
So selection should only be by selection." This reverses team feedback 11,
1.3 (F/L 10-12 m, T/L 5-7 m; MU-SO26-00671 had a 3.555 m batch).

MAD-197: "In case variation is Marked then it should allow to reserve any
length ... system should not restrict with the condition of 2 mtr."

Covered here (the Sales Order's Reserve list, which still takes nothing by
itself on an F/L / T/L line, is in monkey_patch/test_reserve_stock_other_lengths.py):
- Sales Order: any length on an F/L / T/L line, on a draft, a submit and in
  Update Items; Update Items keeps the Assorted Length chosen;
- Batch Wise Reservation Tool, Party Transfer and Stock Upload take any length
  on an F/L / T/L line; Party Transfer marks no "other length" on an F/L / T/L
  or Variation Allowed line;
- the order's own production (Finish Work Order / Stock Transfer) reserves
  bars of any length on an F/L / T/L line.

Everything runs on the local production copy and is rolled back.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from madhav.madhav.utils import assorted_length as al

PFX = "TFL12-"


def _quiet_msgprint(*args, **kwargs):
	"""frappe.msgprint without output; frappe.throw still raises through it."""
	exc = kwargs.get("raise_exception")
	if exc:
		raise (exc if isinstance(exc, type) and issubclass(exc, Exception) else frappe.ValidationError)(
			args[0] if args else kwargs.get("msg")
		)
BWRT = "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool"


class Reached(Exception):
	"""The reservation went on past the length rule."""


class TestNoRange(FrappeTestCase):
	def test_no_range_for_any_assorted_length(self):
		for assorted in ("F/L", "T/L", " f/l ", "", None, "R/L"):
			self.assertIsNone(al.assorted_range(assorted))

	def test_f_l_and_t_l_are_still_assorted(self):
		self.assertTrue(al.is_assorted("F/L"))
		self.assertTrue(al.is_assorted(" t/l "))
		self.assertFalse(al.is_assorted("R/L"))
		self.assertFalse(al.is_assorted(""))

	def test_old_range_helpers_are_gone(self):
		for name in ("ASSORTED_LENGTH_RANGES", "batch_refusal", "throw_if_out_of_range",
				"production_skip_message", "line_length_error"):
			self.assertFalse(hasattr(al, name), name)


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


class TestLineTakesAnyLength(FlLineCase):
	def test_f_l_and_t_l_lines(self):
		self.assertTrue(al.line_takes_any_length(self.line.name))
		self.set_line(assorted_length="T/L")
		self.assertTrue(al.line_takes_any_length(self.line.name))

	def test_variation_allowed_line(self):
		self.set_line(assorted_length="", variation_allowed=1)
		self.assertTrue(al.line_takes_any_length(self.line.name))

	def test_plain_line_keeps_its_length(self):
		self.set_line(assorted_length="", variation_allowed=0)
		self.assertFalse(al.line_takes_any_length(self.line.name))


class TestBatchWiseReservationTool(FlLineCase):
	def test_reserve_button_takes_any_length(self):
		doc = frappe.get_doc({
			"doctype": "Batch Wise Reservation Tool", "company": frappe.db.get_value("Sales Order", self.line.parent, "company"),
			"sales_order": self.line.parent, "posting_date": nowdate(), "warehouse": self.line.warehouse,
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		b = self.batch("A", 3.555)
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import add_to_reservation_batches

		# Old code refused 3.555 m before it reached the qty limits.
		with patch(f"{BWRT}.get_reservation_ceiling", side_effect=Reached):
			with self.assertRaises(Reached):
				add_to_reservation_batches(
					doc.name, self.line.parent, self.line.name, self.line.item_code, "x", b, 1,
					length=3.555, pieces=2, warehouse=self.line.warehouse,
				)

	def test_save_has_no_length_check(self):
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			BatchWiseReservationTool,
		)

		self.assertFalse(hasattr(BatchWiseReservationTool, "_validate_assorted_lengths"))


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

	def test_any_length_moves_to_an_f_l_line_unmarked(self):
		row = self.validate_rows(3.555, self.batch("A", 3.555))
		self.assertEqual((row.transfer_qty, row.other_length), (1.74, 0))

	def test_variation_allowed_line_takes_any_length_unmarked(self):
		# MAD-197: no 2 m mark on a Variation Allowed line.
		self.set_line(assorted_length="", variation_allowed=1)
		row = self.validate_rows(3.555, self.batch("A", 3.555, None))
		self.assertEqual(row.other_length, 0)

	def test_plain_line_still_marks_other_lengths(self):
		# Unchanged (team, 1 Dec: "party to party transfer: we can reserve any length").
		self.set_line(assorted_length="", variation_allowed=0)
		row = self.validate_rows(3.555, self.batch("A", 3.555, None))
		self.assertEqual(row.other_length, 1)


class TestStockUpload(FlLineCase):
	def order_line(self, length):
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import get_so_line_allowance

		doc = frappe.new_doc("Stock Upload")
		row = frappe._dict(sales_order=self.line.parent, item_code=self.line.item_code, length=length, qty=1, pieces=5)
		return doc._order_line(row, {}, {}, get_so_line_allowance)

	def test_f_l_line_at_6_m_takes_the_row(self):
		# An F/L line at 6 m (old code: "only 10 to 12 m", row sent to For Mill).
		self.set_line(length_size=6)
		reason, line = self.order_line(6)
		self.assertEqual((reason, line and line.name), (None, self.line.name))


class TestOwnProduction(FlLineCase):
	"""The order's own production on an F/L / T/L line is reserved at any length."""

	def fwo(self, batch_no, length):
		with patch(f"{BWRT}.get_auto_reserve_available_qty", side_effect=Reached), \
			patch("frappe.msgprint", side_effect=_quiet_msgprint) as msgprint:
			frappe.new_doc("Finish Work Order").create_fg_stock_reservation(
				item_code=self.line.item_code, warehouse=self.line.warehouse, qty=1, so_qty=1,
				name="FWO-T", stock_uom="Tonne", work_order="WO-T", sales_order=self.line.parent,
				sales_order_item=self.line.name, batch_no=batch_no, length=length,
				from_voucher_type="Finish Work Order",
			)
		return msgprint

	def transfer(self, batch_no, length):
		with patch(f"{BWRT}.get_auto_reserve_available_qty", side_effect=Reached), \
			patch("frappe.msgprint", side_effect=_quiet_msgprint) as msgprint:
			frappe.new_doc("Stock Transfer").create_fg_stock_reservation(
				item_code=self.line.item_code, warehouse=self.line.warehouse, qty=1, so_qty=1,
				name="ST-T", stock_uom="Tonne", work_order="WO-T", sales_order=self.line.parent,
				sales_order_item=self.line.name, batch_no=batch_no, length=length,
			)
		return msgprint

	def test_finish_work_order_reserves_any_length(self):
		for suffix, length in (("A", 3.555), ("B", 12.001)):
			with self.assertRaises(Reached):
				self.fwo(self.batch(suffix, length), length)

	def test_stock_transfer_reserves_any_length(self):
		with self.assertRaises(Reached):
			self.transfer(self.batch("A", 12.001), 12.001)

	def test_t_l_line(self):
		self.set_line(assorted_length="T/L", length_size=6)
		with self.assertRaises(Reached):
			self.fwo(self.batch("A", 11, "T/L"), 11)

	def test_exact_line_unchanged(self):
		# Exact-length lines keep their own check.
		self.set_line(assorted_length="", variation_allowed=0)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.fwo(self.batch("A", 3.555, None), 3.555)
		self.assertIn("is not the Sales Order length", str(caught.exception))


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

	def test_no_length_hooks(self):
		events = frappe.get_hooks("doc_events")["Sales Order"]
		fn = "madhav.madhav.utils.assorted_length.validate_sales_order_lengths"
		self.assertNotIn(fn, events.get("before_save") or [])
		self.assertNotIn(fn, events.get("before_submit") or [])

	def test_new_order_with_any_length_saves(self):
		for length, assorted in ((12.001, "F/L"), (3.555, "F/L"), (7.001, "T/L"), (11, "T/L")):
			so = self.draft(length, assorted).insert(ignore_permissions=True)
			self.assertTrue(so.name)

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

	def test_update_items_takes_any_length(self):
		self.update_items(lambda items: self.mine(items).update(length_size=12.001))
		self.assertEqual(frappe.db.get_value("Sales Order Item", self.line.name, "length_size"), 12.001)

	def test_update_items_keeps_the_assorted_length_chosen(self):
		# T/L chosen in the dialog sets 6 m there; both are saved.
		self.update_items(lambda items: self.mine(items).update(assorted_length="T/L", length_size=6))
		self.assertEqual(
			frappe.db.get_value("Sales Order Item", self.line.name, ["assorted_length", "length_size"]), ("T/L", 6)
		)

	def test_update_items_on_an_old_line_at_6_m(self):
		self.set_line(length_size=6)
		self.update_items(lambda items: self.mine(items).update(rate=self.mine(items)["rate"] + 1))
