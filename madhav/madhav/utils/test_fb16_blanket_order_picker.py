# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team item 7 (16 Dec 2026): the Blanket Order drop-down on a Purchase Order (and on the
item rows of Purchase and Sales Orders) shows each order's rate, so the trading team can
tell the orders apart.

The drop-downs call blanket_order_query through Frappe's link search (the JavaScript in
public/js/purchase_order.js and sales_order.js only names the query and its filters).
Blanket Orders are made here and rolled back.
"""

import frappe
from frappe.desk.search import search_link
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, formatdate, today

from madhav.madhav.utils.blanket_order import blanket_order_query, rate_text

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
QUERY = "madhav.madhav.utils.blanket_order.blanket_order_query"


def two_items():
	return frappe.get_all(
		"Item", filters={"disabled": 0, "is_stock_item": 1, "has_variants": 0}, pluck="name", limit=2
	)


def make_bo(bo_type, party, items_rates, submit=True):
	bo = frappe.new_doc("Blanket Order")
	bo.blanket_order_type = bo_type
	if bo_type == "Purchasing":
		bo.supplier = party
	else:
		bo.customer = party
	bo.company = COMPANY
	bo.from_date = today()
	bo.to_date = add_days(today(), 30)
	for item, rate in items_rates:
		bo.append("items", {"item_code": item, "qty": 10, "rate": rate})
	bo.insert()
	if submit:
		bo.submit()
	return bo


def search(filters, txt=""):
	"""What the form's link field asks Frappe for."""
	return {
		r["value"]: r["description"]
		for r in search_link("Blanket Order", txt, query=QUERY, filters=filters, page_length=50)
	}


class TestBlanketOrderPickerShowsRate(FrappeTestCase):
	def setUp(self):
		self.items = two_items()
		self.supplier = frappe.db.get_value("Supplier", {"disabled": 0}, "name")
		self.other_supplier = frappe.db.get_value("Supplier", {"disabled": 0, "name": ["!=", self.supplier]}, "name")
		self.customer = frappe.db.get_value("Customer", {"disabled": 0}, "name")
		if len(self.items) < 2 or not self.supplier or not self.customer:
			self.skipTest("needs two items, a supplier and a customer")

	def tearDown(self):
		frappe.db.rollback()

	def test_purchase_order_header_shows_rate_date_and_supplier(self):
		bo = make_bo("Purchasing", self.supplier, [(self.items[0], 52000)])
		found = search({"blanket_order_type": "Purchasing", "party": self.supplier})
		self.assertIn(bo.name, found)
		self.assertIn("Rate 52,000.00", found[bo.name])
		self.assertIn(formatdate(bo.to_date), found[bo.name])
		self.assertIn(frappe.db.get_value("Supplier", self.supplier, "supplier_name"), found[bo.name])

	def test_two_orders_of_one_supplier_differ_by_rate(self):
		a = make_bo("Purchasing", self.supplier, [(self.items[0], 52000)])
		b = make_bo("Purchasing", self.supplier, [(self.items[0], 51500)])
		found = search({"blanket_order_type": "Purchasing", "party": self.supplier})
		self.assertIn("Rate 52,000.00", found[a.name])
		self.assertIn("Rate 51,500.00", found[b.name])

	def test_item_row_shows_the_rate_of_its_item(self):
		bo = make_bo("Purchasing", self.supplier, [(self.items[0], 52000), (self.items[1], 48000)])
		found = search(
			{"blanket_order_type": "Purchasing", "party": self.supplier, "company": COMPANY, "item": self.items[1]}
		)
		self.assertIn("Rate 48,000.00", found[bo.name])
		self.assertNotIn("52,000.00", found[bo.name])

	def test_item_row_lists_only_orders_with_its_item(self):
		bo = make_bo("Purchasing", self.supplier, [(self.items[0], 52000)])
		found = search(
			{"blanket_order_type": "Purchasing", "party": self.supplier, "company": COMPANY, "item": self.items[1]}
		)
		self.assertNotIn(bo.name, found)

	def test_header_with_several_items_lists_their_rates(self):
		bo = make_bo("Purchasing", self.supplier, [(self.items[0], 52000), (self.items[1], 48000)])
		found = search({"blanket_order_type": "Purchasing", "party": self.supplier})
		self.assertIn(f"{self.items[0]} 52,000.00", found[bo.name])
		self.assertIn(f"{self.items[1]} 48,000.00", found[bo.name])

	def test_drafts_other_suppliers_and_selling_orders_are_left_out(self):
		draft = make_bo("Purchasing", self.supplier, [(self.items[0], 1)], submit=False)
		selling = make_bo("Selling", self.customer, [(self.items[0], 2)])
		found = search({"blanket_order_type": "Purchasing", "party": self.supplier})
		self.assertNotIn(draft.name, found)
		self.assertNotIn(selling.name, found)
		if self.other_supplier:
			mine = make_bo("Purchasing", self.supplier, [(self.items[0], 3)])
			self.assertNotIn(mine.name, search({"blanket_order_type": "Purchasing", "party": self.other_supplier}))

	def test_sales_order_rows_show_rate_and_customer(self):
		bo = make_bo("Selling", self.customer, [(self.items[0], 61000)])
		found = search(
			{"blanket_order_type": "Selling", "party": self.customer, "company": COMPANY, "item": self.items[0]}
		)
		self.assertIn("Rate 61,000.00", found[bo.name])
		self.assertIn(frappe.db.get_value("Customer", self.customer, "customer_name"), found[bo.name])

	def test_typed_text_narrows_by_name(self):
		bo = make_bo("Purchasing", self.supplier, [(self.items[0], 52000)])
		rows = blanket_order_query(
			"Blanket Order", bo.name[-5:], "name", 0, 20, {"blanket_order_type": "Purchasing", "party": self.supplier}
		)
		self.assertEqual([r[0] for r in rows], [bo.name])


class TestRateText(FrappeTestCase):
	def rows(self, *pairs):
		return [frappe._dict(item_code=i, rate=r) for i, r in pairs]

	def test_rate_text(self):
		self.assertEqual(rate_text(self.rows(("A", 52000))), "Rate 52,000.00")
		self.assertEqual(rate_text(self.rows(("A", 1), ("B", 2)), "B"), "Rate 2.00")
		self.assertEqual(rate_text(self.rows(("A", 1), ("B", 2))), "A 1.00; B 2.00")
		self.assertTrue(rate_text(self.rows(("A", 1), ("B", 2), ("C", 3), ("D", 4))).endswith("…"))
		# An item the order does not hold: show the order's rates anyway.
		self.assertEqual(rate_text(self.rows(("A", 52000)), "Z"), "Rate 52,000.00")
