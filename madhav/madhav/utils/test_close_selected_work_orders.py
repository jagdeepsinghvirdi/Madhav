"""MAD-221 (15 Dec 2026): close several Work Orders at once from the list / report view.

The first classes need no data. ``TestOnLocalData`` closes real Work Orders of the site it runs on
(the local production copy) inside a savepoint that is rolled back; each test skips when the data
has no fitting Work Order.
"""
import os
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt

from madhav.madhav.utils import close_work_orders as cwo

MOD = "madhav.madhav.utils.close_work_orders"
ERP_CLOSE = "erpnext.manufacturing.doctype.work_order.work_order.close_work_order"
LIST_JS = os.path.join(os.path.dirname(cwo.__file__), "..", "..", "public", "js_list", "work_order_list.js")


def _wo_row(docstatus=1, status="In Process"):
	return frappe._dict(docstatus=docstatus, status=status)


class TestListAction(unittest.TestCase):
	def test_list_action_calls_close_selected_not_stop_unstop(self):
		"""The old list "Close" called ERPNext's stop_unstop with status Closed, which ERPNext
		refuses ("Work Order status cannot be set to Closed")."""
		js = open(LIST_JS).read()
		self.assertIn("madhav.madhav.utils.close_work_orders.close_selected", js)
		self.assertIn('__("Close selected")', js)
		self.assertNotIn("stop_unstop", js)

	def test_erpnext_stop_unstop_refuses_closed(self):
		"""Why the old action never worked: Stop / Re-open does not accept Closed."""
		from erpnext.manufacturing.doctype.work_order.work_order import validate_status_change

		with self.assertRaises(frappe.ValidationError):
			validate_status_change(frappe._dict(docstatus=1), "Closed", ("Stopped", "Resumed"))
		validate_status_change(frappe._dict(docstatus=1), "Closed", ("Closed",))


class TestSkipReasons(unittest.TestCase):
	def _reason(self, row, permitted=True):
		with patch.object(cwo.frappe.db, "get_value", return_value=row), \
			patch.object(cwo.frappe, "has_permission", return_value=permitted):
			return cwo.skip_reason("WO-1")

	def test_reasons(self):
		self.assertEqual(self._reason(None), "Not found")
		self.assertEqual(self._reason(_wo_row(0, "Draft")), "Draft: not submitted")
		self.assertEqual(self._reason(_wo_row(2, "Cancelled")), "Cancelled")
		self.assertEqual(self._reason(_wo_row(1, "Closed")), "Already Closed")
		self.assertEqual(self._reason(_wo_row(1, "Completed")), "Completed: nothing left to make")
		self.assertEqual(self._reason(_wo_row(1, "In Process"), permitted=False), "You have no permission to close it")

	def test_open_statuses_can_be_closed(self):
		# The form shows Close for a submitted Work Order that is not Closed or Completed.
		for status in ("Not Started", "In Process", "Stopped"):
			self.assertIsNone(self._reason(_wo_row(1, status)), status)


class TestCloseEach(unittest.TestCase):
	def setUp(self):
		self._log = frappe.local.message_log
		frappe.local.message_log = []

	def tearDown(self):
		frappe.local.message_log = self._log

	def _run(self, names, reasons, fail=()):
		calls = []

		def fake_close(name, status):
			calls.append((name, status))
			frappe.msgprint("Work Order has been Closed")
			if name in fail:
				frappe.throw(f"Can not close Work Order. Since JC-1 Job Cards are in Work In Progress state. ({name})")

		with patch(f"{MOD}.skip_reason", side_effect=lambda n: reasons.get(n)), \
			patch(ERP_CLOSE, side_effect=fake_close), \
			patch(f"{MOD}._commit_row") as commit, \
			patch.object(cwo.frappe.db, "savepoint"), \
			patch.object(cwo.frappe.db, "rollback") as rollback:
			out = cwo.close_work_orders(names)
		return out, calls, commit, rollback

	def test_each_closable_one_is_closed_with_erpnext_close_and_committed_on_its_own(self):
		out, calls, commit, rollback = self._run(["WO-1", "WO-2", "WO-3"], {"WO-2": "Already Closed"})
		self.assertEqual(calls, [("WO-1", "Closed"), ("WO-3", "Closed")])
		self.assertEqual(out["closed"], ["WO-1", "WO-3"])
		self.assertEqual(out["skipped"], [{"name": "WO-2", "reason": "Already Closed"}])
		self.assertEqual(commit.call_count, 2)
		rollback.assert_not_called()
		# ERPNext's per-row "Work Order has been Closed" is replaced by one summary.
		self.assertEqual(frappe.local.message_log, [])

	def test_one_failure_does_not_undo_the_others(self):
		out, calls, commit, rollback = self._run(["WO-1", "WO-2", "WO-3"], {}, fail=("WO-2",))
		self.assertEqual(out["closed"], ["WO-1", "WO-3"])
		self.assertEqual(len(out["skipped"]), 1)
		self.assertEqual(out["skipped"][0]["name"], "WO-2")
		self.assertIn("Job Cards are in Work In Progress", out["skipped"][0]["reason"])
		self.assertEqual(commit.call_count, 2)
		# only the failed row is undone, back to its own savepoint
		rollback.assert_called_once_with(save_point="madhav_close_wo")
		self.assertEqual(frappe.local.message_log, [])

	def test_busy_database_is_tried_again(self):
		"""Lock wait timeout / deadlock (another user on the same rows): this row is tried again."""
		tries = []

		def busy_once(name, status):
			tries.append(name)
			if len(tries) == 1:
				raise frappe.QueryTimeoutError("(1205, 'Lock wait timeout exceeded; try restarting transaction')")

		with patch(f"{MOD}.skip_reason", return_value=None), patch(ERP_CLOSE, side_effect=busy_once), \
			patch(f"{MOD}._commit_row") as commit, patch.object(cwo.frappe.db, "savepoint"), \
			patch.object(cwo.frappe.db, "rollback") as rollback, patch.object(cwo.time, "sleep"):
			out = cwo.close_work_orders(["WO-1"])
		self.assertEqual(tries, ["WO-1", "WO-1"])
		self.assertEqual(out["closed"], ["WO-1"])
		rollback.assert_called_once_with()
		commit.assert_called_once()

	def test_still_busy_after_three_tries(self):
		with patch(f"{MOD}.skip_reason", return_value=None), \
			patch(ERP_CLOSE, side_effect=frappe.QueryDeadlockError("deadlock")), \
			patch(f"{MOD}._commit_row") as commit, patch.object(cwo.frappe.db, "savepoint"), \
			patch.object(cwo.frappe.db, "rollback"), patch.object(cwo.time, "sleep"):
			out = cwo.close_work_orders(["WO-1"])
		self.assertEqual(out["skipped"], [{"name": "WO-1", "reason": "The database was busy; try this one again"}])
		commit.assert_not_called()

	def test_duplicates_and_json_input(self):
		out, calls, *_ = self._run('["WO-1", "WO-1", " WO-2 ", ""]', {})
		self.assertEqual([c[0] for c in calls], ["WO-1", "WO-2"])
		self.assertEqual(out["closed"], ["WO-1", "WO-2"])

	def test_summary_lists_closed_count_and_reasons(self):
		html = cwo.summary_html({"closed": ["A", "B"], "skipped": [{"name": "C", "reason": "Already Closed"}]})
		self.assertIn("2 Work Orders closed", html)
		self.assertIn("Not closed (1)", html)
		self.assertIn("/app/work-order/C", html)
		self.assertIn("Already Closed", html)


class TestBackground(unittest.TestCase):
	def test_more_than_threshold_runs_in_background(self):
		names = [f"WO-{i}" for i in range(cwo.BACKGROUND_THRESHOLD + 1)]
		with patch.object(cwo.frappe, "has_permission", return_value=True), \
			patch.object(cwo.frappe, "enqueue", return_value=object()) as enqueue, \
			patch(f"{MOD}.close_work_orders") as inline:
			out = cwo.close_selected(names)
		inline.assert_not_called()
		self.assertEqual(out, {"queued": True, "already_running": False, "count": len(names)})
		kwargs = enqueue.call_args.kwargs
		self.assertEqual(enqueue.call_args.args[0], f"{MOD}.close_in_background")
		self.assertEqual(kwargs["names"], names)
		self.assertTrue(kwargs["deduplicate"])
		self.assertTrue(kwargs["job_id"].startswith("madhav_close_work_orders::"))

	def test_same_selection_already_queued(self):
		names = [f"WO-{i}" for i in range(cwo.BACKGROUND_THRESHOLD + 5)]
		with patch.object(cwo.frappe, "has_permission", return_value=True), \
			patch.object(cwo.frappe, "enqueue", return_value=None):
			out = cwo.close_selected(names)
		self.assertTrue(out["already_running"])
		self.assertFalse(out["queued"])

	def test_up_to_threshold_runs_now(self):
		names = [f"WO-{i}" for i in range(cwo.BACKGROUND_THRESHOLD)]
		with patch.object(cwo.frappe, "has_permission", return_value=True), \
			patch.object(cwo.frappe, "enqueue") as enqueue, \
			patch(f"{MOD}.close_work_orders", return_value={"closed": names, "skipped": []}) as inline:
			out = cwo.close_selected(names)
		enqueue.assert_not_called()
		inline.assert_called_once_with(names)
		self.assertIn("20 Work Orders closed", out["summary"])

	def test_background_job_sends_summary_to_user(self):
		with patch(f"{MOD}.close_work_orders", return_value={"closed": ["A"], "skipped": []}), \
			patch.object(cwo.frappe, "publish_realtime") as pub:
			cwo.close_in_background(["A"])
		event, message = pub.call_args_list[0].args[:2]
		self.assertEqual(event, "msgprint")
		self.assertIn("1 Work Order closed", message["message"])
		self.assertEqual(pub.call_args_list[0].kwargs["user"], frappe.session.user)

	def test_no_selection(self):
		with self.assertRaises(frappe.ValidationError):
			cwo.close_selected([])

	def test_needs_work_order_write(self):
		with patch.object(cwo.frappe, "has_permission", side_effect=frappe.PermissionError):
			with self.assertRaises(frappe.PermissionError):
				cwo.close_selected(["WO-1"])


def _first(sql, *args):
	rows = frappe.db.sql(sql, args)
	return rows[0][0] if rows else None


class TestOnLocalData(unittest.TestCase):
	def setUp(self):
		import madhav.hooks  # noqa: F401  (the web workers load the patches)

		frappe.set_user("Administrator")
		frappe.db.savepoint("close_selected_wo")
		self._mute = frappe.flags.mute_messages
		frappe.flags.mute_messages = True

	def tearDown(self):
		frappe.db.rollback(save_point="close_selected_wo")
		frappe.flags.mute_messages = self._mute
		frappe.set_user("Administrator")

	def _team_filter_wo(self, exclude=()):
		# The team's list: In Process, pending pieces 0, pending qty > 0.
		return _first(
			"""select name from `tabWork Order` where docstatus = 1 and status = 'In Process'
			and ifnull(pending_pcs, 0) = 0 and pending_qty > 0 and ifnull(sales_order_item, '') != ''
			and name not in %s order by modified desc limit 1""",
			tuple(exclude) or ("",),
		)

	def test_mixed_selection_on_real_work_orders(self):
		from madhav.madhav.override.work_order import line_work_order_qty

		in_process = self._team_filter_wo()
		not_started = _first("select name from `tabWork Order` where docstatus = 1 and status = 'Not Started' and ifnull(sales_order_item, '') != '' order by modified desc limit 1")
		completed = _first("select name from `tabWork Order` where docstatus = 1 and status = 'Completed' order by modified desc limit 1")
		closed = _first("select name from `tabWork Order` where docstatus = 1 and status = 'Closed' order by modified desc limit 1")
		cancelled = _first("select name from `tabWork Order` where docstatus = 2 order by modified desc limit 1")
		if not (in_process and not_started and completed and closed):
			self.skipTest("no fitting Work Orders on this site")

		before = {
			n: frappe.db.get_value("Work Order", n, ["status", "qty", "produced_qty", "sales_order_item"], as_dict=True)
			for n in (in_process, not_started, completed, closed)
		}
		so_before = {
			n: flt(frappe.db.get_value("Sales Order Item", before[n].sales_order_item, "work_order_qty"), 3)
			for n in (in_process, not_started)
		}
		names = [in_process, completed, not_started, closed] + ([cancelled] if cancelled else [])
		out = cwo.close_work_orders(names)

		self.assertEqual(out["closed"], [in_process, not_started])
		reasons = {s["name"]: s["reason"] for s in out["skipped"]}
		self.assertEqual(reasons[completed], "Completed: nothing left to make")
		self.assertEqual(reasons[closed], "Already Closed")
		if cancelled:
			self.assertEqual(reasons[cancelled], "Cancelled")

		for n in (in_process, not_started):
			self.assertEqual(frappe.db.get_value("Work Order", n, "status"), "Closed")
			line = before[n].sales_order_item
			# Madhav's on_close_or_cancel recounts the line: the unmade part goes back to plan.
			now = flt(frappe.db.get_value("Sales Order Item", line, "work_order_qty"), 3)
			self.assertEqual(now, line_work_order_qty(line))
			given_back = flt(before[n].qty - min(before[n].produced_qty, before[n].qty), 3)
			self.assertAlmostEqual(so_before[n] - now, given_back, places=3)
		for n in (completed, closed):
			self.assertEqual(frappe.db.get_value("Work Order", n, "status"), before[n].status)

	def test_same_result_as_the_form_close(self):
		"""Closing through the list gives the same Work Order and order line as the form's Close."""
		from erpnext.manufacturing.doctype.work_order.work_order import close_work_order

		a = self._team_filter_wo()
		if not a:
			self.skipTest("no In Process Work Order on this site")
		fields = ["status", "qty", "produced_qty", "sales_order_item"]
		frappe.db.savepoint("form_close")
		close_work_order(a, "Closed")
		via_form = frappe.db.get_value("Work Order", a, fields, as_dict=True)
		line_form = frappe.db.get_value("Sales Order Item", via_form.sales_order_item, ["work_order_qty", "production_plan_qty"], as_dict=True)
		frappe.db.rollback(save_point="form_close")

		self.assertEqual(frappe.db.get_value("Work Order", a, "status"), "In Process")
		out = cwo.close_work_orders([a])
		self.assertEqual(out["closed"], [a])
		via_list = frappe.db.get_value("Work Order", a, fields, as_dict=True)
		line_list = frappe.db.get_value("Sales Order Item", via_list.sales_order_item, ["work_order_qty", "production_plan_qty"], as_dict=True)
		self.assertEqual(via_list, via_form)
		self.assertEqual(line_list, line_form)

	def test_user_without_write_is_skipped_per_work_order(self):
		a = self._team_filter_wo()
		if not a:
			self.skipTest("no In Process Work Order on this site")
		user = _first(
			"""select u.name from `tabUser` u where u.enabled = 1 and u.user_type = 'System User'
			and u.name not in ('Administrator', 'Guest')
			and not exists (select 1 from `tabHas Role` r where r.parent = u.name
				and r.role in ('System Manager', 'Manufacturing Manager', 'Manufacturing User', 'Stock Manager', 'Stock User'))
			limit 1"""
		)
		if not user:
			self.skipTest("no user without Work Order rights")
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			cwo.close_selected([a])
		out = cwo.close_work_orders([a])
		frappe.set_user("Administrator")
		self.assertEqual(out["closed"], [])
		self.assertEqual(out["skipped"][0]["reason"], "You have no permission to close it")
		self.assertEqual(frappe.db.get_value("Work Order", a, "status"), "In Process")
