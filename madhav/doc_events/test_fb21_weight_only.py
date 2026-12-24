# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Round and Flat trading items sold by weight only (team, 21 Dec 2026).

"Round and Flat items are billed strictly in tonnage, with only the bundle count and tonnage
mentioned on the invoice. Accordingly, the length requirement should be skipped for these items."

What refused such an item before (found on the 22 Dec local copy of live, tonnage only, no
pieces, no length; FS001988 "F 35X8 MS" and FS000811 "R 25MM MS TESTED"):
- a Delivery Note row of a Deliver-as-Qty order (from reserved stock, typed batch, or a
  shortfall): "Row #1: Item FS001988 is missing length, so pieces cannot be calculated. Enter
  the pieces or the missing dimension before submit." (Missing Dimensions);
- Reserve on an order line with a length (6 m) when the batches have none: "No stock was
  reserved — no eligible batches found for the given constraints.";
- the order's own reservation checks (Batch Wise Reservation Tool / Stock Transfer / Finish
  Work Order): "Cannot reserve against Sales Order ...: length is missing for item ...".
Material Request, Purchase Order, Purchase Receipt, Sales Order, a Delivery Note without an
order, Sales Invoice and Stock Entry already went through with tonnage only.

The Item flag is a new column the local site does not have before migrate, so these tests
switch it on by patching weight_only.is_weight_only (nothing is written to the Item).
Every test rolls back.
"""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, today

from madhav.doc_events import delivery_note as dn_events
from madhav.madhav.utils import weight_only

_dev_mode = None

FLAT = "FS001988"  # F 35X8 MS
ROUND = "FS000811"  # R 25MM MS TESTED
OTHER = "FS000531"  # A 90X90X6 HT TESTED: trading, not on the lists
COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
WAREHOUSE = "Finished Goods RD - MUPL"  # no stock of FLAT / ROUND on the copy of live
BRANCH = {"branch": "Rolling Division", "cost_center": "Rolling Division - MUPL"}
PATCH_PATH = "madhav.madhav.utils.weight_only.is_weight_only"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def weight_only_items(*codes):
	"""Tick "Sold by Weight Only" on these items for the test (not written to the Item)."""
	return patch(PATCH_PATH, side_effect=lambda code: code in codes)


def daq_row(item_code, **kw):
	"""A Deliver-as-Qty Delivery Note row with a batch and blank pieces / length."""
	row = dict(
		idx=1,
		item_code=item_code,
		custom_deliver_as_qty=1,
		pieces=0,
		batch_no="MUBT-TEST",
		serial_and_batch_bundle=None,
		length_size=0,
		average_length=0,
		section_weight=0,
	)
	row.update(kw)
	return SimpleNamespace(**row)


def so_line_with_length():
	"""A submitted Sales Order line with an exact length (not F/L / T/L, no Variation)."""
	rows = frappe.db.sql(
		"""select soi.name, soi.parent, soi.item_code, soi.length_size
		from `tabSales Order Item` soi
		inner join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and soi.length_size > 0
			and ifnull(soi.assorted_length, '') not in ('F/L', 'T/L', 'FL', 'TL')
		order by so.creation desc limit 20""",
		as_dict=True,
	)
	from madhav.madhav.utils.assorted_length import line_variation_allowed

	return next((r for r in rows if not line_variation_allowed(r.name)), None)


class TestItemList(FrappeTestCase):
	"""The patch reads the team's two lists, committed with the app."""

	def test_lists_hold_the_66_flat_and_49_round_items(self):
		from madhav.patches.v1_0 import fb21_weight_only_items as p

		with open(p.LIST_FILE, encoding="utf-8") as f:
			data = json.load(f)
		self.assertEqual(len(data["flat"]), 66)
		self.assertEqual(len(data["round"]), 49)
		self.assertTrue(all(name.startswith("F ") for _code, name in data["flat"]))
		self.assertTrue(all(name.startswith("R ") for _code, name in data["round"]))
		codes = p.item_codes()
		self.assertEqual(len(codes), 115)
		self.assertIn(FLAT, codes)
		self.assertIn(ROUND, codes)
		self.assertNotIn(OTHER, codes)

	def test_flag_items_ticks_only_listed_items_that_exist(self):
		from madhav.patches.v1_0 import fb21_weight_only_items as p

		with patch.object(frappe.db, "set_value") as set_value:
			ticked = p.flag_items([FLAT, ROUND, "NO-SUCH-ITEM-FB21"])
		self.assertEqual(ticked, [FLAT, ROUND])
		self.assertEqual(
			[c.args[:4] for c in set_value.call_args_list],
			[("Item", FLAT, weight_only.ITEM_FIELD, 1), ("Item", ROUND, weight_only.ITEM_FIELD, 1)],
		)
		self.assertTrue(all(c.kwargs.get("update_modified") is False for c in set_value.call_args_list))

	def test_patch_fields_are_the_fixture_fields(self):
		from madhav.patches.v1_0 import fb21_weight_only_items as p

		path = os.path.join(frappe.get_app_path("madhav"), "fixtures", "custom_field.json")
		with open(path, encoding="utf-8") as f:
			fixtures = {(r["dt"], r["fieldname"]): r for r in json.load(f)}
		for dt, fields in p.custom_fields().items():
			for field in fields:
				fixture = fixtures.get((dt, field["fieldname"]))
				self.assertIsNotNone(fixture, (dt, field["fieldname"]))
				for key in ("label", "fieldtype", "insert_after", "module"):
					self.assertEqual(fixture[key], field[key], (dt, field["fieldname"], key))


class TestMissingDimensions(FrappeTestCase):
	"""Deliver-as-Qty Delivery Note: blank pieces and no length."""

	def test_weight_only_row_is_not_stopped(self):
		doc = SimpleNamespace(items=[daq_row(FLAT), daq_row(ROUND, idx=2, section_weight=3.851)])
		with weight_only_items(FLAT, ROUND):
			dn_events._block_blank_pieces_without_dimensions(doc)  # no "Missing Dimensions"

	def test_other_items_are_still_stopped(self):
		doc = SimpleNamespace(items=[daq_row(FLAT), daq_row(OTHER, idx=2)])
		with weight_only_items(FLAT):
			with self.assertRaises(frappe.ValidationError) as ctx:
				dn_events._block_blank_pieces_without_dimensions(doc)
		self.assertIn(OTHER, str(ctx.exception))
		self.assertIn("missing length and section weight", str(ctx.exception))

	def test_unticked_flat_item_is_still_stopped(self):
		doc = SimpleNamespace(items=[daq_row(FLAT)])
		with weight_only_items():
			with self.assertRaises(frappe.ValidationError):
				dn_events._block_blank_pieces_without_dimensions(doc)


class TestNoLengthRuleWhenReserving(FrappeTestCase):
	"""An order line with a length: no length window for an item sold by weight only."""

	def setUp(self):
		self.line = so_line_with_length()
		if not self.line:
			self.skipTest("no submitted Sales Order line with an exact length")

	def test_reserve_button_has_no_length_window(self):
		from madhav.madhav.monkey_patch.stock_reservation_entry import _get_batch_constraints

		with weight_only_items():
			before = _get_batch_constraints("Sales Order", self.line.name, self.line.item_code)
		self.assertIsNotNone(before.min_length)  # the exact length, as before
		with weight_only_items(self.line.item_code):
			after = _get_batch_constraints("Sales Order", self.line.name, self.line.item_code)
		self.assertIsNone(after.min_length)
		self.assertIsNone(after.max_length)
		self.assertFalse(after.get("pick_only"))  # oldest first, nothing to tick

	def test_order_reservation_checks_take_a_batch_without_length(self):
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			get_auto_reserve_length_window,
			validate_length_for_so_reservation,
		)

		args = dict(sales_order=self.line.parent, item_code=self.line.item_code, batch_no=None)
		with weight_only_items():
			with self.assertRaises(frappe.ValidationError):
				validate_length_for_so_reservation(self.line.name, 0, **args)
		with weight_only_items(self.line.item_code):
			min_length, max_length, so_length = get_auto_reserve_length_window(self.line.name)
			validate_length_for_so_reservation(self.line.name, 0, **args)  # no "length is missing"
		self.assertIsNone(min_length)
		self.assertIsNone(max_length)
		self.assertEqual(flt(so_length), flt(self.line.length_size))

	def test_line_takes_any_length(self):
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			get_so_length_window,
		)
		from madhav.madhav.utils.assorted_length import line_takes_any_length

		with weight_only_items():
			self.assertFalse(line_takes_any_length(self.line.name))
			self.assertIsNotNone(get_so_length_window(self.line.name)[0])  # Party Transfer ± 2 m
		with weight_only_items(self.line.item_code):
			self.assertTrue(line_takes_any_length(self.line.name))
			self.assertIsNone(get_so_length_window(self.line.name)[0])


class TestTradingFlowTonnageOnly(FrappeTestCase):
	"""Purchase Receipt -> Deliver-as-Qty order -> Reserve -> Delivery Note, tonnes only."""

	def setUp(self):
		self.pr_template = frappe.db.get_value(
			"Purchase Receipt",
			{"docstatus": 1, "company": COMPANY, "naming_series": "RDPROS.YY.-.#####", "is_return": 0},
			"name",
			order_by="creation desc",
		)
		self.so_template = frappe.db.get_value(
			"Sales Order",
			{"docstatus": 1, "company": COMPANY, "deliver_as_qty": 1, "quality_required": 0},
			"name",
			order_by="creation desc",
		)
		if not self.pr_template or not self.so_template:
			self.skipTest("no trading Purchase Receipt / Deliver-as-Qty Sales Order to copy")
		# The order's approval workflow is not what is tested here.
		self.workflow = patch.object(Document, "validate_workflow", lambda doc: None)
		self.workflow.start()

	def tearDown(self):
		self.workflow.stop()
		frappe.db.rollback()

	def run(self, result=None):
		try:
			return super().run(result)
		finally:
			frappe.db.rollback()

	def receive(self, item_code, qty):
		pr = frappe.copy_doc(frappe.get_doc("Purchase Receipt", self.pr_template))
		pr.items = []
		pr.posting_date = today()
		pr.set_posting_time = 0
		pr.supplier_delivery_note = "FB21-TEST-" + frappe.generate_hash(length=8)
		pr.append("items", {
			**BRANCH, "item_code": item_code, "qty": qty, "received_qty": qty, "uom": "Tonne",
			"rate": 50000, "warehouse": WAREHOUSE, "pieces": 0, "average_length": 0,
		})
		pr.insert()
		pr.submit()
		return pr

	def order(self, item_code, qty, length=0):
		so = frappe.copy_doc(frappe.get_doc("Sales Order", self.so_template))
		so.items = []
		so.payment_schedule = []  # the template's due dates are old: ERPNext rebuilds the schedule for today
		so.deliver_as_qty = 1
		so.quality_required = 0  # no QC: Reserve reserves in place
		so.transaction_date = today()
		so.delivery_date = add_days(today(), 5)
		so.po_no = "FB21-TEST-" + frappe.generate_hash(length=8)
		so.append("items", {
			**BRANCH, "item_code": item_code, "qty": qty, "uom": "Tonne", "rate": 60000,
			"warehouse": WAREHOUSE, "delivery_date": add_days(today(), 5), "length_size": length,
		})
		so.insert()
		so.submit()
		return so

	def reserve(self, so):
		from madhav.api import create_stock_reservation_entries

		row = so.items[0]
		create_stock_reservation_entries(so.name, frappe.as_json([{
			"__checked": 1, "sales_order_item": row.name, "item_code": row.item_code,
			"warehouse": WAREHOUSE, "length_size": row.length_size, "pieces": 0,
			"section_weight": flt(frappe.db.get_value("Item", row.item_code, "weight_per_meter")),
			"qty_to_reserve": flt(row.qty), "min_length": None, "max_length": None, "picked_batches": [],
		}]))
		return flt(frappe.db.sql(
			"""select sum(reserved_qty) from `tabStock Reservation Entry`
			where voucher_no = %s and docstatus = 1""",
			so.name,
		)[0][0], 3)

	def deliver(self, so):
		frappe.flags.args = None
		dn = dn_events.make_delivery_note_custom(
			so.name, kwargs={"for_reserved_stock": True, "selected_sre": [so.items[0].name]}
		)
		dn.posting_date = today()
		dn.set_posting_time = 0
		for row in dn.items:
			row.invoice_qty = row.qty
			row.pieces = 0
			row.update(BRANCH)
			if row.meta.has_field(weight_only.BUNDLES_FIELD):
				row.set(weight_only.BUNDLES_FIELD, 4)
		dn.insert()
		dn.submit()
		return dn

	def test_flat_and_round_go_out_in_tonnes(self):
		with weight_only_items(FLAT, ROUND):
			for item_code in (FLAT, ROUND):
				self.receive(item_code, 2.5)
				so = self.order(item_code, 2.0)
				self.assertEqual(self.reserve(so), 2.0)
				dn = self.deliver(so)  # was: "Row #1: Item ... is missing length"
				self.assertEqual(dn.docstatus, 1)
				self.assertEqual(flt(dn.items[0].qty, 3), 2.0)
				self.assertEqual(dn.items[0].pieces, 0)

	def test_order_line_with_a_length_still_reserves(self):
		with weight_only_items(FLAT):
			self.receive(FLAT, 2.5)
			so = self.order(FLAT, 2.0, length=6)
			self.assertEqual(self.reserve(so), 2.0)  # was: nothing reserved, no eligible batches
			self.assertEqual(self.deliver(so).docstatus, 1)

	def test_other_items_keep_the_missing_dimensions_check(self):
		with weight_only_items(ROUND):  # FLAT not ticked
			self.receive(FLAT, 2.5)
			so = self.order(FLAT, 2.0)
			self.reserve(so)
			with self.assertRaises(frappe.ValidationError) as ctx:
				self.deliver(so)
		self.assertIn("is missing length", str(ctx.exception))
