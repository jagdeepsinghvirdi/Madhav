# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-234, team feedback 18 (18 Dec 2026), Repack: "when we click suggest batch then it change the uom to
nos from ton in item line. Further it should fetch the cost centre and branch detail from header of voucher
every where."

Suggest Batches added rows by script with no UOM, cost centre or branch; the system default Stock UOM is
"Nos". Now the suggestion carries the item's Stock UOM, and on Save a Stock Entry row without a cost centre
or branch takes the header's, and a row's Stock UOM is its item's."""

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.utils import repack_batches


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def tonne_item():
	return frappe.db.get_value("Item", {"stock_uom": "Tonne", "is_stock_item": 1, "disabled": 0,
		"item_group": "FINISH GOODS"}, "name")


class TestRows(FrappeTestCase):
	def setUp(self):
		self.item = tonne_item()
		if not self.item:
			self.skipTest("no Tonne item")
		self.cc = frappe.db.get_value("Cost Center", {"is_group": 0, "company": "MADHAV UDYOG PRIVATE LIMITED"}, "name",
			order_by="name desc")
		self.branch = frappe.db.get_value("Branch", {}, "name")

	def tearDown(self):
		frappe.db.rollback()

	def entry(self, **row):
		se = frappe.new_doc("Stock Entry")
		se.update({"stock_entry_type": "Repack", "purpose": "Repack", "company": "MADHAV UDYOG PRIVATE LIMITED",
			"cost_center": self.cc, "branch": self.branch})
		se.append("items", dict({"item_code": self.item, "qty": 1, "s_warehouse": "Finished Goods RD - MUPL"}, **row))
		return se

	def test_empty_cost_centre_and_branch_take_the_headers(self):
		se = self.entry()
		se._fill_rows_from_header()
		self.assertEqual((se.items[0].cost_center, se.items[0].branch), (self.cc, self.branch))

	def test_a_rows_own_cost_centre_is_kept(self):
		other = frappe.db.get_value("Cost Center", {"is_group": 0, "name": ["!=", self.cc]}, "name")
		se = self.entry(cost_center=other)
		se._fill_rows_from_header()
		self.assertEqual(se.items[0].cost_center, other)

	def test_nos_from_the_system_default_becomes_the_items_uom(self):
		se = self.entry(stock_uom="Nos", uom="Nos", conversion_factor=1)
		se._fill_rows_from_header()
		self.assertEqual((se.items[0].stock_uom, se.items[0].uom, se.items[0].conversion_factor), ("Tonne", "Tonne", 1))

	def test_suggestion_names_the_stock_uom(self):
		row = frappe.db.sql("""select sle.item_code, sle.warehouse from `tabStock Ledger Entry` sle
			join tabItem i on i.name = sle.item_code and i.stock_uom = 'Tonne' and i.has_batch_no = 1
			where sle.is_cancelled = 0 and sle.qty_after_transaction > 1 order by sle.posting_datetime desc limit 1""")
		if not row:
			self.skipTest("no batch stock")
		res = repack_batches.suggest_repack_batches(row[0][0], row[0][1], qty=0.5)
		self.assertEqual(res.get("stock_uom"), "Tonne")

	def test_the_form_sets_uom_cost_centre_and_branch(self):
		import os

		js = open(os.path.join(frappe.get_app_path("madhav"), "public", "js", "stock_entry.js")).read()
		start = js.index("function open_repack_suggest_dialog")
		block = js[start:js.index("function offer_unreserve_for_repack")]
		for f in ("uom: uom", "stock_uom: uom", "conversion_factor: 1", "cost_center: frm.doc.cost_center",
				"branch: frm.doc.branch"):
			self.assertIn(f, block)
