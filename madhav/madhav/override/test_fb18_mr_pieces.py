# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-243, team feedback 18 (18 Dec 2026): pieces on the next Purchase Order from a Material Request.

"the system accurately fetches the remaining quantity in tonnage, but the pieces (PCS) field still pulls the
total original quantity instead of the remaining balance" (demo RDMROS26-00003: FS000250 30 t / 350 pcs,
RDPOOS26-00191 10 t / 110 pcs submitted, the next order took 20 t but 350 pcs instead of 240).

Real Material Requests of the local production copy; every test rolls back.
"""

import frappe
from frappe.utils import cint, flt

from erpnext.stock.doctype.material_request.material_request import make_purchase_order as erpnext_make_po
from madhav.madhav.override import material_request as override
from madhav.madhav.override.test_fb17_mr_to_po import Base, setUpModule, tearDownModule  # noqa: F401


class TestPieces(Base):
	def setUp(self):
		super().setUp()
		self.first, self.second = list(self.rows)[:2]
		frappe.db.set_value("Material Request Item", self.first, "pieces", 350)

	def pieces(self, target_doc=None):
		return {d.material_request_item: cint(d.get("pieces"))
			for d in override.make_purchase_order(self.mr, target_doc).items}

	def order_with(self, qty, pieces, submit=False):
		po = self.draft({self.first: qty})
		frappe.db.set_value("Purchase Order Item", po.items[0].name, "pieces", pieces)
		if submit:  # as the team's RDPOOS26-00191
			frappe.db.sql("update `tabPurchase Order` set docstatus = 1 where name = %s", po.name)
			frappe.db.sql("update `tabPurchase Order Item` set docstatus = 1 where parent = %s", po.name)
			frappe.db.set_value("Material Request Item", self.first, "ordered_qty", qty)
		return po

	def test_submitted_order_pieces_left_out(self):
		self.order_with(1, 110, submit=True)
		# ERPNext alone: all 350 again (the team's report)
		self.assertEqual(cint(next(d for d in erpnext_make_po(self.mr).items
			if d.material_request_item == self.first).get("pieces")), 350)
		self.assertEqual(self.pieces()[self.first], 240)

	def test_draft_order_pieces_left_out(self):
		self.order_with(1, 110)
		self.assertEqual(self.pieces()[self.first], 240)

	def test_never_below_zero(self):
		self.order_with(1, 400)
		self.assertEqual(self.pieces()[self.first], 0)

	def test_rows_without_pieces_as_before(self):
		frappe.db.set_value("Material Request Item", self.second, "pieces", 0)
		self.order_with(1, 110)
		self.assertEqual(self.pieces()[self.second], 0)

	def test_get_items_into_an_order_that_already_has_part(self):
		po = self.order_with(1, 100)
		po = frappe.get_doc("Purchase Order", po.name)
		got = override.make_purchase_order(self.mr, frappe.as_json(po.as_dict()))
		rows = sorted(cint(d.get("pieces")) for d in got.items if d.material_request_item == self.first)
		self.assertEqual(rows, [100, 250])  # its own 100 counted once, 250 left
