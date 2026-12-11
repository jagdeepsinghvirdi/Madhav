# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Finish Work Order, team feedback 12 (10 Dec 2026).

MAD-182: "we want to reserve alternative length also in the Finish work order
if variation is marked and in case Market Unplanned is marked then it will
delink this production from sale order and any length and any weight can be
booked in the finish work order. Further weight will always be actual weight
in all the situations whether in sale order deliver as qty is marked or not."

MAD-197: "In case variation is Marked then it should allow to reserve any
length ... system should not restrict with the condition of 2 mtr."

MAD-188 / MAD-198: "At the time of production we should allow to book the
actual weight for RM proper consumption, either it is Section weight or it is
Actual weight billing."

MAD-187: "Ready Qty should always be on the actual weight."

"Market Unplanned" is the row's existing "Make it unplanned" check.
"""

import json
import os
import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.doctype.finish_work_order import finish_work_order as fwo_mod
from madhav.madhav.doctype.finish_work_order.finish_work_order import (
	FinishWorkOrder,
	_pwo_basis_qty,
	row_takes_any_length,
)

BWRT = "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool"
PFX = "TFWO12-"


def _quiet_msgprint(*args, **kwargs):
	"""frappe.msgprint without output; frappe.throw still raises through it."""
	exc = kwargs.get("raise_exception")
	if exc:
		raise (exc if isinstance(exc, type) and issubclass(exc, Exception) else frappe.ValidationError)(
			args[0] if args else kwargs.get("msg")
		)


class Reached(Exception):
	"""The reservation went on past the length rule."""


def _row(**kw):
	# PEN-WO-00482, FG000521 of MU-SO26-00498: 88 pcs × 12 m × 13.4 kg/m =
	# 14.1504 t section weight; 14.220 on the scale.
	base = {
		"idx": 1, "item": "FG000521", "work_order": "", "make_it_unplanned": 0, "variation": 0,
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


class TestActualWeightIsBooked(unittest.TestCase):
	"""Actual Ready Qty can be typed on every row and is what goes into stock."""

	def calc(self, **kw):
		row = _row(**kw)
		_doc([row]).set_row_calculations()
		return row

	def test_deliver_as_qty_off_keeps_the_typed_weight(self):
		# Team feedback 9 (Q9-3) replaced 14.220 with the section weight 14.150.
		row = self.calc()
		self.assertEqual(row.ready_qty, 14.22)
		self.assertAlmostEqual(row.calculated_qty, 14.1504, places=4)

	def test_typed_weight_is_not_replaced_when_pieces_change(self):
		self.assertEqual(self.calc(ready_pieces=84, ready_qty=13.6).ready_qty, 13.6)

	def test_booked_weight_is_the_actual_weight(self):
		for kw in ({}, {"deliver_as_qty": 1}, {"make_it_unplanned": 1}, {"sales_order": ""}):
			self.assertEqual(_pwo_basis_qty(_row(**kw)), 14.22, kw)

	def test_lighter_than_section_weight_is_booked_too(self):
		self.assertEqual(_pwo_basis_qty(_row(ready_qty=14.05)), 14.05)

	def test_actual_ready_qty_field_is_editable(self):
		path = os.path.join(os.path.dirname(fwo_mod.__file__), "..", "pending_work_orders", "pending_work_orders.json")
		with open(path) as f:
			field = next(d for d in json.load(f)["fields"] if d["fieldname"] == "ready_qty")
		self.assertFalse(field.get("read_only"))
		self.assertFalse(field.get("read_only_depends_on"))


class TestWeightChecks(unittest.TestCase):
	def setUp(self):
		orig_single = frappe.db.get_single_value
		orig_precision = frappe.get_precision
		frappe.db.get_single_value = lambda *a, **k: 10  # overproduction %
		frappe.get_precision = lambda *a, **k: 3
		self.addCleanup(setattr, frappe.db, "get_single_value", orig_single)
		self.addCleanup(setattr, frappe, "get_precision", orig_precision)

	def errors(self, row):
		doc = _doc([row])
		doc._action = "save"
		doc.set_row_calculations()
		doc._set_validation_mode(collect=True)
		doc.validate_entry_values()
		return doc.flags.get("fwo_save_errors") or []

	def test_extra_pieces_and_scale_weight_pass(self):
		self.assertEqual(self.errors(_row()), [])

	def test_weight_above_the_allowance_is_refused(self):
		# 13.507 + 10 % = 14.858.
		errs = self.errors(_row(ready_qty=15.0))
		self.assertEqual(len(errs), 1)
		self.assertIn("Actual Ready Qty 15.0", errs[0])


class TestVariationRow(unittest.TestCase):
	"""Which rows take any length."""

	def test_variation_row(self):
		self.assertTrue(row_takes_any_length(_row(variation=1)))

	def test_plain_row(self):
		with patch.object(fwo_mod.frappe.db, "get_value", return_value=0):
			self.assertFalse(row_takes_any_length(_row(work_order="WO-1"), "LINE-1"))

	def test_work_order_with_variation_allowed(self):
		# The row's flag is filled at Fetch; the Work Order decides too.
		with patch.object(fwo_mod.frappe.db, "get_value", return_value=1):
			self.assertTrue(row_takes_any_length(_row(work_order="WO-1")))

	def test_unplanned_row_is_not_on_the_order(self):
		self.assertFalse(row_takes_any_length(_row(variation=1, make_it_unplanned=1)))

	def test_on_submit_passes_it_to_the_reservation(self):
		doc = FinishWorkOrder.__new__(FinishWorkOrder)
		doc._fg_reservation_data = [{
			"item_code": "FG1", "warehouse": "W", "qty": 1, "so_qty": 1, "name": "R1", "stock_uom": "Tonne",
			"work_order": "WO-1", "sales_order": "SO-1", "sales_order_item": "L1", "batch_no": "B1",
			"quality_required": 0, "from_voucher_type": "Finish Work Order", "from_voucher_no": "FWO-1",
			"from_voucher_detail_no": "R1", "length": 10.0, "any_length": True,
		}]
		with patch.object(FinishWorkOrder, "create_fg_stock_reservation") as create:
			doc.on_submit()
		self.assertTrue(create.call_args.kwargs["any_length"])


class PlainLineCase(FrappeTestCase):
	"""An open line of a batch item with a length, no QC, not F/L / T/L."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.conf.developer_mode = 1
		frappe.local.doc_events_hooks = None
		no_qc = "and ifnull(soi.quality_required, 0) = 0" \
			if frappe.db.has_column("Sales Order Item", "quality_required") else ""
		rows = frappe.db.sql(
			f"""select soi.name, soi.parent, soi.idx, soi.item_code, soi.warehouse, soi.length_size
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			join tabItem i on i.name = soi.item_code
			where soi.docstatus = 1 and ifnull(soi.assorted_length, '') = '' and i.has_batch_no = 1 {no_qc}
				and soi.length_size > 3 and so.status in ('To Deliver and Bill', 'To Deliver')
				and soi.delivered_qty < soi.qty and ifnull(soi.variation_allowed, 0) = 0
			order by soi.creation desc limit 1""",
			as_dict=True,
		)
		if not rows:
			raise cls.skipTest(cls, "no open batch line with a length on this site")
		cls.line = rows[0]

	def tearDown(self):
		frappe.db.rollback()

	def batch(self, suffix, length):
		name = PFX + suffix
		frappe.db.sql(
			"""insert into tabBatch (name, batch_id, item, average_length, manufacturing_date,
				creation, modified, section_weight, pieces, batch_qty)
			values (%s, %s, %s, %s, '2026-11-01', now(), now(), 20, 10, 5)""",
			(name, name, self.line.item_code, length),
		)
		return name

	def reserve(self, length, any_length):
		b = self.batch("A", length)
		with patch(f"{BWRT}.get_auto_reserve_available_qty", side_effect=Reached), patch("frappe.msgprint", side_effect=_quiet_msgprint):
			frappe.new_doc("Finish Work Order").create_fg_stock_reservation(
				item_code=self.line.item_code, warehouse=self.line.warehouse, qty=1, so_qty=1,
				name="FWO-T", stock_uom="Tonne", work_order="WO-T", sales_order=self.line.parent,
				sales_order_item=self.line.name, batch_no=b, length=length,
				from_voucher_type="Finish Work Order", any_length=any_length,
			)


class TestVariationReservesAnotherLength(PlainLineCase):
	def test_variation_reserves_another_length_to_the_line(self):
		# MAD-197: a 10 m bar rolled for a 9.5 m line stays on the order.
		other = flt(self.line.length_size) + 2.5
		with self.assertRaises(Reached):
			self.reserve(other, any_length=True)

	def test_without_variation_the_exact_length_still_applies(self):
		other = flt(self.line.length_size) + 0.5
		with self.assertRaises(frappe.ValidationError) as caught:
			self.reserve(other, any_length=False)
		self.assertIn("tick Variation Allowed on the order line", str(caught.exception))

	def test_without_variation_the_exact_length_reserves(self):
		with self.assertRaises(Reached):
			self.reserve(flt(self.line.length_size), any_length=False)

	def test_save_check_skips_a_variation_row(self):
		doc = _doc([])
		doc._set_validation_mode(collect=True)
		other = flt(self.line.length_size) + 2.5
		row = _row(variation=1, item=self.line.item_code, sales_order=self.line.parent, length_size=other)
		doc._validate_row_length_against_so(row, self.line.name)
		self.assertEqual(doc.flags.get("fwo_save_errors") or [], [])

	def test_save_check_refuses_another_length_without_variation(self):
		doc = _doc([])
		doc._set_validation_mode(collect=True)
		other = flt(self.line.length_size) + 2.5
		row = _row(variation=0, item=self.line.item_code, sales_order=self.line.parent, length_size=other)
		doc._validate_row_length_against_so(row, self.line.name)
		errors = doc.flags.get("fwo_save_errors") or []
		self.assertEqual(len(errors), 1)
		self.assertIn("Variation Allowed", errors[0])

	def test_variation_allowed_on_the_order_line_counts(self):
		frappe.db.set_value("Sales Order Item", self.line.name, "variation_allowed", 1, update_modified=False)
		doc = _doc([])
		doc._set_validation_mode(collect=True)
		row = _row(variation=0, item=self.line.item_code, sales_order=self.line.parent,
			length_size=flt(self.line.length_size) + 2.5)
		doc._validate_row_length_against_so(row, self.line.name)
		self.assertEqual(doc.flags.get("fwo_save_errors") or [], [])


class TestMarketUnplanned(unittest.TestCase):
	"""Make it unplanned: not linked to the order, any length and weight."""

	def test_no_reservation_without_the_order(self):
		with patch("frappe.new_doc") as new_doc:
			self.assertIsNone(FinishWorkOrder.__new__(FinishWorkOrder).create_fg_stock_reservation(
				item_code="FG1", warehouse="W", qty=1, so_qty=1, name="R", stock_uom="Tonne",
				work_order="WO", sales_order="", sales_order_item=None, batch_no="B", length=3.0,
			))
		new_doc.assert_not_called()

	def test_any_weight_and_pieces_are_the_row(self):
		row = _row(make_it_unplanned=1, sales_order="", ready_qty=20.0, ready_pieces=150, length_size=3.0)
		_doc([row]).set_row_calculations()
		self.assertEqual((row.qty, row.pieces, row.ready_qty), (20.0, 150, 20.0))
		self.assertEqual(_pwo_basis_qty(row), 20.0)


class TestPoSheetReadyAtActualWeight(unittest.TestCase):
	def test_ready_qty_is_the_actual_weight(self):
		from madhav.madhav.report.po_sheet.bulk import posted_ready_qty

		self.assertEqual(posted_ready_qty(_row()), 14.22)
		self.assertEqual(posted_ready_qty(_row(ready_qty=14.05)), 14.05)

	def test_written_off_batch_leaves_nothing_ready(self):
		# MU-SO26-00379 shape: the row posted the section weight (old rule), the
		# Material Issue took all of it; Ready is the actual weight, so the
		# whole actual weight is given away (old code left 0.07 t Ready).
		from madhav.madhav.report.po_sheet.po_sheet import written_off_rows

		class Bulk:
			def written_off(self, batch):
				return 14.1504

			def posted_qty(self, pwo):
				return 14.1504

		pwo = _row(name="PWO-1")
		rows = written_off_rows([pwo], {"PWO-1": "B1"}, Bulk())
		self.assertEqual(len(rows), 1)
		self.assertAlmostEqual(rows[0].transfer_qty, 14.22, places=6)
		self.assertEqual(rows[0].transfer_pieces, 88)

	def test_half_written_off_is_half_of_the_actual_weight(self):
		from madhav.madhav.report.po_sheet.po_sheet import written_off_rows

		class Bulk:
			def written_off(self, batch):
				return 7.0752

			def posted_qty(self, pwo):
				return 14.1504

		rows = written_off_rows([_row(name="PWO-1")], {"PWO-1": "B1"}, Bulk())
		self.assertAlmostEqual(rows[0].transfer_qty, 7.11, places=6)
		self.assertEqual(rows[0].transfer_pieces, 44)
