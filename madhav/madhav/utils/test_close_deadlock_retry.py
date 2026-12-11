# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""8 Dec 2026, 11:00 on live (Error Log 2mm3cproe7): two users closing orders at once wrote
the same Bin rows and MariaDB stopped one Close with "Deadlock found". The Close is now tried
again (form and list), and every Close writes the Bin rows in item / warehouse order."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.selling.doctype.sales_order import sales_order as erpnext_so
from madhav.madhav.utils import close_sales_order as cso


def _deadlock_once(real):
	calls = []

	def run(*a, **k):
		calls.append(a)
		if len(calls) == 1:
			frappe.msgprint("from the try that deadlocked")
			raise frappe.QueryDeadlockError("(1213, 'Deadlock found when trying to get lock')")
		return real(*a, **k)

	return run, calls


def _open_order_with_reservations():
	# Not an order with a reservation delivered in full but left "Partially
	# Delivered" (3 on live, 12 Dec 2026, e.g. MAT-SRE-2026-04335 of
	# MU-SO26-00574): Close has nothing to release on it, so it stays listed.
	return frappe.db.sql(
		"""select so.name from `tabSales Order` so
		where so.docstatus = 1 and so.status = 'To Deliver and Bill'
			and (select count(*) from `tabStock Reservation Entry` sre where sre.voucher_no = so.name
				and sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')) > 1
			and not exists (select 1 from `tabStock Reservation Entry` sre where sre.voucher_no = so.name
				and sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')
				and sre.delivered_qty >= sre.reserved_qty)
		order by so.modified desc limit 1""",
		pluck=True,
	)


class TestCloseTriedAgainAfterDeadlock(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.local.message_log = []

	def test_overrides_are_registered(self):
		hooks = frappe.get_hooks("override_whitelisted_methods")
		self.assertEqual(hooks["erpnext.selling.doctype.sales_order.sales_order.update_status"],
			["madhav.madhav.utils.close_sales_order.update_status"])
		self.assertEqual(hooks["erpnext.selling.doctype.sales_order.sales_order.close_or_unclose_sales_orders"],
			["madhav.madhav.utils.close_sales_order.close_or_unclose_sales_orders"])

	def test_real_close_goes_through_on_the_second_try(self):
		orders = _open_order_with_reservations()
		if not orders:
			self.skipTest("no open order with reservations")
		so = orders[0]
		run, calls = _deadlock_once(erpnext_so.update_status)
		with patch.object(erpnext_so, "update_status", side_effect=run), patch.object(cso.time, "sleep") as sleep:
			cso.update_status("Closed", so)
		self.assertEqual(len(calls), 2)
		sleep.assert_called_once()
		self.assertEqual(frappe.db.get_value("Sales Order", so, "status"), "Closed")
		self.assertFalse(cso._open_reservations(so))
		msgs = " ".join(str(m) for m in frappe.local.message_log)
		self.assertNotIn("from the try that deadlocked", msgs)

	def test_list_close_goes_through_on_the_second_try(self):
		orders = _open_order_with_reservations()
		if not orders:
			self.skipTest("no open order with reservations")
		run, calls = _deadlock_once(erpnext_so.close_or_unclose_sales_orders)
		with patch.object(erpnext_so, "close_or_unclose_sales_orders", side_effect=run), patch.object(cso.time, "sleep"):
			cso.close_or_unclose_sales_orders(frappe.as_json(orders), "Closed")
		self.assertEqual(len(calls), 2)
		self.assertEqual(frappe.db.get_value("Sales Order", orders[0], "status"), "Closed")

	def test_gives_up_after_three_tries(self):
		with patch.object(erpnext_so, "update_status", side_effect=frappe.QueryDeadlockError("x")) as up, \
				patch.object(cso.time, "sleep"):
			with self.assertRaises(frappe.QueryDeadlockError):
				cso.update_status("Closed", "SO-X")
		self.assertEqual(up.call_count, cso.DEADLOCK_TRIES)

	def test_other_errors_and_other_statuses_are_not_tried_again(self):
		with patch.object(erpnext_so, "update_status", side_effect=frappe.ValidationError("no")) as up:
			with self.assertRaises(frappe.ValidationError):
				cso.update_status("Closed", "SO-X")
		self.assertEqual(up.call_count, 1)
		with patch.object(erpnext_so, "update_status", side_effect=frappe.QueryDeadlockError("x")) as up:
			with self.assertRaises(frappe.QueryDeadlockError):
				cso.update_status("On Hold", "SO-X")
		self.assertEqual(up.call_count, 1)
		with patch.object(erpnext_so, "close_or_unclose_sales_orders", return_value=None) as up:
			cso.close_or_unclose_sales_orders("[]", "Draft")
		up.assert_called_once_with("[]", "Draft")


class TestCloseWritesInOneOrder(FrappeTestCase):
	def test_reservations_and_moves_in_item_warehouse_order(self):
		orders = frappe.db.sql(
			"""select voucher_no from `tabStock Reservation Entry` where voucher_type = 'Sales Order'
			and docstatus = 1 and status not in ('Delivered', 'Cancelled')
			group by voucher_no having count(distinct item_code) > 2 limit 5""",
			pluck=True,
		)
		if not orders:
			self.skipTest("no order with reservations on several items")
		for so in orders:
			rows = cso._open_reservations(so)
			keys = [(r.item_code, r.warehouse) for r in rows]
			self.assertEqual(keys, sorted(keys), so)
			moves = cso.plan_release(so).moves
			mkeys = [(m.item_code, m.warehouse, m.batch_no) for m in moves]
			self.assertEqual(mkeys, sorted(mkeys), so)
