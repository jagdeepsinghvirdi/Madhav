# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team item 11 (16 Dec 2026): a Purchase Order made from a Material Request could not be
saved after that Material Request was cancelled, even with its rows removed and rows of
another Material Request added: "Cannot link cancelled document: MR: ...".

The hidden header field "MR" kept the first Material Request. It now follows the rows.
A row that still points at the cancelled Material Request is refused as before.

Real data on the local copy (two pending Purchase Material Requests with no order yet);
every test rolls back.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from erpnext.stock.doctype.material_request.material_request import make_purchase_order
from madhav.madhav.monkey_patch.purchase_order import header_material_request

SERIES = "RDPORM.YY.-.#####"
ADDRESS = "MADHAV UDYOG PRIVATE LIMITED - Rolling Division"
BRANCH = "Rolling Division"
COST_CENTER = "Rolling Division - MUPL"


def free_material_requests(n=2):
	return frappe.db.sql_list(
		"""
		select mr.name from `tabMaterial Request` mr
		where mr.docstatus = 1 and mr.material_request_type = 'Purchase' and mr.status = 'Pending'
			and mr.company = 'MADHAV UDYOG PRIVATE LIMITED'
			and not exists (select 1 from `tabPurchase Order Item` poi
				where poi.material_request = mr.name and poi.docstatus < 2)
		order by mr.creation desc limit %s
		""",
		n,
	)


def fill(po):
	"""What the RD series needs (site server script) and what the form fills in."""
	po.naming_series = SERIES
	po.shipping_address = ADDRESS
	po.billing_address = ADDRESS
	po.branch = BRANCH
	po.cost_center = COST_CENTER
	po.schedule_date = po.schedule_date or add_days(today(), 5)
	for row in po.items:
		row.rate = row.rate or 100
		row.branch = BRANCH
		row.cost_center = COST_CENTER
		row.schedule_date = row.schedule_date or add_days(today(), 5)
	return po


class TestCancelledMaterialRequestOnPurchaseOrder(FrappeTestCase):
	def setUp(self):
		if not frappe.get_meta("Purchase Order").has_field("mr"):
			self.skipTest("no header MR field on this site")
		for dt, name in (("Address", ADDRESS), ("Branch", BRANCH), ("Cost Center", COST_CENTER)):
			if not frappe.db.exists(dt, name):
				self.skipTest(f"{dt} {name} not on this site")
		self.mrs = free_material_requests()
		if len(self.mrs) < 2:
			self.skipTest("need two pending Purchase Material Requests without an order")
		self.supplier = frappe.db.get_value(
			"Purchase Order", {"docstatus": 1, "naming_series": SERIES}, "supplier", order_by="creation desc"
		)

	def tearDown(self):
		frappe.db.rollback()

	def draft_from(self, mr):
		po = make_purchase_order(mr)
		po.supplier = self.supplier
		fill(po).insert()
		self.assertEqual(po.mr, mr)  # Frappe's mapper fills the hidden header field
		return po

	def cancel(self, mr):
		frappe.get_doc("Material Request", mr).cancel()

	def test_rows_replaced_by_another_material_request_save(self):
		old, new = self.mrs
		po = self.draft_from(old)
		self.cancel(old)
		po = frappe.get_doc("Purchase Order", po.name)
		po.items = []
		po = fill(make_purchase_order(new, target_doc=po))  # Get Items From > Material Request
		po.save()
		self.assertEqual({r.material_request for r in po.items}, {new})
		self.assertEqual(po.mr, new)
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "mr"), new)

	def test_row_still_on_the_cancelled_request_is_refused(self):
		old, new = self.mrs
		po = self.draft_from(old)
		self.cancel(old)
		po = frappe.get_doc("Purchase Order", po.name)
		po = fill(make_purchase_order(new, target_doc=po))  # old rows kept
		with self.assertRaises(frappe.CancelledLinkError) as ctx:
			po.save()
		self.assertIn(old, str(ctx.exception))

	def test_header_kept_while_a_row_still_uses_it(self):
		first, second = self.mrs
		po = self.draft_from(first)
		po = fill(make_purchase_order(second, target_doc=po))
		po.save()
		self.assertEqual(po.mr, first)

	def test_header_follows_when_its_rows_are_removed_without_a_cancel(self):
		first, second = self.mrs
		po = self.draft_from(first)
		po = fill(make_purchase_order(second, target_doc=po))
		po.save()
		po.items = [r for r in po.items if r.material_request != first]
		po.save()
		self.assertEqual(po.mr, second)

	def test_rows_without_a_material_request_clear_the_header(self):
		old, _new = self.mrs
		po = self.draft_from(old)
		self.cancel(old)
		po = frappe.get_doc("Purchase Order", po.name)
		for row in po.items:
			row.material_request = None
			row.material_request_item = None
		po.save()
		self.assertFalse(po.mr)


class TestHeaderMaterialRequest(FrappeTestCase):
	def doc(self, mr, rows, docstatus=0):
		po = frappe.new_doc("Purchase Order")
		po.mr = mr
		po.docstatus = docstatus
		for r in rows:
			po.append("items", {"material_request": r})
		return po

	def test_rules(self):
		self.assertEqual(header_material_request(self.doc("MR-A", ["MR-A", "MR-B"])), "MR-A")
		self.assertEqual(header_material_request(self.doc("MR-A", ["MR-B", "MR-C"])), "MR-B")
		self.assertIsNone(header_material_request(self.doc("MR-A", [None])))
		# Empty stays empty: the mapper fills it, nothing else does.
		self.assertFalse(header_material_request(self.doc(None, ["MR-B"])))

	def test_submitted_order_is_left_alone(self):
		from madhav.madhav.monkey_patch.purchase_order import sync_header_material_request

		po = self.doc("MR-A", ["MR-B"], docstatus=1)
		po._action = "update_after_submit"
		sync_header_material_request(po)
		self.assertEqual(po.mr, "MR-A")
