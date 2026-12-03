"""Team feedback 7 follow-ups (3 Dec 2026):

1. Patch ``flag_rejected_warehouse`` ticks "Is Rejected Warehouse" on
   "Rejected - <abbr>" so the PO Sheet's rejected column counts it.
2. One-time ``close_work_orders_of_delivered_orders``: open Work Orders of
   Completed / To Bill orders are closed too (Closed ones were done before).
3. The Sales Order Close confirmation names the Work Orders it will close
   (``get_close_summary``'s ``work_order_note``).

Tests that use data run on the site's own data (the local production copy)
inside a savepoint that is rolled back; each skips when the data has no fit.
"""
import os
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt

from madhav.madhav.utils import close_sales_order as cso

MOD = "madhav.madhav.utils.close_sales_order"
OPEN = ("Not Started", "In Process", "Stopped")


def _wo(name, status, qty, produced):
	return frappe._dict(name=name, status=status, production_item="FG000873", qty=qty, produced_qty=produced,
		production_plan="PP-1", not_made_qty=flt(max(0, qty - produced), 3))


def _patches_txt():
	import madhav

	return open(os.path.join(os.path.dirname(madhav.__file__), "patches.txt")).read().split()


class _OnData(unittest.TestCase):
	def setUp(self):
		import madhav.hooks  # noqa: F401  (the web workers load the patches)

		frappe.set_user("Administrator")
		frappe.db.savepoint("fb7_small")
		self._mute = frappe.flags.mute_messages
		frappe.flags.mute_messages = True

	def tearDown(self):
		frappe.db.rollback(save_point="fb7_small")
		frappe.flags.mute_messages = self._mute


# 1. Rejected warehouse --------------------------------------------------------

class TestFlagRejectedWarehouse(_OnData):
	def _patch(self):
		from madhav.patches.v1_0 import flag_rejected_warehouse

		return flag_rejected_warehouse

	def test_patch_is_listed(self):
		self.assertIn("madhav.patches.v1_0.flag_rejected_warehouse", _patches_txt())

	def test_ticks_rejected_and_nothing_else_and_is_idempotent(self):
		rejected = frappe.get_all("Warehouse", {"warehouse_name": "Rejected", "is_group": 0}, pluck="name")
		if not rejected:
			self.skipTest("no Rejected warehouse")
		# As on production: unticked.
		for name in rejected:
			frappe.db.set_value("Warehouse", name, "is_rejected_warehouse", 0, update_modified=False)
		before = {w.name: (w.is_rejected_warehouse, w.modified) for w in
			frappe.get_all("Warehouse", fields=["name", "is_rejected_warehouse", "modified"])}

		self._patch().execute()

		after = {w.name: (w.is_rejected_warehouse, w.modified) for w in
			frappe.get_all("Warehouse", fields=["name", "is_rejected_warehouse", "modified"])}
		for name in rejected:
			self.assertEqual(after[name][0], 1, name)
			self.assertEqual(after[name][1], before[name][1], f"{name}: modified must not change")
		changed = {n for n in after if after[n] != before[n]}
		self.assertEqual(changed, set(rejected))
		# The PO Sheet now treats it as rejected.
		from madhav.madhav.report.po_sheet.po_sheet import is_rejected_warehouse

		for name in rejected:
			self.assertTrue(is_rejected_warehouse(name), name)
		# Again: nothing to do.
		self.assertEqual(self._patch().rejected_warehouses(), [])
		self._patch().execute()
		self.assertEqual({w.name: (w.is_rejected_warehouse, w.modified) for w in
			frappe.get_all("Warehouse", fields=["name", "is_rejected_warehouse", "modified"])}, after)

	def test_group_or_other_names_are_not_picked(self):
		with patch.object(frappe, "get_all", return_value=[]) as get_all:
			self._patch().rejected_warehouses()
		filters = get_all.call_args.kwargs["filters"]
		self.assertEqual(filters["warehouse_name"], "Rejected")
		self.assertEqual(filters["is_group"], 0)


# 2. One-time close: Completed / To Bill ---------------------------------------

class TestCloseWorkOrdersOfDeliveredOrders(unittest.TestCase):
	def test_patch_is_listed_after_the_closed_one(self):
		lines = _patches_txt()
		self.assertIn("madhav.patches.v1_0.close_work_orders_of_delivered_orders", lines)
		self.assertLess(lines.index("madhav.patches.v1_0.close_work_orders_of_closed_orders"),
			lines.index("madhav.patches.v1_0.close_work_orders_of_delivered_orders"))

	def test_dry_run_looks_at_completed_and_to_bill_only(self):
		with patch.object(cso.frappe.db, "sql_list", return_value=["SO-1"]) as sql, \
			patch(f"{MOD}.open_work_orders", return_value=[_wo("WO-1", "Not Started", 2.263, 0)]), \
			patch(f"{MOD}.close_work_orders_on_close") as close_wos:
			out = cso.close_work_orders_of_delivered_orders(dry_run=True)
		close_wos.assert_not_called()
		self.assertEqual(set(sql.call_args.args[1]["order_statuses"]), {"Completed", "To Bill"})
		self.assertEqual((out.orders, out.work_orders, out.not_made_qty, out.by_status), (1, 1, 2.263, {"Not Started": 1}))

	def test_real_run_closes_with_its_own_comment(self):
		with patch.object(cso.frappe.db, "sql_list", return_value=["SO-1"]), \
			patch(f"{MOD}.open_work_orders", return_value=[_wo("WO-1", "In Process", 5, 1)]), \
			patch(f"{MOD}.close_work_orders_on_close") as close_wos:
			cso.close_work_orders_of_delivered_orders(dry_run=False)
		close_wos.assert_called_once()
		self.assertEqual(close_wos.call_args.args[0].name, "SO-1")
		self.assertFalse(close_wos.call_args.kwargs["message"])
		self.assertIn("fully delivered", close_wos.call_args.kwargs["heading"])

	def test_closed_one_time_is_unchanged(self):
		with patch.object(cso.frappe.db, "sql_list", return_value=[]) as sql:
			cso.close_work_orders_of_closed_orders(dry_run=True)
		self.assertEqual(tuple(sql.call_args.args[1]["order_statuses"]), ("Closed",))


def _open_wos_by_order_status():
	return {(r[0], r[1]): r[2] for r in frappe.db.sql(
		"""select so.status, wo.name, wo.status from `tabWork Order` wo
		join `tabSales Order` so on so.name = wo.sales_order
		where wo.docstatus = 1 and so.docstatus = 1 and wo.status in %s""", (OPEN,))}


class TestDeliveredOrdersOnLocalData(_OnData):
	def test_closes_open_work_orders_of_completed_and_to_bill_orders_only(self):
		before = _open_wos_by_order_status()
		targets = {wo for (st, wo) in before if st in ("Completed", "To Bill")}
		if not targets:
			self.skipTest("no open Work Order on a Completed / To Bill order")
		made = {w.name: flt(w.produced_qty) for w in
			frappe.get_all("Work Order", {"name": ["in", list(targets)]}, ["name", "produced_qty"])}
		orders = set(frappe.get_all("Work Order", {"name": ["in", list(targets)]}, pluck="sales_order"))

		out = cso.close_work_orders_of_delivered_orders(dry_run=False)

		self.assertEqual(out.work_orders, len(targets))
		for wo in targets:
			status, produced = frappe.db.get_value("Work Order", wo, ["status", "produced_qty"])
			self.assertEqual(status, "Closed", wo)
			self.assertEqual(flt(produced), made[wo], wo)
		# Open Work Orders of orders still to deliver stay open.
		after = _open_wos_by_order_status()
		self.assertEqual(after, {k: v for k, v in before.items() if k[1] not in targets})
		for so in orders:
			self.assertTrue(frappe.db.exists("Comment", {"reference_name": so, "content": ["like", "%fully delivered%"]}), so)
		# Again: nothing left.
		self.assertEqual(cso.close_work_orders_of_delivered_orders(dry_run=True).work_orders, 0)


# 3. Close confirmation names the Work Orders ----------------------------------

class TestCloseNote(unittest.TestCase):
	def test_note_counts_in_production_and_not_made(self):
		rows = [_wo("WO-1", "In Process", 2, 1.2), _wo("WO-2", "Not Started", 1, 0), _wo("WO-3", "Stopped", 0.6, 0)]
		self.assertEqual(cso.work_order_close_note(rows),
			"3 Work Orders will be closed (1 in production; 2.4 t not made yet).")

	def test_one_work_order(self):
		self.assertEqual(cso.work_order_close_note([_wo("WO-1", "Not Started", 2.263, 0)]),
			"1 Work Order will be closed (2.263 t not made yet).")

	def test_nothing_left_to_make(self):
		self.assertEqual(cso.work_order_close_note([_wo("WO-1", "Not Started", 1, 1)]), "1 Work Order will be closed.")

	def test_no_work_orders_no_note(self):
		self.assertEqual(cso.work_order_close_note([]), "")

	def test_summary_carries_the_note(self):
		plan = frappe._dict(target="For Mill (EXTRA) - MUPL", reservations=[], moves=[], unreserve_only=[])
		rows = [_wo("WO-1", "In Process", 20, 14.65), _wo("WO-2", "Not Started", 5, 0)]
		with patch.object(cso.frappe, "has_permission"), patch(f"{MOD}.plan_release", return_value=plan), \
			patch(f"{MOD}.open_work_orders", return_value=rows):
			out = cso.get_close_summary("SO-1")
		self.assertEqual(out["work_order_note"], "2 Work Orders will be closed (1 in production; 10.35 t not made yet).")
		with patch.object(cso.frappe, "has_permission"), patch(f"{MOD}.plan_release", return_value=plan), \
			patch(f"{MOD}.open_work_orders", return_value=[]):
			self.assertEqual(cso.get_close_summary("SO-1")["work_order_note"], "")


class TestCloseNoteOnLocalData(_OnData):
	def test_summary_of_a_real_open_order(self):
		row = frappe.db.sql(
			"""select so.name, count(*), sum(wo.status = 'In Process') from `tabSales Order` so
			join `tabWork Order` wo on wo.sales_order = so.name
			where so.docstatus = 1 and so.status = 'To Deliver and Bill' and wo.docstatus = 1
				and wo.status in %s
			group by so.name order by so.creation desc limit 1""", (OPEN,))
		if not row:
			self.skipTest("no open order with open Work Orders")
		name, count, in_process = row[0][0], int(row[0][1]), int(row[0][2] or 0)
		out = cso.get_close_summary(name)
		self.assertEqual(out["work_orders"], count)
		expected = "1 Work Order will be closed" if count == 1 else f"{count} Work Orders will be closed"
		self.assertTrue(out["work_order_note"].startswith(expected), out["work_order_note"])
		if in_process:
			self.assertIn(f"{in_process} in production", out["work_order_note"])


# 4. Planned Qty (Production Plan) is hidden on Work Order ---------------------

class TestPlannedQtyFieldHidden(unittest.TestCase):
	def test_fixture_hides_the_field_and_keeps_it(self):
		import json

		import madhav

		path = os.path.join(os.path.dirname(madhav.__file__), "fixtures", "custom_field.json")
		field = [f for f in json.load(open(path)) if f["name"] == "Work Order-planned_qty_from_pp"]
		self.assertEqual(len(field), 1)
		self.assertEqual((field[0]["hidden"], field[0]["fieldtype"], field[0]["read_only"]), (1, "Float", 1))
