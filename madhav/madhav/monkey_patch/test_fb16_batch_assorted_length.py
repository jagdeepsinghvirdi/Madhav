# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team item 12 (16 Dec 2026): "FL not fetch in the Batch after the posting of the Finish
work order."

A Finish Work Order posts one Manufacture Stock Entry per row; its finished row carries the
row's Assorted Length (T/L, F/L), and Madhav's create_batch makes the batch from that row.
create_batch copied Length Size, Section Weight and pieces, not Assorted Length, and the
Finish Work Order's own stamp did the same: on the 16 Dec copy 164 of 166 batches made by an
F/L or T/L row have it blank (e.g. PEN-WO-00706 rows 27-30, MUBT-16781..16784).

Real data on the local copy; every test rolls back.
"""

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.doctype.finish_work_order.finish_work_order import stamp_fg_batch

ITEM = "FG002731"  # A ... F/L item made on PEN-WO-00706
WAREHOUSE = "Finished Goods RD - MUPL"
COMPANY = "MADHAV UDYOG PRIVATE LIMITED"


def receipt(assorted_length, length=11, item=ITEM):
	"""A Material Receipt of one new batch, as the team would post it."""
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = "Material Receipt"
	se.company = COMPANY
	se.append(
		"items",
		{
			"item_code": item,
			"t_warehouse": WAREHOUSE,
			"qty": 1,
			"pieces": 5,
			"average_length": length,
			"section_weight": 19.68,
			"assorted_length": assorted_length,
			"basic_rate": 50000,
			"cost_center": "Rolling Division - MUPL",
			"branch": "Rolling Division",
			"required_stock_in_pieces": 1,
		},
	)
	se.insert()
	se.submit()
	batch = frappe.db.sql(
		"""select sbe.batch_no from `tabStock Entry Detail` d
		join `tabSerial and Batch Entry` sbe on sbe.parent = d.serial_and_batch_bundle
		where d.parent = %s""",
		se.name,
	)
	return batch[0][0]


class TestNewBatchTakesAssortedLength(FrappeTestCase):
	def setUp(self):
		if not frappe.db.has_column("Batch", "assorted_length"):
			self.skipTest("Batch has no Assorted Length on this site")
		if not frappe.db.exists("Item", ITEM) or not frappe.db.exists("Warehouse", WAREHOUSE):
			self.skipTest("item or warehouse not on this site")

	def tearDown(self):
		frappe.db.rollback()

	def batch(self, name):
		return frappe.db.get_value(
			"Batch", name, ["assorted_length", "average_length", "section_weight", "pieces"], as_dict=True
		)

	def test_f_l_row_makes_an_f_l_batch(self):
		b = self.batch(receipt("F/L"))
		self.assertEqual(b.assorted_length, "F/L")
		self.assertEqual(b.average_length, 11)
		self.assertEqual(b.section_weight, 19.68)
		self.assertEqual(b.pieces, 5)

	def test_t_l_row_makes_a_t_l_batch(self):
		self.assertEqual(self.batch(receipt("T/L", length=6)).assorted_length, "T/L")

	def test_row_without_assorted_length_leaves_it_blank(self):
		b = self.batch(receipt(None))
		self.assertFalse(b.assorted_length)
		self.assertEqual(b.average_length, 11)

	def test_finish_work_order_batch_is_made_from_its_finished_row(self):
		"""The path a Finish Work Order takes: the batch points at the finished row of its
		Manufacture entry, which carries the row's F/L (PEN-WO-00706 row 30)."""
		batch = frappe.db.get_value(
			"Batch", "MUBT-16784", ["reference_doctype", "reference_detail_no"], as_dict=True
		)
		if not batch or not batch.reference_detail_no:
			self.skipTest("MUBT-16784 not on this site")
		row = frappe.db.get_value(
			"Stock Entry Detail", batch.reference_detail_no, ["is_finished_item", "assorted_length"], as_dict=True
		)
		self.assertEqual((batch.reference_doctype, row.is_finished_item, row.assorted_length), ("Stock Entry", 1, "F/L"))


class TestFinishWorkOrderStamp(FrappeTestCase):
	"""stamp_fg_batch: fills blanks on the finished batch, never overwrites."""

	def setUp(self):
		if not frappe.db.has_column("Batch", "assorted_length"):
			self.skipTest("Batch has no Assorted Length on this site")
		self.batch = frappe.db.get_value(
			"Batch", {"item": ITEM, "reference_doctype": "Stock Entry"}, "name", order_by="creation desc"
		)
		if not self.batch:
			self.skipTest("no batch of the item")

	def tearDown(self):
		frappe.db.rollback()

	def row(self, **kw):
		values = dict(length_size=11, assorted_length="F/L", calculated_section_weight=0, standard_weight=19.68)
		values.update(kw)
		return frappe._dict(values)

	def blank(self):
		frappe.db.set_value(
			"Batch", self.batch, {"assorted_length": "", "average_length": 0, "section_weight": 0}, update_modified=False
		)

	def get(self):
		return frappe.db.get_value(
			"Batch", self.batch, ["assorted_length", "average_length", "section_weight"], as_dict=True
		)

	def test_blank_batch_gets_length_weight_and_f_l(self):
		self.blank()
		stamp_fg_batch(self.batch, self.row())
		b = self.get()
		self.assertEqual((b.assorted_length, b.average_length, b.section_weight), ("F/L", 11, 19.68))

	def test_only_the_missing_f_l_is_filled(self):
		"""The team's case: length and weight already on the batch, F/L missing."""
		frappe.db.set_value(
			"Batch", self.batch, {"assorted_length": "", "average_length": 9.5, "section_weight": 20}, update_modified=False
		)
		self.assertEqual(stamp_fg_batch(self.batch, self.row()), {"assorted_length": "F/L"})
		b = self.get()
		self.assertEqual((b.assorted_length, b.average_length, b.section_weight), ("F/L", 9.5, 20))

	def test_existing_values_are_never_overwritten(self):
		frappe.db.set_value(
			"Batch", self.batch, {"assorted_length": "T/L", "average_length": 9.5, "section_weight": 20}, update_modified=False
		)
		self.assertEqual(stamp_fg_batch(self.batch, self.row()), {})
		self.assertEqual(self.get().assorted_length, "T/L")

	def test_row_without_assorted_length_leaves_it_blank(self):
		self.blank()
		stamp_fg_batch(self.batch, self.row(assorted_length=""))
		self.assertFalse(self.get().assorted_length)
		self.assertEqual(self.get().average_length, 11)

	def test_calculated_section_weight_wins(self):
		self.blank()
		stamp_fg_batch(self.batch, self.row(calculated_section_weight=19.5))
		self.assertEqual(self.get().section_weight, 19.5)
