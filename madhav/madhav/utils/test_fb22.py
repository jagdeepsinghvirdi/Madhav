# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 22 (22 Dec 2026): PO Sheet totals (MAD-245), no reservation for Advance Madhav Stelco
(MAD-254) and round and flat items without a length on the Sales Order (MAD-252). Real data on the local copy; every test rolls back."""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.report.po_sheet import po_sheet

STELCO = "STP00617"
BWRT = "Batch Wise Reservation Tool"


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def setUpModule():
	# This checkout's hooks, not the cached ones of the running site.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


class Case(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()


class TestPoSheetNeverBelowZero(Case):
	def test_line_sent_beyond_ready_and_ordered_is_zero(self):
		row = po_sheet.settle_by_pieces({"pcs": 10, "balance_pcs": 2, "balance_weight": -0.411, "rfd_pc": 1, "rfd": -1.924,
			"pending_ready_pc": 1, "pending_ready_weight": 0.5})
		self.assertEqual((row["rfd"], row["balance_weight"]), (0, 0))

	def test_line_without_pieces(self):
		row = po_sheet.settle_by_pieces({"pcs": 0, "balance_weight": -0.3, "rfd": -0.2})
		self.assertEqual((row["rfd"], row["balance_weight"]), (0, 0))

	def test_what_is_left_stays(self):
		row = po_sheet.settle_by_pieces({"pcs": 10, "balance_pcs": 2, "balance_weight": 0.411, "rfd_pc": 1, "rfd": 1.924})
		self.assertEqual((row["rfd"], row["balance_weight"]), (1.924, 0.411))

	def test_complete_orders_match_so_consolidated_status(self):
		"""Their test: Order Status Complete, the two reports' totals."""
		from madhav.madhav.report.po_sheet.sales_status import consolidate_by_order

		rows = po_sheet.get_data({"order_status": "Complete", "from_date": "2026-10-01", "to_date": "2026-12-31"})
		self.assertTrue(rows)
		self.assertEqual([r["sales_order"] for r in rows if flt(r.get("rfd")) < 0 or flt(r.get("balance_weight")) < 0], [])
		orders = consolidate_by_order(rows)
		for line_field, order_field in (("rfd", "rfd"), ("balance_weight", "balance_weight")):
			if any(order_field in o for o in orders):
				self.assertAlmostEqual(sum(flt(r.get(line_field)) for r in rows), sum(flt(o.get(order_field)) for o in orders), 2)


class TestNoReservationForStelco(Case):
	def setUp(self):
		from madhav.madhav.utils import extra_production as ep

		if ep.extra_production_customer() != STELCO:
			self.skipTest("Extra Production Customer is not set to Advance Madhav Stelco")
		line = """select soi.name, soi.parent, soi.item_code, soi.warehouse, soi.stock_qty from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent where so.docstatus = 1 and so.customer {} %s
			and so.status not in ('Closed', 'Completed') order by so.creation desc limit 1"""
		stelco = frappe.db.sql(line.format("="), STELCO, as_dict=True)
		other = frappe.db.sql(line.format("!="), STELCO, as_dict=True)
		if not (stelco and other):
			self.skipTest("no open order")
		self.stelco, self.other = stelco[0], other[0]

	def details(self, line):
		return [{"sales_order_item": line.name, "item_code": line.item_code, "warehouse": line.warehouse, "qty_to_reserve": 0.1}]

	def test_reserve_button_refuses(self):
		from madhav import api

		for method in (api.preview_stock_reservation, api.create_stock_reservation_entries):
			with self.assertRaises(frappe.ValidationError) as e:
				method(self.stelco.parent, json.dumps(self.details(self.stelco)))
			self.assertIn("Stock is not reserved for", str(e.exception))

	def test_submitting_the_order_reserves_nothing_and_does_not_stop(self):
		from madhav.madhav.monkey_patch import stock_reservation_entry as srm

		so = frappe.get_doc("Sales Order", self.stelco.parent)
		before = frappe.db.count("Stock Reservation Entry", {"voucher_no": so.name})
		srm.create_stock_reservation_entries_for_so_items(so)
		self.assertEqual(frappe.db.count("Stock Reservation Entry", {"voucher_no": so.name}), before)

	def tool(self, line):
		doc = frappe.new_doc(BWRT)
		doc.append("reservation_batches", {"sales_order": line.parent, "sales_order_item": line.name,
			"item_code": line.item_code, "reserved_qty": 0.1})
		return doc

	def test_tool_refuses(self):
		with self.assertRaises(frappe.ValidationError) as e:
			self.tool(self.stelco).validate()
		self.assertIn("Stock is not reserved for", str(e.exception))

	def test_tool_takes_other_customers(self):
		doc = self.tool(self.other)
		with patch.object(type(doc), "_validate_reservation_within_batch"), \
			patch.object(type(doc), "_validate_pieces_match_qty"), \
			patch.object(type(doc), "_validate_qc_lines_not_from_qc_warehouse"):
			doc.validate()

	def test_entry_made_by_hand_refused_other_sources_left_alone(self):
		from madhav.madhav.utils.extra_production import refuse_reservation_entry

		def entry(so, source):
			return frappe._dict(voucher_type="Sales Order", voucher_no=so, docstatus=0, from_voucher_type=source)

		for source in (None, "", BWRT):
			with self.assertRaises(frappe.ValidationError):
				refuse_reservation_entry(entry(self.stelco.parent, source))
			refuse_reservation_entry(entry(self.other.parent, source))
		for source in ("Stock Upload", "Purchase Receipt", "Party Transfer"):
			refuse_reservation_entry(entry(self.stelco.parent, source))
		self.assertIn("madhav.madhav.utils.extra_production.refuse_reservation_entry",
			frappe.get_doc_hooks()["Stock Reservation Entry"]["validate"])


class TestRoundAndFlatOnTheOrder(Case):
	def test_length_is_not_mandatory_on_their_rows(self):
		field = frappe.get_meta("Sales Order Item").get_field("assorted_length")
		self.assertEqual(field.mandatory_depends_on, "eval:doc.length_size==0 && !doc.sold_by_weight_only")
		tick = frappe.get_meta("Sales Order Item").get_field("sold_by_weight_only")
		self.assertEqual((tick.fetch_from, tick.hidden, tick.read_only), ("item_code.sold_by_weight_only", 1, 1))

	def test_new_order_row_takes_the_tick_from_the_item(self):
		source = frappe.db.get_value("Sales Order", {"docstatus": 1, "status": ["!=", "Closed"]}, order_by="creation desc")
		so = frappe.copy_doc(frappe.get_doc("Sales Order", source))
		so.items = so.items[:1]
		so.payment_schedule = []
		so.items[0].update({"item_code": "FS000628", "item_name": None, "length_size": 0, "pieces": 0, "assorted_length": None,
			"qty": 2, "bom_no": None, "sold_by_weight_only": 0})
		so.delivery_date = so.items[0].delivery_date = "2027-01-15"
		so.transaction_date = "2026-12-23"
		so._action = "save"
		so._validate_links()  # fills the fetched fields, as Save does
		self.assertEqual(cint(so.items[0].sold_by_weight_only), 1)

	def test_items_ticked(self):
		codes = ["FS000628", "FS001979", "FS001989", "FS001990", "FS001991", "FS001992", "FS001993"]
		self.assertEqual(frappe.db.count("Item", {"name": ["in", codes], "sold_by_weight_only": 1}), len(codes))

	def test_names(self):
		from madhav.madhav.utils.weight_only import is_round_or_flat_trading_item as weight_only

		for name in ("F 75X8", "R 40MM", "R 20MM MS TESTED BR"):
			self.assertTrue(weight_only({"item_group": "TRADING", "item_name": name}), name)
		for group, name in (("TRADING", "A 75X75X6"), ("TRADING", "MC 100X50"), ("TRADING", "RAIL 52"), ("RAW MATERIAL", "F 75X8"),
			("TRADING", None)):
			self.assertFalse(weight_only({"item_group": group, "item_name": name}), name)

	def test_new_item_is_ticked(self):
		from madhav.doc_events.item import tick_round_and_flat

		for name, ticked in (("F 120X10 MS TESTED", 1), ("A 120X120X10 MS TESTED", 0)):
			item = frappe.new_doc("Item")
			item.item_group, item.item_name = "TRADING", name
			tick_round_and_flat(item)
			self.assertEqual(cint(item.sold_by_weight_only), ticked)

	def test_patch_leaves_an_unknown_rule(self):
		from madhav.patches.v1_0 import fb22_weight_only_orders as p

		frappe.db.set_value("Custom Field", p.LENGTH_FIELD, "mandatory_depends_on", "eval:doc.qty > 5")
		self.assertFalse(p.relax_length_rule())
		frappe.db.set_value("Custom Field", p.LENGTH_FIELD, "mandatory_depends_on", p.OLD_RULE)
		self.assertTrue(p.relax_length_rule())
		self.assertEqual(frappe.db.get_value("Custom Field", p.LENGTH_FIELD, "mandatory_depends_on"), p.NEW_RULE)
