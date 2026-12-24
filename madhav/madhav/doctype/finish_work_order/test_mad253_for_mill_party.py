# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-253 (team, 21 Dec 2026): stock made into For Mill (EXTRA) is free stock.
A Finish Work Order row duplicated from an order's row kept the customer and
order when For Mill (EXTRA) was picked (PEN-WO-00665 row 5: FG003870, Madhav
Udyog (Unit-3), MU-SO26-00588). On Save the row's customer, PO and order are
cleared, and no reservation is made for it."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.doctype.finish_work_order import finish_work_order as fwo

FOR_MILL = "For Mill (EXTRA) - MUPL"
PARTY_FIELDS = ("party", "party_name", "po_no", "sales_order", "old_sales_order")


def order_row(**extra):
	row = frappe._dict(party="CUST-1", party_name="Kp Green Engineering", po_no="PO-9",
		sales_order="MU-SO26-1", old_sales_order=None, target_warehouse="Finished Goods - MUPL")
	row.update(extra)
	return frappe._dict(row)


class TestClearForMillParty(FrappeTestCase):
	def test_for_mill_row_loses_customer_and_order(self):
		row = order_row(target_warehouse=FOR_MILL)
		self.assertTrue(fwo.clear_for_mill_party(row))
		for f in PARTY_FIELDS:
			self.assertFalse(row.get(f), f)

	def test_unplanned_for_mill_row_loses_its_old_order(self):
		row = order_row(target_warehouse=FOR_MILL, sales_order="", old_sales_order="MU-SO26-1",
			make_it_unplanned=1)
		fwo.clear_for_mill_party(row)
		self.assertFalse(row.old_sales_order)
		self.assertFalse(row.party_name)

	def test_other_warehouses_keep_the_order(self):
		for wh in ("Finished Goods - MUPL", "Quality Inspection RD - MUPL", "Restraight - MUPL", None):
			row = order_row(target_warehouse=wh)
			self.assertFalse(fwo.clear_for_mill_party(row))
			self.assertEqual(row.sales_order, "MU-SO26-1")
			self.assertEqual(row.party_name, "Kp Green Engineering")


class TestNoReservationInForMill(FrappeTestCase):
	def test_for_mill_row_is_not_reserved(self):
		doc = frappe.new_doc("Finish Work Order")
		with patch("madhav.madhav.utils.close_sales_order.skip_reservation_for_closed_order") as skip, \
			patch.object(fwo.frappe, "msgprint") as msg, \
			patch.object(fwo.frappe, "new_doc") as new_doc:
			doc.create_fg_stock_reservation(
				item_code="FG003870", warehouse=FOR_MILL, qty=0.52, so_qty=1, name="row-1",
				stock_uom="MT", work_order="WO-1", sales_order="MU-SO26-1", sales_order_item="L-1",
				batch_no="B-1",
			)
		# Old code went on to the order checks and said "Reservation Skipped".
		skip.assert_not_called()
		msg.assert_not_called()
		new_doc.assert_not_called()


class TestDuplicatedRowOnRealData(FrappeTestCase):
	"""A real order row of a submitted Finish Work Order, duplicated into a new
	draft with For Mill (EXTRA) as its Target Warehouse (the team's case)."""

	def setUp(self):
		self.src = frappe.db.sql(
			"""
			select p.* from `tabPending Work Orders` p
			join `tabFinish Work Order` f on f.name = p.parent and f.docstatus = 1
			join `tabWork Order` wo on wo.name = p.work_order
			where ifnull(p.sales_order, '') != '' and ifnull(p.party_name, '') != ''
				and ifnull(wo.sales_order, '') != '' and p.make_it_unplanned = 0
				and ifnull(p.target_warehouse, '') not like 'For Mill%'  -- extra production goes there by itself (MAD-254)
			order by f.creation desc limit 1
			""",
			as_dict=True,
		)
		if not self.src:
			self.skipTest("no submitted Finish Work Order row with an order")
		self.src = self.src[0]
		self.company = frappe.db.get_value("Finish Work Order", self.src.parent, "company")

	def tearDown(self):
		frappe.db.rollback()

	def _draft(self):
		doc = frappe.new_doc("Finish Work Order")
		doc.company = self.company
		keep = ("work_order", "item", "item_name", "party", "party_name", "po_no", "sales_order",
			"length_size", "pieces", "ready_pieces", "ready_qty", "qty", "standard_weight", "stock_uom",
			"sales_order_qty", "target_warehouse", "deliver_as_qty", "quality_required")
		first = doc.append("pending_work_orders", {k: self.src.get(k) for k in keep})
		dup = doc.append("pending_work_orders", {k: self.src.get(k) for k in keep})
		dup.target_warehouse = FOR_MILL
		return doc, first, dup

	def test_save_clears_the_duplicated_for_mill_row_only(self):
		doc, first, dup = self._draft()
		doc.flags.fwo_silent_autosave = True  # the checks that need stock are not the point here
		doc.run_method("validate")
		for f in PARTY_FIELDS:
			self.assertFalse(dup.get(f), f"{f} kept on the For Mill row")
		self.assertEqual(dup.target_warehouse, FOR_MILL)
		self.assertEqual(dup.work_order, self.src.work_order)
		self.assertEqual(dup.quality_required, 0)
		# The order's own row is as it was.
		self.assertEqual(first.sales_order, self.src.sales_order)
		self.assertEqual(first.party_name, self.src.party_name)
		self.assertEqual(first.po_no, self.src.po_no)

	def test_work_order_party_brings_the_order_back(self):
		got = fwo.work_order_party(self.src.work_order)
		wo = frappe.db.get_value("Work Order", self.src.work_order, ["sales_order", "customer", "po_no"], as_dict=True)
		self.assertEqual(got["sales_order"], wo.sales_order)
		self.assertEqual(got["party"], wo.customer)
		self.assertEqual(got["po_no"], wo.po_no)
		self.assertEqual(got["party_name"], frappe.db.get_value("Sales Order", wo.sales_order, "customer_name"))
