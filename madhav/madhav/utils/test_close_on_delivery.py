# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-143 (8 Dec 2026): a delivery that leaves an order To Bill / Completed closes the
order's open Work Orders, as the go-live patch did once for the orders delivered before
3 Dec. On the local copy of live data, rolled back."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.madhav.utils import close_on_delivery as cod
from madhav.madhav.utils.close_sales_order import OPEN_WORK_ORDER_STATUSES, open_work_orders


def _order_with_open_work_orders(min_wos=1):
	"""An open order with open Work Orders and a submitted Delivery Note."""
	row = frappe.db.sql(
		"""select so.name, (select dni.parent from `tabDelivery Note Item` dni join `tabDelivery Note` dn on dn.name = dni.parent
			where dni.against_sales_order = so.name and dn.docstatus = 1 and dn.is_return = 0 limit 1) dn
		from `tabSales Order` so
		where so.docstatus = 1 and so.status = 'To Deliver and Bill'
			and (select count(*) from `tabWork Order` wo where wo.sales_order = so.name and wo.docstatus = 1
				and wo.status in %(open)s) >= %(n)s
		having dn is not null order by so.per_delivered desc limit 1""",
		{"open": OPEN_WORK_ORDER_STATUSES, "n": min_wos},
		as_dict=True,
	)
	return row[0] if row else None


def _wo_statuses(so):
	return dict(frappe.get_all("Work Order", {"sales_order": so, "docstatus": 1}, ["name", "status"], as_list=True))


class TestCloseAfterDelivery(FrappeTestCase):
	def setUp(self):
		self.case = _order_with_open_work_orders()
		if not self.case:
			self.skipTest("no open order with open Work Orders and a delivery")

	def tearDown(self):
		frappe.db.rollback()

	def _delivered(self, status="To Bill"):
		frappe.db.set_value("Sales Order", self.case.name, "status", status, update_modified=False)

	def test_fully_delivered_order_closes_its_open_work_orders(self):
		so = self.case.name
		before = open_work_orders(so)
		reserved_before = {
			r.name: flt(frappe.db.get_value("Sales Order Item", frappe.db.get_value("Work Order", r.name, "sales_order_item"), "work_order_qty"))
			for r in before
		}
		self._delivered()
		closed = cod.close_after_delivery([so], self.case.dn)
		self.assertEqual(sorted(closed[so]), sorted(r.name for r in before))
		self.assertFalse(open_work_orders(so))
		self.assertTrue(all(_wo_statuses(so)[r.name] == "Closed" for r in before))
		comment = frappe.get_all(
			"Comment", {"reference_doctype": "Sales Order", "reference_name": so, "content": ["like", f"{cod.MARK} {self.case.dn}:%"]},
			pluck="content",
		)
		self.assertEqual(len(comment), 1)
		self.assertIn(before[0].name, comment[0])
		# ERPNext's own close ran: the order line no longer counts the unmade qty as on a Work Order.
		for r in before:
			line = frappe.db.get_value("Work Order", r.name, "sales_order_item")
			if line and r.not_made_qty > 0:
				self.assertLess(flt(frappe.db.get_value("Sales Order Item", line, "work_order_qty")), reserved_before[r.name] + 0.001)
		self.assertEqual(cod.close_after_delivery([so], self.case.dn), {})  # again: nothing left to close

	def test_order_still_to_deliver_keeps_them_open(self):
		so = self.case.name
		before = _wo_statuses(so)
		self.assertEqual(cod.close_after_delivery([so], self.case.dn), {})
		self.assertEqual(_wo_statuses(so), before)

	def test_completed_order_closes_them_too(self):
		self._delivered("Completed")
		self.assertTrue(cod.close_after_delivery([self.case.name], self.case.dn)[self.case.name])

	def test_note_cancelled_before_the_job_runs(self):
		self._delivered()
		frappe.db.set_value("Delivery Note", self.case.dn, "docstatus", 2, update_modified=False)
		self.assertEqual(cod.close_after_delivery([self.case.name], self.case.dn), {})
		self.assertTrue(open_work_orders(self.case.name))

	def test_work_order_that_cannot_close_is_left_and_named(self):
		so = self.case.name
		rows = open_work_orders(so)
		blocked = rows[0].name
		real = cod._close_work_order

		def close(name):
			if name == blocked:
				frappe.throw("Cannot close Work Order with this order: it has Job Cards in Work In Progress.")
			return real(name)

		self._delivered()
		with patch.object(cod, "_close_work_order", side_effect=close):
			closed = cod.close_after_delivery([so], self.case.dn)
		self.assertNotIn(blocked, closed[so])
		self.assertIn(_wo_statuses(so)[blocked], OPEN_WORK_ORDER_STATUSES)
		content = frappe.get_all("Comment", {"reference_doctype": "Sales Order", "reference_name": so,
			"content": ["like", f"{cod.MARK}%"]}, pluck="content")[0]
		self.assertIn(f"{blocked} left open", content)

	def test_deadlock_is_tried_again(self):
		self._delivered()
		calls = []
		real = cod._close_after_delivery

		def flaky(*a):
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("Deadlock found")
			# the rollback after the deadlock dropped the test's status change
			self._delivered()
			return real(*a)

		with patch.object(cod, "_close_after_delivery", side_effect=flaky), patch.object(cod.time, "sleep"):
			closed = cod.close_after_delivery([self.case.name], self.case.dn)
		self.assertEqual(len(calls), 2)
		self.assertTrue(closed[self.case.name])


class TestDeliveryNoteHooks(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_return_and_note_without_order_enqueue_nothing(self):
		with patch.object(cod.frappe, "enqueue") as enq:
			cod.on_delivery_note_submit(frappe._dict(is_return=1, items=[frappe._dict(against_sales_order="SO-1")]))
			cod.on_delivery_note_submit(frappe._dict(is_return=0, items=[frappe._dict(against_sales_order=None)]))
		enq.assert_not_called()

	def test_submit_enqueues_after_commit_for_each_order(self):
		with patch.object(cod.frappe, "enqueue") as enq, patch.dict(cod.frappe.flags, {"in_test": False}):
			cod.on_delivery_note_submit(frappe._dict(name="DN-1", is_return=0, items=[
				frappe._dict(against_sales_order="SO-2"), frappe._dict(against_sales_order="SO-1"),
				frappe._dict(against_sales_order="SO-2")]))
		kw = enq.call_args.kwargs
		self.assertEqual(kw["sales_orders"], ["SO-1", "SO-2"])
		self.assertTrue(kw["enqueue_after_commit"])
		self.assertFalse(kw["now"])

	def test_cancel_says_the_work_orders_stay_closed(self):
		case = _order_with_open_work_orders()
		if not case:
			self.skipTest("no open order with open Work Orders and a delivery")
		frappe.db.set_value("Sales Order", case.name, "status", "To Bill", update_modified=False)
		closed = cod.close_after_delivery([case.name], case.dn)[case.name]
		frappe.db.set_value("Sales Order", case.name, "status", "To Deliver and Bill", update_modified=False)
		cod.on_delivery_note_cancel(frappe._dict(name=case.dn, is_return=0, items=[frappe._dict(against_sales_order=case.name)]))
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Sales Order", "reference_name": case.name,
			"content": ["like", f"Delivery Note {case.dn} was cancelled%"]}))
		self.assertTrue(all(_wo_statuses(case.name)[n] == "Closed" for n in closed))

	def test_cancel_of_a_note_that_closed_nothing_says_nothing(self):
		case = _order_with_open_work_orders()
		if not case:
			self.skipTest("no open order with open Work Orders and a delivery")
		cod.on_delivery_note_cancel(frappe._dict(name=case.dn, is_return=0, items=[frappe._dict(against_sales_order=case.name)]))
		self.assertFalse(frappe.db.exists("Comment", {"reference_doctype": "Sales Order", "reference_name": case.name,
			"content": ["like", f"Delivery Note {case.dn} was cancelled%"]}))


class TestRealLastDelivery(FrappeTestCase):
	"""As the team does it: reserve a free batch on the order's last open line with the
	Batch-wise Reservation Tool, make the note from the order, submit it."""

	def tearDown(self):
		frappe.db.rollback()

	def test_last_delivery_closes_the_work_orders(self):
		from madhav.doc_events import delivery_note as dn
		from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
		from madhav.madhav.doctype.batch_wise_reservation_tool.test_batch_wise_reservation_tool import (
			COMPANY, FG_WAREHOUSES)

		orders = frappe.db.sql(
			"""select so.name from `tabSales Order` so where so.docstatus = 1 and so.company = %(c)s
			and so.status = 'To Deliver and Bill'
			and exists (select 1 from `tabWork Order` wo where wo.sales_order = so.name and wo.docstatus = 1 and wo.status in %(open)s)
			and (select count(*) from `tabSales Order Item` i where i.parent = so.name and i.qty - i.delivered_qty > 0.0005) = 1
			order by so.per_delivered desc limit 40""",
			{"c": COMPANY, "open": OPEN_WORK_ORDER_STATUSES}, pluck=True,
		)
		case = None
		for so in orders:
			line = frappe.db.sql(
				"""select name line, item_code, qty, delivered_qty, quality_required from `tabSales Order Item`
				where parent = %s and qty - delivered_qty > 0.0005""", so, as_dict=True)[0]
			if cint(line.quality_required):
				continue
			short = flt(line.qty - line.delivered_qty, 3)
			allowance = bwrt.get_so_line_allowance(so, line.line)
			for wh in FG_WAREHOUSES:
				for b in bwrt.fetch_available_batches(line.item_code, wh):
					if short <= flt(b["available_qty"]) <= allowance and cint(b["pieces"]) > 0:
						case = (so, line, wh, b)
						break
				if case:
					break
			if case:
				break
		if not case:
			self.skipTest("no order whose last line a free batch can complete")
		so, line, wh, b = case
		before = [r.name for r in open_work_orders(so)]

		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company, t.posting_date, t.sales_order, t.warehouse = COMPANY, today(), so, wh
		t.insert()
		bwrt.add_to_reservation_batches(t.name, so, line.line, line.item_code, line.item_code, b["batch"],
			flt(b["available_qty"], 3), sales_order_item_qty=line.qty, pieces=b["pieces"], warehouse=wh)
		t.reload()
		t.submit()

		frappe.flags.args = None
		d = dn.make_delivery_note_custom(so, kwargs={"for_reserved_stock": True, "selected_sre": [line.line]})
		d.posting_date, d.set_posting_time = today(), 0
		d.items = [i for i in d.items if i.so_detail == line.line]
		for r in d.items:
			r.branch = r.branch or "Rolling Division"
			if r.get("custom_deliver_as_qty") and not flt(r.get("invoice_qty")):
				r.invoice_qty = r.qty  # Deliver as Qty: billing types the Invoice Qty
		d.insert()
		d.submit()

		self.assertIn(frappe.db.get_value("Sales Order", so, "status"), ("To Bill", "Completed"))
		statuses = _wo_statuses(so)
		self.assertTrue(all(statuses[n] == "Closed" for n in before), {n: statuses[n] for n in before})
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Sales Order", "reference_name": so,
			"content": ["like", f"{cod.MARK} {d.name}:%"]}))
