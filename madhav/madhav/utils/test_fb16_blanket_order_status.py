# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team item 8 (16 Dec 2026): "There is no option to close or hold a submitted Blanket
Order (only Create and Cancel are available)."

A submitted Blanket Order can be put On Hold or Closed and re-opened (Status menu on the
form; set_blanket_order_status), with who and when in its version history. While On Hold
or Closed it is not offered in the Blanket Order drop-downs or in Get Items From, no order
can be made from it, and a Purchase or Sales Order naming it is refused on Save / Submit.

Needs the custom field Blanket Order.madhav_status (patch blanket_order_status). Orders are
made on the local copy's real suppliers, customers and items and rolled back.
"""

import json

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from madhav.doc_events.purchase_order import get_blanket_order_items, make_purchase_order_from_blanket
from madhav.madhav.override.blanket_order import make_order
from madhav.madhav.utils.blanket_order import (
	blanket_order_query,
	set_blanket_order_status,
	validate_order_blanket_orders,
)

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
ADDRESS = "MADHAV UDYOG PRIVATE LIMITED - Rolling Division"
BRANCH = "Rolling Division"
COST_CENTER = "Rolling Division - MUPL"


def setUpModule():
	# The new validate hooks of Purchase / Sales Order, not the site's cached hooks.
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def purchase_source():
	return frappe.db.sql(
		"""select po.supplier, poi.item_code, poi.warehouse from `tabPurchase Order` po
		join `tabPurchase Order Item` poi on poi.parent = po.name
		where po.docstatus = 1 and po.naming_series = 'RDPORM.YY.-.#####' and poi.warehouse is not null
		order by po.creation desc limit 1""",
		as_dict=True,
	)


def sales_source():
	return frappe.db.sql(
		"""select so.customer, soi.item_code, soi.warehouse, so.naming_series from `tabSales Order` so
		join `tabSales Order Item` soi on soi.parent = so.name
		where so.docstatus = 1 and soi.warehouse is not null order by so.creation desc limit 1""",
		as_dict=True,
	)


def make_bo(bo_type, party, item, rate=50000):
	bo = frappe.get_doc(
		{
			"doctype": "Blanket Order",
			"blanket_order_type": bo_type,
			"supplier" if bo_type == "Purchasing" else "customer": party,
			"company": COMPANY,
			"from_date": today(),
			"to_date": add_days(today(), 30),
			"items": [{"item_code": item, "qty": 10, "rate": rate}],
		}
	).insert()
	bo.submit()
	return bo


def fill_po(po, warehouse):
	"""What the RD series needs (site server script) and what the form fills in."""
	po.naming_series = "RDPORM.YY.-.#####"
	po.shipping_address = ADDRESS
	po.billing_address = ADDRESS
	po.branch = BRANCH
	po.cost_center = COST_CENTER
	po.schedule_date = add_days(today(), 5)
	for row in po.items:
		row.warehouse = warehouse
		row.branch = BRANCH
		row.cost_center = COST_CENTER
		row.schedule_date = add_days(today(), 5)
	return po


def make_so_from(bo, src):
	frappe.flags.args = frappe._dict(doctype="Sales Order")
	so = make_order(bo.name)
	so.naming_series = src.naming_series
	so.delivery_date = add_days(today(), 10)
	for row in so.items:
		row.delivery_date = add_days(today(), 10)
		row.warehouse = src.warehouse
	return so


class BlanketOrderStatusCase(FrappeTestCase):
	def setUp(self):
		if not frappe.get_meta("Blanket Order").has_field("madhav_status"):
			self.skipTest("Blanket Order.madhav_status missing: run patch blanket_order_status")
		for dt, name in (("Address", ADDRESS), ("Branch", BRANCH), ("Cost Center", COST_CENTER)):
			if not frappe.db.exists(dt, name):
				self.skipTest(f"{dt} {name} not on this site")
		p, s = purchase_source(), sales_source()
		if not p or not s:
			self.skipTest("needs a submitted RD Purchase Order and a Sales Order")
		self.p, self.s = p[0], s[0]
		self.bo = make_bo("Purchasing", self.p.supplier, self.p.item_code)

	def tearDown(self):
		frappe.db.rollback()
		frappe.flags.args = None

	def draft_po(self):
		return fill_po(make_purchase_order_from_blanket(self.bo.name), self.p.warehouse).insert()

	def status(self, bo=None):
		return frappe.db.get_value("Blanket Order", (bo or self.bo).name, "madhav_status")


class TestHoldCloseReopen(BlanketOrderStatusCase):
	def test_new_order_is_open(self):
		self.assertEqual(self.status(), "Open")

	def test_hold_close_and_reopen_are_recorded_with_who_and_when(self):
		since = frappe.db.sql("select now(6)")[0][0]
		for status in ("On Hold", "Open", "Closed", "Open"):
			set_blanket_order_status(self.bo.name, status)
			self.assertEqual(self.status(), status)
		versions = frappe.get_all(
			"Version",
			filters={"ref_doctype": "Blanket Order", "docname": self.bo.name, "creation": [">=", since]},
			fields=["owner", "data", "creation"],
			order_by="creation asc",
		)
		changes = [c for v in versions for c in json.loads(v.data)["changed"] if c[0] == "madhav_status"]
		self.assertEqual([c[2] for c in changes], ["On Hold", "Open", "Closed", "Open"])
		self.assertEqual({v.owner for v in versions}, {frappe.session.user})

	def test_only_submitted_orders_and_known_statuses(self):
		draft = frappe.copy_doc(self.bo)
		draft.docstatus = 0
		draft.insert()
		with self.assertRaises(frappe.ValidationError):
			set_blanket_order_status(draft.name, "Closed")
		with self.assertRaises(frappe.ValidationError):
			set_blanket_order_status(self.bo.name, "Stopped")

	def test_closed_order_can_still_be_cancelled(self):
		set_blanket_order_status(self.bo.name, "Closed")
		self.bo.reload()
		self.bo.cancel()
		self.assertEqual(self.bo.docstatus, 2)


class TestHeldOrderIsNotOffered(BlanketOrderStatusCase):
	def offered(self):
		header = [r[0] for r in blanket_order_query(
			"Blanket Order", "", "name", 0, 50, {"blanket_order_type": "Purchasing", "party": self.p.supplier}
		)]
		rows = [r[0] for r in blanket_order_query(
			"Blanket Order", "", "name", 0, 50,
			{"blanket_order_type": "Purchasing", "party": self.p.supplier, "company": COMPANY, "item": self.p.item_code},
		)]
		get_items = [r.name for r in get_blanket_order_items(
			"Blanket Order", "", "name", 0, 50, {"supplier": self.p.supplier, "company": COMPANY}
		)]
		return self.bo.name in header, self.bo.name in rows, self.bo.name in get_items

	def test_open_order_is_offered_everywhere(self):
		self.assertEqual(self.offered(), (True, True, True))

	def test_held_and_closed_orders_are_not_offered(self):
		for status in ("On Hold", "Closed"):
			set_blanket_order_status(self.bo.name, status)
			self.assertEqual(self.offered(), (False, False, False), status)

	def test_reopened_order_is_offered_again(self):
		set_blanket_order_status(self.bo.name, "On Hold")
		set_blanket_order_status(self.bo.name, "Open")
		self.assertEqual(self.offered(), (True, True, True))

	def test_no_new_order_from_a_held_order(self):
		set_blanket_order_status(self.bo.name, "On Hold")
		with self.assertRaises(frappe.ValidationError):
			make_purchase_order_from_blanket(self.bo.name)  # Get Items From > Blanket Order
		frappe.flags.args = frappe._dict(doctype="Purchase Order")
		with self.assertRaises(frappe.ValidationError):
			make_order(self.bo.name)  # Blanket Order > Create > Purchase Order


class TestOrdersNamingAHeldBlanketOrder(BlanketOrderStatusCase):
	def test_purchase_order_save_and_submit_refused_while_held(self):
		po = self.draft_po()
		set_blanket_order_status(self.bo.name, "On Hold")
		po.reload()
		with self.assertRaises(frappe.ValidationError) as ctx:
			po.save()
		self.assertIn(self.bo.name, str(ctx.exception))
		with self.assertRaises(frappe.ValidationError):
			po.submit()

	def test_purchase_order_saves_again_after_reopen(self):
		po = self.draft_po()
		set_blanket_order_status(self.bo.name, "Closed")
		set_blanket_order_status(self.bo.name, "Open")
		po.reload()
		po.save()

	def test_purchase_order_with_the_row_only_is_refused(self):
		"""Against Blanket Order unticked, the row still names the order."""
		po = self.draft_po()
		po.against_blanket_order = 0
		po.blanket_order = None
		po.save()
		self.assertEqual(po.items[0].blanket_order, self.bo.name)
		set_blanket_order_status(self.bo.name, "Closed")
		po.reload()
		with self.assertRaises(frappe.ValidationError):
			po.save()

	def test_purchase_order_without_the_order_saves(self):
		"""Removing the held Blanket Order from the order lets it save."""
		po = self.draft_po()
		set_blanket_order_status(self.bo.name, "On Hold")
		po.reload()
		po.against_blanket_order = 0
		po.blanket_order = None
		for row in po.items:
			row.against_blanket_order = 0
			row.blanket_order = None
			row.blanket_order_item = None
			row.blanket_order_rate = 0
		po.save()

	def test_submitted_order_update_is_left_alone(self):
		po = self.draft_po()
		set_blanket_order_status(self.bo.name, "Closed")
		po._action = "update_after_submit"
		validate_order_blanket_orders(po)  # no error

	def test_sales_order_refused_while_closed_and_saves_after_reopen(self):
		sbo = make_bo("Selling", self.s.customer, self.s.item_code, rate=60000)
		so = make_so_from(sbo, self.s).insert()
		set_blanket_order_status(sbo.name, "Closed")
		so.reload()
		with self.assertRaises(frappe.ValidationError) as ctx:
			so.save()
		self.assertIn(sbo.name, str(ctx.exception))
		frappe.flags.args = frappe._dict(doctype="Sales Order")
		with self.assertRaises(frappe.ValidationError):
			make_order(sbo.name)
		set_blanket_order_status(sbo.name, "Open")
		so.reload()
		so.save()

	def test_sales_order_rows_drop_down_leaves_out_held_orders(self):
		sbo = make_bo("Selling", self.s.customer, self.s.item_code, rate=60000)
		f = {"blanket_order_type": "Selling", "party": self.s.customer, "company": COMPANY, "item": self.s.item_code}
		self.assertIn(sbo.name, [r[0] for r in blanket_order_query("Blanket Order", "", "name", 0, 50, f)])
		set_blanket_order_status(sbo.name, "On Hold")
		self.assertNotIn(sbo.name, [r[0] for r in blanket_order_query("Blanket Order", "", "name", 0, 50, f)])
