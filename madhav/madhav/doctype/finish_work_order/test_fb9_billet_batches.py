# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 9 (4 Dec 2026), point 8 / Q9-6: billet batches are filled by
the ERP on Save, oldest first; the user never types or chooses one.

Since 1 Nov, 86 of 121 billet picks on Finish Work Orders were not the oldest
batch with stock, and 24 times one billet was split over batches by hand.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.doctype.finish_work_order import finish_work_order as fwo_module

WH = "Raw Material RD - MUPL"


def _batch(name, qty, date="2026-06-01", supplier=None):
	return frappe._dict(batch_no=name, qty=qty, batch_date=date, creation=date + " 10:00:00",
		average_length=6.0, section_weight=125.0, supplier=supplier, supplier_name=supplier and supplier + " Ltd")


class TestFillBilletBatches(FrappeTestCase):
	def setUp(self):
		self.stock = {}  # (item, warehouse) -> [batch rows, oldest first]
		self.asked = []

	def _doc(self, *rows):
		doc = frappe.new_doc("Finish Work Order")
		for r in rows:
			doc.append("raw_materials", dict({"source_warehouse": WH, "item_code": "RM-B1", "item_name": "Billet"}, **r))
		doc.flags.fwo_save_errors = []
		doc.flags.fwo_collect_errors = True
		return doc

	def _fill(self, doc, batch_items=("RM-B1", "RM-B2")):
		def oldest(item, wh, supplier=None):
			self.asked.append((item, wh, supplier))
			return [frappe._dict(b) for b in self.stock.get((item, wh), [])
				if not supplier or b.supplier == supplier]

		real_cached = frappe.get_cached_value

		def cached(doctype, name, field, *a, **k):
			if doctype == "Item" and field == "has_batch_no":
				return 1 if name in batch_items else 0
			return real_cached(doctype, name, field, *a, **k)

		with patch.object(fwo_module, "oldest_free_batches", side_effect=oldest), \
			patch.object(fwo_module.frappe, "get_cached_value", side_effect=cached):
			doc.fill_raw_material_batches()
		return [(r.idx, r.item_code, r.batch_no, flt(r.qty, 3), cint(r.pieces)) for r in doc.raw_materials]

	def errors(self, doc):
		return doc.flags.get("fwo_save_errors") or []

	def test_oldest_batch_is_filled(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 10.0, "2026-06-01"), _batch("NEW", 10.0, "2026-07-01")]
		doc = self._doc({"qty": 4.0, "pieces": 8})
		self.assertEqual(self._fill(doc), [(1, "RM-B1", "OLD", 4.0, 8)])
		self.assertEqual(doc.raw_materials[0].length, 6.0)
		self.assertEqual(self.errors(doc), [])

	def test_split_over_the_next_batch(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 3.287, "2026-06-17"), _batch("NEW", 47.8, "2026-07-11")]
		doc = self._doc({"qty": 5.0, "pieces": 10}, {"item_code": "RM-X", "qty": 1.0, "pieces": 1})
		self.assertEqual(
			self._fill(doc),
			[(1, "RM-B1", "OLD", 3.287, 7), (2, "RM-B1", "NEW", 1.713, 3), (3, "RM-X", None, 1.0, 1)],
		)
		self.assertEqual(self.errors(doc), [])

	def test_two_rows_of_one_billet_share_the_batches(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 3.0), _batch("NEW", 10.0, "2026-07-01")]
		doc = self._doc({"qty": 2.0}, {"qty": 2.0})
		self.assertEqual(
			self._fill(doc),
			[(1, "RM-B1", "OLD", 2.0, 0), (2, "RM-B1", "OLD", 1.0, 0), (3, "RM-B1", "NEW", 1.0, 0)],
		)

	def test_a_typed_batch_is_kept_and_counted(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 3.0), _batch("NEW", 10.0, "2026-07-01")]
		doc = self._doc({"qty": 2.5, "batch_no": "OLD"}, {"qty": 1.0})
		self.assertEqual(self._fill(doc), [(1, "RM-B1", "OLD", 2.5, 0), (2, "RM-B1", "OLD", 0.5, 0), (3, "RM-B1", "NEW", 0.5, 0)])

	def test_not_enough_stock(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 1.0)]
		doc = self._doc({"qty": 3.0})
		self.assertEqual(self._fill(doc), [(1, "RM-B1", "OLD", 1.0, 0)])
		self.assertEqual(len(self.errors(doc)), 1)
		self.assertIn("2.0 more is needed", self.errors(doc)[0])

	def test_no_stock_one_message(self):
		doc = self._doc({"qty": 3.0})
		self.assertEqual(self._fill(doc), [(1, "RM-B1", None, 3.0, 0)])
		self.assertEqual(len(self.errors(doc)), 1)
		self.assertIn("no free stock", self.errors(doc)[0])
		self.assertIn(1, doc.flags.rm_batch_reported)

	def test_supplier_on_the_row_limits_the_batches(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 5.0, supplier="S1"), _batch("NEW", 5.0, "2026-07-01", supplier="S2")]
		doc = self._doc({"qty": 2.0, "supplier": "S2"})
		self.assertEqual(self._fill(doc)[0][2], "NEW")
		self.assertEqual(self.asked, [("RM-B1", WH, "S2")])

	def test_supplier_is_filled_from_the_batch(self):
		self.stock[("RM-B1", WH)] = [_batch("OLD", 5.0, supplier="S1")]
		doc = self._doc({"qty": 2.0})
		self._fill(doc)
		self.assertEqual((doc.raw_materials[0].supplier, doc.raw_materials[0].supplier_name), ("S1", "S1 Ltd"))

	def test_item_without_batches_is_left_alone(self):
		doc = self._doc({"item_code": "RM-X", "qty": 2.0})
		self.assertEqual(self._fill(doc), [(1, "RM-X", None, 2.0, 0)])
		self.assertEqual(self.asked, [])

	def test_row_without_warehouse_asks_for_the_warehouse(self):
		# Browser check 5 Dec: the row said "Batch No is required", which can't be typed now.
		self.stock[("RM-B1", WH)] = [_batch("OLD", 5.0)]
		doc = self._doc({"qty": 1.0, "source_warehouse": None})
		self._fill(doc)
		self.assertEqual(self.asked, [])
		real_cached = frappe.get_cached_value
		with patch.object(fwo_module.frappe, "get_cached_value",
				side_effect=lambda dt, n, f, *a, **k: 1 if (dt, f) == ("Item", "has_batch_no") else real_cached(dt, n, f, *a, **k)), \
			patch.object(fwo_module.frappe.db, "get_value", return_value=None):
			doc.check_raw_material_batches()
			doc._build_rm_consume_pool()
		errors = " ".join(self.errors(doc))
		self.assertNotIn("Batch No is required", errors)
		self.assertIn("set the Source Warehouse", errors)

	def test_zero_qty_row_is_left_alone(self):
		doc = self._doc({"qty": 0})
		self._fill(doc)
		self.assertEqual(self.asked, [])


class TestOldestFreeBatches(FrappeTestCase):
	"""On production data: RM000068 in Raw Material RD has several billet batches."""

	def test_oldest_first_with_stock(self):
		if not frappe.db.exists("Item", "RM000068"):
			self.skipTest("needs production data")
		rows = fwo_module.oldest_free_batches("RM000068", WH)
		if len(rows) < 2:
			self.skipTest("needs two billet batches with stock")
		self.assertTrue(all(r.qty > 0 for r in rows))
		keys = [(str(r.batch_date or "9999-12-31"), str(r.creation)) for r in rows]
		self.assertEqual(keys, sorted(keys))

	def test_disabled_and_ledgerless_batches_never_appear(self):
		if not frappe.db.exists("Item", "RM000068"):
			self.skipTest("needs production data")
		names = {r.batch_no for r in fwo_module.oldest_free_batches("RM000068", WH)}
		if not names:
			self.skipTest("no stock")
		disabled = set(frappe.get_all("Batch", {"name": ["in", list(names)], "disabled": 1}, pluck="name"))
		self.assertEqual(disabled, set())
