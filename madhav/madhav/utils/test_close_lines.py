# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Close one line of a Sales Order (MAD-246, team feedback 18; Harsh 19 Dec: "go with the line closed tick").

Team, 18 Dec 2026: "the system only allows closing the entire Sales Order at once, which automatically closes
all linked Work Orders and transfers the produced quantity to FORMILL" — they want the same for one line.

Real open order lines of the local production copy (a line with an open Work Order and reserved stock, on an
order with more lines); every test rolls back.
"""

from unittest import mock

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

	def test_plan_status_worked_out_again(self):
		"""fb20: Close Lines and Re-open Lines work the status of the line's Production Plans out again."""
		with mock.patch.object(cl, "refresh_plan_status", wraps=cl.refresh_plan_status) as refresh:
			cl.close_lines(self.so, [self.line])
			refresh.assert_called_with([self.line])
			cl.reopen_lines(self.so, [self.line])
			refresh.assert_called_with([self.line])

	def test_last_open_line_closes_the_order(self):
		open_lines = frappe.get_all("Sales Order Item", filters={"parent": self.so}, fields=["name", "qty", "delivered_qty"])
		left = [d.name for d in open_lines if flt(d.qty) - flt(d.delivered_qty) > 0.0005]
		cl.close_lines(self.so, left)
		self.assertEqual(frappe.db.get_value("Sales Order", self.so, "status"), "Closed")


# ----------------------------------------------------------------------
# Production Plan status (team feedback 20 Dec: "Production plan status still shows In Process", their
# MFG-PP-2026-00354 on demo: one row, its Work Order closed by Close Lines with nothing made).
#
# Real submitted plans of the local copy, put back in production for the test (status In Process, Work
# Orders open, nothing produced); the Line Closed tick is stood in for, so these run on a site without the
# field too. Every test rolls back.
# ----------------------------------------------------------------------


def plan_with_rows(n):
	"""A submitted plan with ``n`` rows, each for its own Sales Order line and with a submitted Work Order,
	no draft or sub-assembly Work Order, and no line already closed (the tests close lines themselves)."""
	r = frappe.db.sql(
		"""select pp.name from `tabProduction Plan` pp where pp.docstatus = 1
		and (select count(*) from `tabProduction Plan Item` i where i.parent = pp.name) = %(n)s
		and (select count(distinct i.sales_order_item) from `tabProduction Plan Item` i where i.parent = pp.name
			and ifnull(i.sales_order_item, '') != '') = %(n)s
		and not exists (select 1 from `tabProduction Plan Item` i where i.parent = pp.name and not exists (
			select 1 from `tabWork Order` wo where wo.production_plan_item = i.name and wo.docstatus = 1))
		and not exists (select 1 from `tabWork Order` wo where wo.production_plan = pp.name
			and (wo.docstatus = 0 or ifnull(wo.production_plan_sub_assembly_item, '') != ''))
		and not exists (select 1 from `tabProduction Plan Item` i join `tabSales Order Item` soi
			on soi.name = i.sales_order_item where i.parent = pp.name and ifnull(soi.madhav_line_closed, 0) = 1)
		order by pp.creation desc limit 1""",
		{"n": n},
	)
	return r[0][0] if r else None


def _in_production(plan):
	"""Nothing produced yet, every Work Order Not Started, the plan In Process."""
	for row in frappe.get_all("Production Plan Item", filters={"parent": plan}, fields=["name", "planned_qty"]):
		frappe.db.set_value("Production Plan Item", row.name, {"produced_qty": 0, "pending_qty": row.planned_qty})
	for wo in frappe.get_all("Work Order", filters={"production_plan": plan, "docstatus": 1}, pluck="name"):
		frappe.db.set_value("Work Order", wo, {"status": "Not Started", "produced_qty": 0})
	frappe.db.set_value("Production Plan", plan, {"status": "In Process", "total_produced_qty": 0})


def _rows(plan):
	return frappe.get_all("Production Plan Item", filters={"parent": plan},
		fields=["name", "sales_order_item", "planned_qty"], order_by="idx")


def _status(plan):
	return frappe.db.get_value("Production Plan", plan, "status")


def _closed(*lines):
	"""Stand in for the Line Closed tick on ``lines``."""
	closed = set(lines)
	return mock.patch.object(cl, "closed_lines", side_effect=lambda ds: {d for d in (ds or []) if d in closed})


def _close_row_work_orders(row):
	from madhav.madhav.utils.close_sales_order import _close_work_order

	for wo in frappe.get_all("Work Order", filters={"production_plan_item": row, "docstatus": 1,
			"status": ["not in", ["Closed", "Completed"]]}, pluck="name"):
		_close_work_order(wo)


def _produce_row(plan, row):
	"""The row's Work Orders made everything (as a Manufacture entry would leave it)."""
	for wo in frappe.get_all("Work Order", filters={"production_plan_item": row.name, "docstatus": 1},
			fields=["name", "qty"]):
		frappe.db.set_value("Work Order", wo.name, {"status": "Completed", "produced_qty": wo.qty})
	frappe.db.set_value("Production Plan Item", row.name, {"produced_qty": row.planned_qty, "pending_qty": 0})
	pp = frappe.get_doc("Production Plan", plan)
	pp.flags.ignore_permissions = True
	pp.calculate_total_produced_qty()
	pp.update_status_and_bin_qty()


class TestPlanStatusWithClosedLines(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.local.message_log = []

	def _plan(self, n):
		plan = plan_with_rows(n)
		if not plan:
			self.skipTest(f"no submitted plan with {n} rows for Sales Order lines")
		_in_production(plan)
		return plan, _rows(plan)

	def test_one_row_closed_plan_completed(self):
		plan, (row,) = self._plan(1)
		# Close Lines closes the line's Work Order first (nothing made) ...
		_close_row_work_orders(row.name)
		self.assertEqual(_status(plan), "In Process")  # what the team saw
		# ... then ticks the line and works the plan out again
		with _closed(row.sales_order_item):
			self.assertEqual(cl.refresh_plan_status([row.sales_order_item]), [plan])
			self.assertEqual(_status(plan), "Completed")
		# Re-open Lines: back in process
		cl.refresh_plan_status([row.sales_order_item])
		self.assertEqual(_status(plan), "In Process")

	def test_two_rows_one_closed_stays_in_process(self):
		plan, (closed_row, open_row) = self._plan(2)
		_close_row_work_orders(closed_row.name)
		with _closed(closed_row.sales_order_item):
			cl.refresh_plan_status([closed_row.sales_order_item])
			self.assertEqual(_status(plan), "In Process")
			# the other row is made: every row produced or closed, the plan is done
			_produce_row(plan, open_row)
			self.assertEqual(_status(plan), "Completed")
		# Re-open the closed line: it still waits for production
		cl.refresh_plan_status([closed_row.sales_order_item])
		self.assertEqual(_status(plan), "In Process")

	def test_without_closed_lines_erpnext_status_unchanged(self):
		plan, (row_a, row_b) = self._plan(2)
		_close_row_work_orders(row_a.name)
		_produce_row(plan, row_b)
		# a Work Order closed with nothing made on a line that is not closed: ERPNext's own status
		self.assertEqual(_status(plan), "In Process")
		self.assertFalse(cl.plan_done_by_closed_lines(frappe.get_doc("Production Plan", plan)))

	def test_open_work_order_on_another_row_keeps_it_in_process(self):
		plan, (closed_row, open_row) = self._plan(2)
		_close_row_work_orders(closed_row.name)
		# the other row is produced in full but its Work Order is still open (ERPNext waits for it too)
		frappe.db.set_value("Production Plan Item", open_row.name, {"produced_qty": open_row.planned_qty})
		with _closed(closed_row.sales_order_item):
			cl.refresh_plan_status([closed_row.sales_order_item])
			self.assertEqual(_status(plan), "In Process")

	def test_plan_closed_by_user_stays_closed(self):
		plan, (row,) = self._plan(1)
		_close_row_work_orders(row.name)
		frappe.db.set_value("Production Plan", plan, "status", "Closed")
		with _closed(row.sales_order_item):
			self.assertEqual(cl.refresh_plan_status([row.sales_order_item]), [])
			self.assertEqual(_status(plan), "Closed")

	def test_plan_reopen_button(self):
		"""The plan's own Re-open (set_status close=False) gives Completed too when its line is closed."""
		from madhav.madhav.override.production_plan import CustomProductionPlan

		self.assertIn(CustomProductionPlan.set_status, frappe.whitelisted)
		plan, (row,) = self._plan(1)
		_close_row_work_orders(row.name)
		frappe.db.set_value("Production Plan", plan, "status", "Closed")
		with _closed(row.sales_order_item):
			pp = frappe.get_doc("Production Plan", plan)
			pp.set_status(close=False, update_bin=True)
			self.assertEqual(_status(plan), "Completed")
