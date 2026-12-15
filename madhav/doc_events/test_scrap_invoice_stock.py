# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team answer D2 (sheet 8, 5 Dec 2026): scrap invoices take the scrap out of stock.

37 Rolling scrap invoices since June (billing2@, 372 t) had no Update Stock and no Delivery
Note, so Scrap RD kept the weight. The rule ticks Update Stock and fills the unit's scrap
warehouse; returns and rows from a Delivery Note are left alone; scrap can't share an invoice
with other items that would then leave stock too.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.model.workflow import apply_workflow, get_transitions
from frappe.utils import flt, nowdate

from madhav.doc_events.sales_invoice import scrap_takes_stock, scrap_warehouse_for

SCRAP = "SC000002"  # FG CUTTING SCRAP
RD = "Rolling Division - MUPL"
U3 = "Unit 3 - MUPL"


def _approve(doc):
	"""Walk the live invoice workflow to Approved (Punjab: Approve; others: Send For Review, Review, Approve)."""
	for _ in range(4):
		if doc.docstatus == 1:
			return doc
		actions = [t.action for t in get_transitions(doc)]
		action = next((a for a in ("Approve", "Review", "Send For Review") if a in actions), None)
		if not action:
			raise AssertionError(f"no workflow action from {doc.workflow_state}: {actions}")
		doc = apply_workflow(doc, action)
	return doc


def _si(items, cost_center=RD, **kw):
	doc = frappe.new_doc("Sales Invoice")
	doc.update({"company": "MADHAV UDYOG PRIVATE LIMITED", "cost_center": cost_center, "update_stock": 0, **kw})
	for it in items:
		doc.append("items", {"qty": 1, "rate": 30000, **it})
	return doc


class TestScrapInvoiceStock(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Item", SCRAP) or not frappe.db.exists("Warehouse", "Scrap RD - MUPL"):
			self.skipTest("scrap item / warehouse not on this site")
		self.fg = frappe.db.get_value("Item", {"item_group": ["not in", ["SCRAP"]], "name": ["like", "FG%"], "disabled": 0}, "name")

	def test_unit_scrap_warehouse(self):
		self.assertEqual(scrap_warehouse_for(RD), "Scrap RD - MUPL")
		self.assertEqual(scrap_warehouse_for(U3), "Scrap U3 - MUPL")
		self.assertIsNone(scrap_warehouse_for(None))

	def test_scrap_invoice_takes_stock_from_rolling_scrap(self):
		doc = _si([{"item_code": SCRAP}])
		scrap_takes_stock(doc)
		self.assertEqual(doc.update_stock, 1)
		self.assertEqual(doc.items[0].warehouse, "Scrap RD - MUPL")

	def test_unit_3_scrap_warehouse(self):
		doc = _si([{"item_code": SCRAP}], cost_center=U3)
		scrap_takes_stock(doc)
		self.assertEqual(doc.items[0].warehouse, "Scrap U3 - MUPL")

	def test_cost_center_from_the_row(self):
		doc = _si([{"item_code": SCRAP, "cost_center": U3}], cost_center=None)
		scrap_takes_stock(doc)
		self.assertEqual(doc.items[0].warehouse, "Scrap U3 - MUPL")

	def test_typed_warehouse_is_kept(self):
		doc = _si([{"item_code": SCRAP, "warehouse": "Scrap U3 - MUPL"}])
		scrap_takes_stock(doc)
		self.assertEqual(doc.items[0].warehouse, "Scrap U3 - MUPL")
		self.assertEqual(doc.update_stock, 1)

	def test_return_is_left_alone(self):
		doc = _si([{"item_code": SCRAP, "qty": -1}], is_return=1)
		scrap_takes_stock(doc)
		self.assertEqual(doc.update_stock, 0)

	def test_row_from_delivery_note_is_left_alone(self):
		doc = _si([{"item_code": SCRAP, "delivery_note": "DN-X", "dn_detail": "x"}])
		scrap_takes_stock(doc)
		self.assertEqual(doc.update_stock, 0)

	def test_other_items_are_left_alone(self):
		doc = _si([{"item_code": self.fg}])
		scrap_takes_stock(doc)
		self.assertEqual(doc.update_stock, 0)

	def test_scrap_with_other_items_is_refused(self):
		doc = _si([{"item_code": SCRAP}, {"item_code": self.fg}])
		with self.assertRaises(frappe.ValidationError) as ctx:
			scrap_takes_stock(doc)
		self.assertIn("own invoice", str(ctx.exception))

	def test_real_scrap_invoice_now_leaves_stock(self):
		"""A copy of the latest Rolling scrap invoice made without Update Stock, as billing typed it."""
		src = frappe.db.sql(
			"""select si.name from `tabSales Invoice` si join `tabSales Invoice Item` sii on sii.parent = si.name
			join tabItem i on i.name = sii.item_code
			where si.docstatus = 1 and si.is_return = 0 and si.update_stock = 0 and i.item_group = 'SCRAP'
			and ifnull(sii.delivery_note, '') = '' order by si.posting_date desc limit 1"""
		)
		if not src:
			self.skipTest("no scrap invoice without Update Stock")
		doc = frappe.copy_doc(frappe.get_doc("Sales Invoice", src[0][0]))
		doc.posting_date = nowdate()
		doc.set_posting_time = 0
		doc.due_date = nowdate()
		doc.payment_schedule = []
		doc.update_stock = 0
		doc.set_warehouse = None
		for d in doc.items:
			d.warehouse = None
		qty = sum(flt(d.stock_qty) or flt(d.qty) for d in doc.items)
		before = flt(frappe.db.get_value("Bin", {"item_code": doc.items[0].item_code, "warehouse": "Scrap RD - MUPL"}, "actual_qty"))
		doc.docstatus = 0  # copy_doc keeps docstatus in test mode
		doc.workflow_state = None
		doc.insert()
		doc = _approve(doc)  # through the invoice workflow, as users do
		self.assertEqual(doc.update_stock, 1)
		out = frappe.db.sql(
			"""select warehouse, sum(actual_qty) from `tabStock Ledger Entry`
			where voucher_type = 'Sales Invoice' and voucher_no = %s and is_cancelled = 0 group by warehouse""",
			doc.name,
		)
		self.assertEqual([r[0] for r in out], ["Scrap RD - MUPL"])
		self.assertAlmostEqual(flt(out[0][1]), -qty, places=3)
		after = flt(frappe.db.get_value("Bin", {"item_code": doc.items[0].item_code, "warehouse": "Scrap RD - MUPL"}, "actual_qty"))
		self.assertAlmostEqual(before - after, qty, places=3)
		frappe.db.rollback()


class TestByProductInvoiceStock(FrappeTestCase):
	"""Team feedback 14 (15 Dec 2026): by-products (item group BY PRODUCT) are sold like scrap.
	48 Melting Scrap (SC000006) invoices since October had no Update Stock and no Delivery Note;
	from "Delivery Note first" they would all be refused."""

	MELTING = "SC000006"  # Melting Scrap, BY PRODUCT, sold by Rolling Division
	ZINC_ASH = "SC000004"  # Zinc Ash, BY PRODUCT, sold by Unit 3

	def setUp(self):
		for item in (self.MELTING, self.ZINC_ASH):
			if frappe.db.get_value("Item", item, "item_group") != "BY PRODUCT":
				self.skipTest("by-product items not on this site")

	def test_melting_scrap_invoice_takes_stock_from_rolling_scrap(self):
		doc = _si([{"item_code": self.MELTING}])
		scrap_takes_stock(doc)
		self.assertEqual(doc.update_stock, 1)
		self.assertEqual(doc.items[0].warehouse, "Scrap RD - MUPL")

	def test_zinc_ash_invoice_takes_stock_from_unit3_scrap(self):
		doc = _si([{"item_code": self.ZINC_ASH}], cost_center=U3)
		scrap_takes_stock(doc)
		self.assertEqual(doc.update_stock, 1)
		self.assertEqual(doc.items[0].warehouse, "Scrap U3 - MUPL")

	def test_by_product_with_a_finished_good_is_refused(self):
		fg = frappe.db.get_value("Item", {"item_group": ["not in", ["SCRAP", "BY PRODUCT"]], "name": ["like", "FG%"], "disabled": 0}, "name")
		doc = _si([{"item_code": self.MELTING}, {"item_code": fg}])
		with self.assertRaises(frappe.ValidationError):
			scrap_takes_stock(doc)

	def test_melting_scrap_passes_delivery_note_first(self):
		from madhav.doc_events import sales_invoice as si_rules

		doc = _si([{"item_code": self.MELTING}], posting_date="2099-01-01", set_posting_time=1)
		scrap_takes_stock(doc)  # before_validate, as on Save
		original = si_rules.delivery_note_first_from
		si_rules.delivery_note_first_from = lambda: frappe.utils.getdate("2026-12-21")
		try:
			self.assertEqual(si_rules.rows_without_delivery_note(doc), [])
		finally:
			si_rules.delivery_note_first_from = original
