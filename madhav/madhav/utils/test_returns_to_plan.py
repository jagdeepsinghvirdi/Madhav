# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""A customer return comes back into the Production Plan (team feedback 12, MAD-119).

The team (10 Dec 2026): "it will be better if sale return qty fetched in the
production plan and if we don't want to dispatch that then we will close the
same in the sale order closure option."

Before: a return lowered the line's Delivered Qty, but a line its plan already
covered stayed covered, so Get Sales Orders / Get Items offered nothing.

Real data on the local copy; every test rolls back. Stand-ins: open order lines
planned in full and delivered from their own production in one batch (shape of
DCA/26-27/1716, MU-SO26-00598, 8 Dec 2026).
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate

from madhav.madhav.override import production_plan as ppm
from madhav.madhav.override.production_plan import pending_for_new_production_plan
from madhav.madhav.override.sales_return import make_delivery_note_return
from madhav.madhav.utils import production_demand as pd

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
REJECTED = "Rejected - MUPL"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


class TestRule(FrappeTestCase):
	"""The rule on its own (no database)."""

	def test_return_on_a_planned_line_comes_back(self):
		# SO 10, PP 10, 10 delivered, 3 returned: delivered is 7 now.
		self.assertEqual(pending_for_new_production_plan(10, 10, 7, returned=3), 3)

	def test_never_beyond_what_is_left_to_deliver(self):
		# 10.5 delivered on a 10 t line, 1 returned: 0.5 is left to deliver.
		self.assertEqual(pending_for_new_production_plan(10, 10, 9.5, returned=1), 0.5)

	def test_rejected_and_returned_share_one_limit(self):
		# SO 10, PP 10: 0.4 rejected in QC, 9 delivered, 1 returned (8 now):
		# 1.4 back, but only 2 is left to deliver -> 1.4; with 9.5 delivered -> 0.5.
		self.assertEqual(pending_for_new_production_plan(10, 10, 8, rejected=0.4, returned=1), 1.4)
		self.assertEqual(pending_for_new_production_plan(10, 10, 9.5, rejected=0.4, returned=1), 0.5)

	def test_planned_again_takes_it_off(self):
		# A new plan for the 3 returned raises production_plan_qty to 13.
		self.assertEqual(pending_for_new_production_plan(10, 13, 7, returned=3), 0)

	def test_over_delivered_line(self):
		# DCA/26-27/1716: 4.425 delivered on a 4.2 line, 1 returned (3.425 now).
		self.assertAlmostEqual(pending_for_new_production_plan(4.2, 4.2, 3.425, returned=1), 0.775, places=6)
		# Once the 0.775 is planned, nothing is offered again.
		self.assertAlmostEqual(pending_for_new_production_plan(4.2, 4.975, 3.425, returned=1), 0, places=6)
		# Pieces: 18 delivered on 17, 4 returned -> 3, then 0.
		self.assertEqual(pending_for_new_production_plan(17, 17, 14, returned=4), 3)
		self.assertEqual(pending_for_new_production_plan(17, 20, 14, returned=4), 0)
		# Returned less than the extra: still nothing owed.
		self.assertEqual(pending_for_new_production_plan(4.2, 4.2, 4.225, returned=0.2), 0)


def returnable_lines(limit=20):
	"""Open, fully planned lines delivered from their own production, one
	batch per note row, nothing returned yet and nothing left to plan."""
	rows = frappe.db.sql(
		"""
		select so.name so, soi.name line, soi.item_code, soi.qty so_qty, soi.pieces so_pieces,
			soi.delivered_qty, dn.name dn, dni.name dn_detail, dni.qty dn_qty, dni.pieces dn_pieces,
			dni.warehouse, min(sbe.batch_no) batch_no, b.reference_name se
		from `tabDelivery Note Item` dni
		join `tabDelivery Note` dn on dn.name = dni.parent and dn.docstatus = 1 and dn.is_return = 0
		join `tabSales Order Item` soi on soi.name = dni.so_detail
		join `tabSales Order` so on so.name = soi.parent
			and so.status in ('To Deliver and Bill', 'To Deliver', 'To Bill') and so.company = %(company)s
		join `tabSerial and Batch Entry` sbe on sbe.parent = dni.serial_and_batch_bundle
		join `tabBatch` b on b.name = sbe.batch_no and b.reference_doctype = 'Stock Entry'
		join `tabStock Entry` se on se.name = b.reference_name and se.purpose = 'Manufacture' and se.docstatus = 1
		join `tabWork Order` wo on wo.name = se.work_order and wo.sales_order_item = soi.name
		where soi.is_manufacture = 1 and soi.pieces > 0 and soi.production_plan_qty >= soi.qty
			and soi.returned_qty = 0 and dni.qty >= 1 and dni.pieces >= 6
		group by dni.name
		having count(distinct sbe.batch_no) = 1
		order by dn.posting_date desc
		limit 200
		""",
		{"company": COMPANY},
		as_dict=True,
	)
	out = []
	for r in rows:
		if frappe.db.count("Delivery Note Item", {"so_detail": r.line, "docstatus": 1}) != 1:
			continue
		if ppm.get_remaining_unreserved_stock_qty(r.line) > 0.0005:
			continue
		out.append(r)
		if len(out) >= limit:
			break
	return out


def make_return(case, qty, warehouse=None, submit=True):
	"""Create > Return on the note, only this line, ``qty`` t back."""
	ret = make_delivery_note_return(case.dn)
	ret.items = [r for r in ret.items if r.dn_detail == case.dn_detail]
	for r in ret.items:
		r.qty = -flt(qty)
		if warehouse:
			r.warehouse = warehouse
	ret.insert(ignore_permissions=True)
	if submit:
		ret.submit()
	return ret


def left(case):
	pp_pieces = frappe.db.get_value("Sales Order Item", case.line, "production_plan_pieces")
	return (
		flt(ppm.get_remaining_unreserved_stock_qty(case.line), 3),
		ppm.get_remaining_pieces_for_new_production_plan(case.line, flt(case.so_pieces), flt(pp_pieces)),
	)


def get_sales_orders(item_code):
	pp = frappe.new_doc("Production Plan")
	pp.company = COMPANY
	pp.posting_date = nowdate()
	pp.get_items_from = "Sales Order"
	pp.item_code = item_code
	pp.get_open_sales_orders()
	return pp


def listed(pp, so):
	return so in [r.sales_order for r in pp.sales_orders]


def plan_row(pp, line):
	pp.get_items()
	return next((r for r in pp.po_items if r.sales_order_item == line), None)


class ReturnCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.cases = returnable_lines()

	def setUp(self):
		# FrappeTestCase reloads the site config after each class: hooks from this checkout.
		frappe.conf.developer_mode = 1
		_reset_hooks()
		if not self.cases:
			self.skipTest("no open planned line delivered from its own production on this copy")
		self.case = self.cases[0]

	def tearDown(self):
		frappe.db.rollback()


class TestReturnComesBack(ReturnCase):
	def test_return_is_offered_in_qty_and_pieces(self):
		case = self.case
		self.assertEqual(left(case), (0, 0))
		ret = make_return(case, 1)
		pieces_back = abs(cint(ret.items[0].pieces))
		delivered = flt(frappe.db.get_value("Sales Order Item", case.line, "delivered_qty"), 3)
		delivered_pcs = ppm.get_delivered_pieces(case.line)
		qty_left, pcs_left = left(case)
		self.assertGreater(qty_left, 0)
		# What came back, never beyond what is left to deliver.
		self.assertAlmostEqual(qty_left, min(1, flt(case.so_qty) - delivered), places=3)
		self.assertEqual(pcs_left, min(pieces_back, cint(case.so_pieces) - delivered_pcs))
		self.assertEqual(pd.get_returned_to_plan(case.line).qty, 1)

	def test_get_sales_orders_and_get_items(self):
		case = self.case
		self.assertFalse(listed(get_sales_orders(case.item_code), case.so))
		make_return(case, 1)
		pp = get_sales_orders(case.item_code)
		self.assertTrue(listed(pp, case.so))
		row = plan_row(pp, case.line)
		self.assertIsNotNone(row)
		qty_left, pcs_left = left(case)
		self.assertAlmostEqual(flt(row.planned_qty), qty_left, places=3)
		self.assertEqual(cint(row.pieces), pcs_left)

	def test_planned_again_is_not_offered_twice(self):
		case = self.case
		make_return(case, 1)
		pp = get_sales_orders(case.item_code)
		row = plan_row(pp, case.line)
		pp.po_items = [row]
		pp.sales_orders = [r for r in pp.sales_orders if r.sales_order == case.so]
		pp.insert(ignore_permissions=True)
		pp.submit()
		self.assertEqual(left(case), (0, 0))
		self.assertFalse(listed(get_sales_orders(case.item_code), case.so))

	def test_order_picker_lists_it(self):
		case = self.case
		make_return(case, 1)
		names = [r[0] for r in ppm.sales_order_query(
			filters={"company": COMPANY, "item_code": case.item_code}, txt=case.so)]
		self.assertIn(case.so, names)

	def test_cancelled_return_takes_it_out_again(self):
		case = self.case
		ret = make_return(case, 1)
		self.assertGreater(left(case)[0], 0)
		ret.reload()
		ret.cancel()
		self.assertEqual(left(case), (0, 0))
		self.assertEqual(pd.get_returned_to_plan(case.line).qty, 0)
		self.assertNotIn(case.line, pd.lines_with_planned_reductions([case.line]))

	def test_draft_return_does_not_count(self):
		case = self.case
		make_return(case, 1, submit=False)
		self.assertEqual(left(case), (0, 0))

	def test_closing_the_order_ends_it(self):
		case = self.case
		make_return(case, 1)
		frappe.get_doc("Sales Order", case.so).update_status("Closed")
		pp = get_sales_orders(case.item_code)
		self.assertFalse(listed(pp, case.so))
		self.assertNotIn(case.line, pd.lines_with_planned_reductions(open_orders_only=True))
		# A plan that still names the order gets no row for it.
		pp.append("sales_orders", {"sales_order": case.so})
		self.assertIsNone(plan_row(pp, case.line))

	def test_return_on_a_closed_order(self):
		case = self.case
		frappe.get_doc("Sales Order", case.so).update_status("Closed")
		try:
			make_return(case, 1)
		except frappe.ValidationError:
			# ERPNext refuses it: nothing to plan either way.
			frappe.clear_messages()
		pp = get_sales_orders(case.item_code)
		self.assertFalse(listed(pp, case.so))
		pp.append("sales_orders", {"sales_order": case.so})
		self.assertIsNone(plan_row(pp, case.line))


class TestNotCountedTwiceWithRejected(ReturnCase):
	"""MAD-200 adds back the line's own production moved to a rejected
	warehouse. A returned batch moved on to Rejected later is the same steel."""

	def transfer_to_rejected(self, case, source, qty, pieces):
		st = frappe.new_doc("Stock Transfer")
		st.company = COMPANY
		st.posting_date = nowdate()
		st.cost_center = frappe.db.get_value("Cost Center", {"is_group": 0, "company": COMPANY}, "name")
		st.branch = frappe.db.get_value("Branch", {}, "name")
		st.source_warehouse = source
		st.target_warehouse = REJECTED
		st.append("transfer_item", {
			"item_code": case.item_code, "batch": case.batch_no, "qty": qty, "pieces": pieces,
			"length": flt(frappe.db.get_value("Batch", case.batch_no, "average_length")),
			"source_warehouse": source, "target_warehouse": REJECTED,
			"source_document_type": "Stock Entry", "source_document_name": case.se,
		})
		st.insert(ignore_permissions=True)
		st.submit()
		return st

	def test_returned_to_finished_goods_then_rejected(self):
		case = self.case
		ret = make_return(case, 1, warehouse=case.warehouse)
		pieces = abs(cint(ret.items[0].pieces))
		once = left(case)
		self.transfer_to_rejected(case, case.warehouse, 1, pieces)
		self.assertEqual(pd.get_rejected_production(case.line).qty, 0)
		self.assertEqual(left(case), once)

	def test_rejected_before_the_return_still_counts(self):
		"""Steel of the batch rejected before any return stays MAD-200's; only
		what came back from the customer and then went to Rejected is deduped."""
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			get_batch_reservation_limits,
		)

		def free(c):
			limits = get_batch_reservation_limits(c.item_code, c.warehouse, c.batch_no) or {}
			return flt(limits.get("qty")) >= 0.1

		case = next((c for c in returnable_lines(limit=60) if free(c)), None)
		if not case:
			self.skipTest("no delivered batch with free stock left in Finished Goods")
		# The batch's leftover weight (no bars) rejected before any return.
		self.transfer_to_rejected(case, case.warehouse, 0.1, 0)
		self.assertAlmostEqual(pd.get_rejected_production(case.line).qty, 0.1, places=3)
		ret = make_return(case, 1, warehouse=case.warehouse)
		self.transfer_to_rejected(case, case.warehouse, 1, abs(cint(ret.items[0].pieces)))
		# The 0.1 still counts as rejected; the 1 t counts once, as the return.
		self.assertAlmostEqual(pd.get_rejected_production(case.line).qty, 0.1, places=3)
		self.assertAlmostEqual(pd.get_returned_to_plan(case.line).qty, 1, places=3)
		delivered = flt(frappe.db.get_value("Sales Order Item", case.line, "delivered_qty"), 3)
		self.assertAlmostEqual(left(case)[0], min(1.1, flt(case.so_qty) - delivered), places=3)
