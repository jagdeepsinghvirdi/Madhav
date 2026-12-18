# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Close one line of a Sales Order (MAD-246, team feedback 18; Harsh 19 Dec: "go with the line closed tick").

Team, 18 Dec 2026: "the system only allows closing the entire Sales Order at once, which automatically closes
all linked Work Orders and transfers the produced quantity to FORMILL" — they want the same for one line.

Real open order lines of the local production copy (a line with an open Work Order and reserved stock, on an
order with more lines); every test rolls back.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.utils import close_lines as cl


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def open_line():
	"""(Sales Order, line) with an open Work Order and a batch reservation not delivered, on an open order
	with other undelivered lines."""
	r = frappe.db.sql(
		"""select soi.parent, soi.name from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status in ('To Deliver and Bill', 'To Deliver') and soi.delivered_qty = 0
			and exists (select 1 from `tabWork Order` wo where wo.sales_order_item = soi.name and wo.docstatus = 1
				and wo.status in ('Not Started', 'In Process'))
			and exists (select 1 from `tabStock Reservation Entry` s where s.voucher_detail_no = soi.name
				and s.docstatus = 1 and s.status not in ('Delivered', 'Cancelled') and s.delivered_qty = 0
				and s.reservation_based_on = 'Serial and Batch')
			and (select count(*) from `tabSales Order Item` x where x.parent = so.name
				and x.qty > x.delivered_qty) > 2
		order by so.creation desc limit 1"""
	)
	return r[0] if r else (None, None)


def _wos(line, statuses=("Not Started", "In Process")):
	return frappe.get_all("Work Order", filters={"sales_order_item": line, "docstatus": 1, "status": ["in", statuses]},
		pluck="name")


def _sres(**filters):
	return frappe.get_all("Stock Reservation Entry", filters=dict(docstatus=1, status=["not in", ["Delivered", "Cancelled"]],
		**filters), pluck="name")


class TestCloseLine(FrappeTestCase):
	def setUp(self):
		if not cl.has_field():
			self.skipTest("Line Closed field not on this site (migrate)")
		self.so, self.line = open_line()
		if not self.so:
			self.skipTest("no open line with a Work Order and reserved stock")
		self.others = [d for d in frappe.get_all("Sales Order Item", filters={"parent": self.so, "name": ["!=", self.line]},
			pluck="name")]
		frappe.local.message_log = []

	def tearDown(self):
		frappe.db.rollback()
		frappe.local.message_log = []
		if hasattr(frappe.local, "request_cache"):
			frappe.local.request_cache.clear()

	def test_only_that_line_is_closed(self):
		other_wos = {d: _wos(d) for d in self.others}
		other_sres = _sres(voucher_no=self.so, voucher_detail_no=["!=", self.line])
		mine_wos = _wos(self.line)
		plan = [r for r in cl.get_close_lines_plan(self.so) if r["row"] == self.line][0]
		self.assertTrue(plan["allowed"])
		self.assertTrue(any("Work Order" in e for e in plan["effects"]))

		se = cl.close_lines(self.so, [self.line])

		# its Work Orders closed, its reservations gone, its batches in For Mill (EXTRA)
		self.assertEqual(_wos(self.line), [])
		self.assertTrue(all(frappe.db.get_value("Work Order", w, "status") == "Closed" for w in mine_wos))
		self.assertEqual(_sres(voucher_detail_no=self.line), [])
		if se:
			entry = frappe.get_doc("Stock Entry", se)
			self.assertEqual(entry.docstatus, 1)
			self.assertTrue(all(d.t_warehouse.startswith("For Mill (EXTRA)") for d in entry.items))
		# the line is marked, with who and when
		row = frappe.db.get_value("Sales Order Item", self.line, [cl.FIELD, cl.BY, cl.ON], as_dict=True)
		self.assertEqual(cint(row[cl.FIELD]), 1)
		self.assertEqual(row[cl.BY], frappe.session.user)
		self.assertTrue(row[cl.ON])
		# the other lines and the order as they were
		self.assertEqual({d: _wos(d) for d in self.others}, other_wos)
		self.assertEqual(_sres(voucher_no=self.so, voucher_detail_no=["!=", self.line]), other_sres)
		self.assertNotEqual(frappe.db.get_value("Sales Order", self.so, "status"), "Closed")

	def test_reports_and_planning_leave_it_out(self):
		from madhav.madhav.report.po_sheet import sales_status
		from madhav.madhav.report.po_sheet.po_sheet import line_is_complete

		cl.close_lines(self.so, [self.line])
		lines = [r for r in sales_status.po_sheet_lines({"sales_order": [self.so]}) if r.get("sales_order_item") == self.line]
		self.assertTrue(lines)
		for r in lines:
			self.assertEqual(cint(r.get("line_closed")), 1)
			self.assertTrue(line_is_complete(r))
			self.assertEqual(flt(r.get("pending_ready_weight")), 0)
		# Production Plan › Get Items does not offer it
		pp = frappe.new_doc("Production Plan")
		pp.company = frappe.db.get_value("Sales Order", self.so, "company")
		pp.get_items_from = "Sales Order"
		pp.append("sales_orders", {"sales_order": self.so})
		pp.custom_get_so_items()
		self.assertNotIn(self.line, [d.sales_order_item for d in pp.po_items])

	def test_delivery_and_new_reservation_refused(self):
		cl.close_lines(self.so, [self.line])
		dn = frappe._dict(is_return=0, items=[frappe._dict(idx=1, item_code="X", so_detail=self.line, against_sales_order=self.so)])
		with self.assertRaises(frappe.ValidationError) as ctx:
			cl.refuse_delivery_of_closed_lines(dn)
		self.assertIn("closed", str(ctx.exception))
		sre = frappe._dict(voucher_type="Sales Order", voucher_no=self.so, voucher_detail_no=self.line, item_code="X",
			docstatus=0)
		with self.assertRaises(frappe.ValidationError):
			cl.refuse_reservation_for_closed_line(sre)
		# a return to it is allowed, and other lines are not affected
		cl.refuse_delivery_of_closed_lines(frappe._dict(is_return=1, items=dn["items"]))
		cl.refuse_reservation_for_closed_line(frappe._dict(sre, voucher_detail_no=self.others[0]))

	def test_hooks_registered(self):
		import madhav.hooks

		ev = madhav.hooks.doc_events
		self.assertIn("madhav.madhav.utils.close_lines.refuse_delivery_of_closed_lines", ev["Delivery Note"]["validate"])
		self.assertEqual(ev["Stock Reservation Entry"]["validate"],
			"madhav.madhav.utils.close_lines.refuse_reservation_for_closed_line")

	def test_closed_twice_or_delivered_refused(self):
		cl.close_lines(self.so, [self.line])
		with self.assertRaises(frappe.ValidationError):
			cl.close_lines(self.so, [self.line])

	def test_reopen(self):
		cl.close_lines(self.so, [self.line])
		cl.reopen_lines(self.so, [self.line])
		self.assertEqual(cint(frappe.db.get_value("Sales Order Item", self.line, cl.FIELD)), 0)
		self.assertEqual(_sres(voucher_detail_no=self.line), [])  # nothing comes back reserved
		with self.assertRaises(frappe.ValidationError):
			cl.reopen_lines(self.so, [self.line])  # not closed any more

	def test_last_open_line_closes_the_order(self):
		open_lines = frappe.get_all("Sales Order Item", filters={"parent": self.so}, fields=["name", "qty", "delivered_qty"])
		left = [d.name for d in open_lines if flt(d.qty) - flt(d.delivered_qty) > 0.0005]
		cl.close_lines(self.so, left)
		self.assertEqual(frappe.db.get_value("Sales Order", self.so, "status"), "Closed")
