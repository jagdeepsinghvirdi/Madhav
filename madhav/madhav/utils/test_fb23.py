# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 23 (24 Dec 2026). Real data on the local copy; every test rolls back.

MAD-244 sample size of an inspection made by hand; MAD-252 round and flat templates; uploaded stock left
out of the Production Plan; section weight from the item; PO numbers of the chosen party; order lines for
a Material Request; length in the Stock Report. Warehouses of a trading receipt: test_mr_receipt.py;
charges by the Blanket Order's date: test_blanket_receipt.py."""

import json

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.utils.test_mr_receipt import COMPANY, _reset_hooks, make_mr, open_trading_lines, receipt_header
from madhav.madhav.utils.test_mr_receipt import setUpModule, tearDownModule  # noqa: F401  this checkout's hooks


class Case(FrappeTestCase):
	def setUp(self):
		_reset_hooks()
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.db.rollback()


def trading_receipt(rows):
	head = receipt_header()
	pr = frappe.new_doc("Purchase Receipt")
	pr.update({
		"company": COMPANY, "supplier": head.supplier, "naming_series": head.naming_series, "branch": head.branch,
		"cost_center": head.cost_center, "supplier_delivery_note": "FB23-" + frappe.generate_hash(length=8),
	})
	for item_code, qty in rows:
		pr.append("items", {
			"item_code": item_code, "qty": qty, "received_qty": qty, "rate": 50000, "pieces": 10, "average_length": 6,
			"section_weight": 1.234, "warehouse": "Finished Goods - MUPL", "branch": head.branch, "cost_center": head.cost_center,
		})
	return pr


class TestInspectionSampleSize(Case):
	def setUp(self):
		super().setUp()
		self.item = frappe.db.get_value("Item", {"item_group": "TRADING", "disabled": 0, "has_batch_no": 1, "has_variants": 0,
			"weight_per_meter": ["not in", ["", "0"]]})
		frappe.db.set_value("Item", self.item, "inspection_required_before_purchase", 1)
		frappe.clear_document_cache("Item", self.item)
		self.pr = trading_receipt([(self.item, 12.345), (self.item, 3)]).insert()

	def inspection(self, row, **values):
		qi = frappe.new_doc("Quality Inspection")
		qi.update({"inspection_type": "Incoming", "reference_type": "Purchase Receipt", "reference_name": self.pr.name,
			"item_code": self.item, "child_row_reference": row.name if row else None, "sample_size": 0.001,
			"inspected_by": "Administrator", **values})
		return qi

	def test_default_becomes_what_came_in_and_the_receipt_keeps_its_qty(self):
		qi = self.inspection(self.pr.items[0]).insert()
		self.assertEqual((flt(qi.sample_size, 3), flt(qi.accepted_qty, 3)), (12.345, 12.345))
		qi.submit()
		self.assertEqual(flt(frappe.db.get_value("Purchase Receipt Item", self.pr.items[0].name, "qty"), 3), 12.345)

	def test_rejected_qty_is_taken_off(self):
		qi = self.inspection(self.pr.items[0], rejected_qty=2).insert()
		self.assertEqual((flt(qi.sample_size, 3), flt(qi.accepted_qty, 3)), (12.345, 10.345))

	def test_a_typed_sample_size_is_kept(self):
		self.assertEqual(flt(self.inspection(self.pr.items[1], sample_size=1.5).insert().sample_size, 3), 1.5)

	def test_item_on_two_rows_without_the_row_is_not_guessed(self):
		from madhav.doc_events.quality_inspection import reference_row

		self.assertEqual(reference_row("Purchase Receipt", self.pr.name, self.item), {})
		row = reference_row("Purchase Receipt", self.pr.name, self.item, self.pr.items[1].name)
		self.assertEqual((flt(row.sample_size), cint(row.pieces)), (3, 10))
		self.assertEqual(reference_row("Stock Entry", "x"), {})


class TestSectionWeight(Case):
	def test_from_the_item_and_into_the_batch(self):
		item = frappe.get_all("Item", filters={"item_group": "TRADING", "disabled": 0, "has_batch_no": 1, "has_variants": 0,
			"inspection_required_before_purchase": 0, "weight_per_meter": ["not in", ["", "0"]]}, fields=["name", "weight_per_meter"], limit=1)[0]
		pr = trading_receipt([(item.name, 5)]).insert()
		self.assertAlmostEqual(flt(pr.items[0].section_weight), flt(item.weight_per_meter), 3)
		pr.submit()
		pr.reload()
		batch = frappe.db.get_value("Serial and Batch Entry", {"parent": pr.items[0].serial_and_batch_bundle}, "batch_no")
		self.assertAlmostEqual(flt(frappe.db.get_value("Batch", batch, "section_weight")), flt(item.weight_per_meter), 3)

	def test_item_without_one_keeps_the_row(self):
		from madhav.doc_events.purchase_receipt import set_section_weight

		item = frappe.db.get_value("Item", {"item_group": "TRADING", "has_variants": 0})
		frappe.db.set_value("Item", item, "weight_per_meter", "")
		frappe.clear_document_cache("Item", item)
		pr = trading_receipt([(item, 5)])
		set_section_weight(pr)
		self.assertEqual(flt(pr.items[0].section_weight), 1.234)

	def test_client_script_is_off(self):
		self.assertEqual(cint(frappe.db.get_value("Client Script", "Section Weight calculation", "enabled")), 0)


class TestRoundAndFlatTemplates(Case):
	def test_any_variant_whatever_its_name(self):
		from madhav.doc_events.item import tick_round_and_flat

		for template, ticked in (("FS000624", 1), ("FS000812", 1), ("FS000001", 0)):
			item = frappe.new_doc("Item")
			item.update({"item_group": "TRADING", "item_name": "PATTI 50X6", "variant_of": template})
			tick_round_and_flat(item)
			self.assertEqual(cint(item.sold_by_weight_only), ticked, template)

	def test_every_variant_is_ticked(self):
		self.assertEqual(frappe.get_all("Item", filters={"variant_of": ["in", ["FS000624", "FS000812"]], "sold_by_weight_only": 0}), [])


class TestUploadedStockAndTheProductionPlan(Case):
	def line(self):
		rows = frappe.db.sql("""select soi.name, soi.stock_qty, soi.pieces, soi.item_code, soi.parent from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent where so.docstatus = 1 and so.status = 'To Deliver and Bill'
			and soi.is_manufacture = 1 and soi.production_plan_qty = 0 and soi.delivered_qty = 0 and soi.pieces >= 10 and soi.stock_qty >= 2
			and not exists (select 1 from `tabStock Reservation Entry` s where s.voucher_detail_no = soi.name and s.docstatus = 1)
			order by so.creation desc limit 1""", as_dict=True)
		if not rows:
			self.skipTest("no open unplanned line on this copy")
		return rows[0]

	def upload(self, line, qty, pieces, delivered=0):
		item = frappe.get_doc({"doctype": "Stock Upload Item", "parent": "FB23", "parenttype": "Stock Upload", "parentfield": "items",
			"item_code": line.item_code, "sales_order_item": line.name, "reserve_qty": qty, "reserve_pieces": pieces})
		item.db_insert()
		sre = frappe.get_doc({"doctype": "Stock Reservation Entry", "voucher_type": "Sales Order", "voucher_no": line.parent,
			"voucher_detail_no": line.name, "item_code": line.item_code, "reserved_qty": qty, "delivered_qty": delivered, "docstatus": 1,
			"from_voucher_type": "Stock Upload", "from_voucher_no": "FB23", "from_voucher_detail_no": item.name})
		sre.name = "FB23-" + frappe.generate_hash(length=8)
		sre.db_insert()

	def left(self, line):
		from madhav.madhav.override.production_plan import (
			get_remaining_pieces_for_new_production_plan,
			get_remaining_unreserved_stock_qty,
		)

		return (flt(get_remaining_unreserved_stock_qty(line.name), 3),
			cint(get_remaining_pieces_for_new_production_plan(line.name, flt(line.pieces), 0)))

	def test_reserved_upload_is_left_out_in_qty_and_pieces(self):
		line = self.line()
		self.assertEqual(self.left(line), (flt(line.stock_qty, 3), cint(line.pieces)))
		self.upload(line, 0.6, 4)
		self.assertEqual(self.left(line), (flt(line.stock_qty - 0.6, 3), cint(line.pieces) - 4))

	def test_delivered_upload_still_counts_once(self):
		line = self.line()
		self.upload(line, 1, 4, delivered=1)
		frappe.db.set_value("Sales Order Item", line.name, "delivered_qty", 1)
		self.assertEqual(self.left(line)[0], flt(line.stock_qty - 1, 3))

	def test_party_transfer_calls_it_spare(self):
		from madhav.madhav.utils.production_demand import source_type_for

		self.assertEqual([source_type_for(s) for s in ("Stock Upload", "Finish Work Order", "")], ["Spare", "Production", "Other"])


class TestPoNumbersOfTheParty(Case):
	def test_only_the_chosen_parties(self):
		from madhav.madhav.report.po_sheet.po_sheet import po_number_options

		rows = frappe.db.sql("""select customer, po_no from `tabSales Order` where docstatus = 1 and ifnull(po_no, '') != ''
			group by customer order by max(creation) desc limit 2""", as_dict=True)
		first, second = rows
		mine = {r[0] for r in frappe.db.sql("select distinct po_no from `tabSales Order` where customer = %s and docstatus != 2", first.customer)}
		got = {o["value"] for o in po_number_options("", json.dumps([first.customer]))}
		self.assertTrue(got and got <= mine)
		self.assertIn(second.po_no, {o["value"] for o in po_number_options(second.po_no, json.dumps([first.customer, second.customer]))})
		self.assertTrue(len(po_number_options("", "[]")) >= len(got))


class TestOrderLinesForAMaterialRequest(Case):
	def test_lines_match_what_the_mapper_adds(self):
		from madhav.doc_events.material_request import make_material_request, pending_order_lines

		lines = pending_order_lines({"company": COMPANY})
		self.assertGreater(len(lines), 20, "more than the 20 the old picker loaded")
		for order in list(dict.fromkeys(r.sales_order for r in lines))[:15]:
			mine = {r.name: r for r in lines if r.sales_order == order}
			mr = make_material_request(order, None, json.dumps({"filtered_children": []}))
			self.assertEqual({d.sales_order_item for d in mr.get("items")}, set(mine), order)
			for d in mr.get("items"):
				self.assertAlmostEqual(flt(d.qty), mine[d.sales_order_item].pending_qty, 2)
				self.assertAlmostEqual(flt(d.pieces), flt(mine[d.sales_order_item].pending_pieces), 1)

	def test_filters_exclude_and_requested_lines(self):
		from madhav.doc_events.material_request import pending_order_lines

		line = open_trading_lines(0)[0]
		names = lambda **k: [r.name for r in pending_order_lines({"company": COMPANY, "sales_order": line.sales_order}, **k)]
		self.assertIn(line.line, names())
		self.assertNotIn(line.line, names(exclude_rows=json.dumps([line.line])))
		make_mr(line)
		self.assertNotIn(line.line, names())
		self.assertEqual(pending_order_lines({"company": COMPANY, "sales_order": line.sales_order, "delivery_date": "2000-01-01"}), [])


class TestStockReportLength(Case):
	def test_three_decimals(self):
		from madhav.madhav.report.stock_report_sales import stock_report_sales as report

		column = next(c for c in report.get_columns({}) if c.get("fieldname") == "length")
		self.assertEqual(column["precision"], 3)
		batch = frappe.db.sql("""select b.name from `tabBatch` b where b.batch_qty > 0.01 and
			abs(b.average_length * 100 - round(b.average_length * 100)) > 0.05 limit 1""")
		if not batch:
			self.skipTest("no batch in stock with a third decimal")
		rows = report.execute(frappe._dict(show_batch_no=1))[1]
		self.assertTrue(any(abs(flt(r.get("length")) * 100 - round(flt(r.get("length")) * 100)) > 0.05 for r in rows))
