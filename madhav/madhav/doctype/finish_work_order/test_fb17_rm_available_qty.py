# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-235 (team 17 Dec 2026): "we want the column of available quantity of Raw material once we
select the RM item to be consumed so as to see whether enough raw material is available".

Each Raw Materials row shows the item's free stock in its Source Warehouse (Available in
Warehouse) as soon as the item and warehouse are there, before a batch is picked.
"""

import json
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.doctype.finish_work_order import finish_work_order as fwo_module

WH = "Raw Material RD - MUPL"


def _batch(name, qty, supplier=None):
	return frappe._dict(batch_no=name, qty=qty, batch_date="2026-06-01", creation="2026-06-01 10:00:00",
		average_length=6.0, section_weight=125.0, supplier=supplier, supplier_name=supplier)


class TestAvailableQty(FrappeTestCase):
	def setUp(self):
		self.stock = {}
		self.asked = []

	def _patched(self, batch_items=("RM-B1",), bins=None):
		def oldest(item, wh, supplier=None):
			self.asked.append((item, wh, supplier))
			return [b for b in self.stock.get((item, wh), []) if not supplier or b.supplier == supplier]

		real_cached = frappe.get_cached_value

		def cached(doctype, name, field, *a, **k):
			if doctype == "Item" and field == "has_batch_no":
				return 1 if name in batch_items else 0
			return real_cached(doctype, name, field, *a, **k)

		real_get_value = frappe.db.get_value

		def get_value(doctype, filters=None, *a, **k):
			if doctype == "Bin" and bins is not None:
				b = bins.get((filters["item_code"], filters["warehouse"]))
				return frappe._dict(b) if b else None
			return real_get_value(doctype, filters, *a, **k)

		return (
			patch.object(fwo_module, "oldest_free_batches", side_effect=oldest),
			patch.object(fwo_module.frappe, "get_cached_value", side_effect=cached),
			patch.object(fwo_module.frappe.db, "get_value", side_effect=get_value),
		)

	def _run(self, fn, **kw):
		a, b, c = self._patched(**kw)
		with a, b, c:
			return fn()

	def test_batch_item_adds_up_its_free_batches(self):
		self.stock[("RM-B1", WH)] = [_batch("B-1", 7.5), _batch("B-2", 20.896)]
		self.assertEqual(self._run(lambda: fwo_module.get_rm_available_qty("RM-B1", WH)), 28.396)

	def test_supplier_limits_to_its_batches(self):
		self.stock[("RM-B1", WH)] = [_batch("B-1", 7.5, "SUP-A"), _batch("B-2", 20.0, "SUP-B")]
		self.assertEqual(self._run(lambda: fwo_module.get_rm_available_qty("RM-B1", WH, "SUP-A")), 7.5)
		self.assertEqual(self.asked[-1], ("RM-B1", WH, "SUP-A"))

	def test_no_stock_is_zero(self):
		self.assertEqual(self._run(lambda: fwo_module.get_rm_available_qty("RM-B1", WH)), 0)

	def test_item_without_batches_uses_the_bin_less_reserved(self):
		bins = {("RM-N1", WH): {"actual_qty": 12.0, "reserved_stock": 2.5}}
		self.assertEqual(self._run(lambda: fwo_module.get_rm_available_qty("RM-N1", WH), bins=bins), 9.5)
		self.assertEqual(self._run(lambda: fwo_module.get_rm_available_qty("RM-N2", WH), bins=bins), 0)
		bins = {("RM-N1", WH): {"actual_qty": 1.0, "reserved_stock": 2.5}}
		self.assertEqual(self._run(lambda: fwo_module.get_rm_available_qty("RM-N1", WH), bins=bins), 0)

	def test_missing_item_or_warehouse(self):
		self.assertEqual(fwo_module.get_rm_available_qty(None, WH), 0)
		self.assertEqual(fwo_module.get_rm_available_qty("RM-B1", None), 0)

	def _doc(self, *rows):
		doc = frappe.new_doc("Finish Work Order")
		for r in rows:
			doc.append("raw_materials", dict({"source_warehouse": WH, "item_code": "RM-B1", "item_name": "Billet"}, **r))
		doc.flags.fwo_save_errors = []
		doc.flags.fwo_collect_errors = True
		return doc

	def test_rows_filled_before_a_batch_is_picked(self):
		"""Their PEN-WO-00730: RM000067 in Raw Material RD, Batch No and Qty empty."""
		self.stock[("RM-B1", WH)] = [_batch("B-1", 7.5), _batch("B-2", 20.896)]
		doc = self._doc({}, {"source_warehouse": None}, {"item_code": None})
		self._run(doc.set_rm_available_qty)
		self.assertEqual([flt(r.item_available_qty, 3) for r in doc.raw_materials], [28.396, 0, 0])
		self.assertIsNone(doc.raw_materials[0].batch_no)

	def test_one_lookup_per_item_and_warehouse(self):
		self.stock[("RM-B1", WH)] = [_batch("B-1", 7.5)]
		doc = self._doc({}, {"qty": 1})
		self._run(doc.set_rm_available_qty)
		self.assertEqual(self.asked, [("RM-B1", WH, None)])
		self.assertEqual([r.item_available_qty for r in doc.raw_materials], [7.5, 7.5])

	def test_split_rows_after_the_batch_fill_show_it_too(self):
		self.stock[("RM-B1", WH)] = [_batch("B-1", 3.0), _batch("B-2", 5.0)]
		doc = self._doc({"qty": 6.0})

		def both():
			doc.fill_raw_material_batches()
			doc.set_rm_available_qty()

		self._run(both)
		self.assertEqual([(r.batch_no, r.qty, r.available_qty, r.item_available_qty) for r in doc.raw_materials],
			[("B-1", 3.0, 3.0, 8.0), ("B-2", 3.0, 5.0, 8.0)])

	def test_validate_fills_it_on_save_and_on_the_fetch_auto_save(self):
		self.stock[("RM-B1", WH)] = [_batch("B-1", 7.5)]
		calls = []
		with patch.object(fwo_module.FinishWorkOrder, "set_rm_available_qty", autospec=True,
			side_effect=lambda d: calls.append(d.flags.get("fwo_silent_autosave"))):
			doc = self._doc({})
			doc.flags.fwo_silent_autosave = True
			doc.validate()
		self.assertEqual(calls, [True])

	def test_cancelled_document_left_alone(self):
		doc = self._doc({})
		doc.docstatus = 2
		doc.raw_materials[0].item_available_qty = 4.0
		with patch.object(fwo_module, "get_rm_available_qty") as get:
			doc.set_rm_available_qty()
		get.assert_not_called()
		self.assertEqual(doc.raw_materials[0].item_available_qty, 4.0)

	def test_browser_call_needs_read_permission(self):
		with patch.object(fwo_module.frappe, "has_permission", side_effect=frappe.PermissionError):
			self.assertRaises(frappe.PermissionError, fwo_module.rm_available_qty, "RM-B1", WH)


class TestFieldAndColumn(FrappeTestCase):
	def test_field_is_a_read_only_grid_column_after_qty(self):
		path = os.path.join(os.path.dirname(fwo_module.__file__), "..", "raw_material_items", "raw_material_items.json")
		meta = json.load(open(path))
		fields = {f["fieldname"]: f for f in meta["fields"]}
		f = fields["item_available_qty"]
		self.assertEqual((f["fieldtype"], f["read_only"], f["in_list_view"], f["no_copy"]), ("Float", 1, 1, 1))
		order = meta["field_order"]
		self.assertEqual(order.index("item_available_qty"), order.index("qty") + 1)
		# the default grid keeps its columns (10 widths): warehouse, item, batch, qty, the two
		# available columns, length
		width = 0
		shown = []
		for name in order:
			d = fields[name]
			if not d.get("in_list_view") or d["fieldtype"] in ("Section Break", "Column Break"):
				continue
			width += d.get("columns") or 2
			if width > 10:
				break
			shown.append(name)
		self.assertEqual(shown, ["source_warehouse", "item_code", "batch_no", "qty", "item_available_qty", "available_qty", "length"])

	def test_js_fills_it_on_item_warehouse_and_supplier(self):
		js = open(os.path.join(os.path.dirname(fwo_module.__file__), "finish_work_order.js")).read()
		block = js[js.index("frappe.ui.form.on('Raw Material Items'"):js.index("batch_no(frm, cdt, cdn)")]
		self.assertEqual(block.count("fetch_rm_available_qty(frm, cdt, cdn)"), 3)
		self.assertIn("finish_work_order.rm_available_qty", js)
		self.assertIn("keep_rm_available_column(frm)", js)


class TestOnLocalData(FrappeTestCase):
	"""RM000067 (their item) in Raw Material RD - MUPL on the local production copy."""

	def test_matches_the_ledger(self):
		item = "RM000067"
		if not frappe.db.exists("Item", item):
			self.skipTest("needs production data")
		got = fwo_module.get_rm_available_qty(item, WH)
		# independent: ledger stock of its enabled batches, less open reservations
		ledger = frappe.db.sql(
			"""select sum(t.qty) from (
				select sbe.batch_no, sum(sign(sle.actual_qty) * abs(sbe.qty)) qty
				from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				join `tabBatch` b on b.name = sbe.batch_no and ifnull(b.disabled, 0) = 0
				where sle.item_code = %(i)s and sle.warehouse = %(w)s and sle.is_cancelled = 0
				group by sbe.batch_no having sum(sign(sle.actual_qty) * abs(sbe.qty)) > 0.0005) t""",
			{"i": item, "w": WH},
		)[0][0]
		reserved = frappe.db.sql(
			"""select sum(reserved_qty - delivered_qty) from `tabStock Reservation Entry`
			where item_code = %s and warehouse = %s and docstatus = 1 and status not in ('Delivered', 'Cancelled')""",
			(item, WH),
		)[0][0]
		self.assertAlmostEqual(got, max(flt(ledger) - flt(reserved), 0), places=3)
		bin_qty = flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": WH}, "actual_qty"))
		if not flt(reserved):
			self.assertAlmostEqual(got, bin_qty, places=3)

	def test_real_form_row_before_a_batch(self):
		item = "RM000067"
		if not frappe.db.exists("Item", item):
			self.skipTest("needs production data")
		doc = frappe.new_doc("Finish Work Order")
		doc.company = "MADHAV UDYOG PRIVATE LIMITED"
		doc.append("raw_materials", {"source_warehouse": WH, "item_code": item})
		doc.flags.fwo_silent_autosave = True
		doc.validate()
		self.assertAlmostEqual(doc.raw_materials[0].item_available_qty, fwo_module.get_rm_available_qty(item, WH), places=3)
		self.assertFalse(doc.raw_materials[0].batch_no)
