"""Team feedback 7 "SO 1" and answer Q3 (3 Dec 2026): "If a sale order is
closed, its pending Work Orders should be closed".

The first two classes need no data. ``TestOnLocalData`` closes real orders of
the site it runs on (the local production copy) inside a savepoint that is
rolled back; each test skips when the data has no fitting order.
"""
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


class TestCloseCallsWorkOrderClose(unittest.TestCase):
	def test_order_close_also_closes_its_work_orders(self):
		so = frappe._dict(name="SO-1")
		with patch(f"{MOD}.release_and_move_on_close") as release, \
			patch(f"{MOD}.close_work_orders_on_close") as close_wos:
			cso.validate_no_reserved_stock(so)
		release.assert_called_once_with(so)
		close_wos.assert_called_once_with(so)

	def test_each_open_work_order_is_closed_once_with_one_comment(self):
		rows = [_wo("WO-1", "In Process", 20, 14.65), _wo("WO-2", "Not Started", 5, 0), _wo("WO-3", "Stopped", 3, 1)]
		inserted = []
		with patch(f"{MOD}.open_work_orders", return_value=rows), \
			patch(f"{MOD}._close_work_order") as close_one, \
			patch(f"{MOD}._drafts_on", return_value=["MAT-STE-1"]), \
			patch.object(cso.frappe, "get_doc", side_effect=lambda d: inserted.append(d) or frappe._dict(insert=lambda **k: None)), \
			patch.object(cso.frappe, "msgprint") as msg:
			names = cso.close_work_orders_on_close(frappe._dict(name="SO-1"))
		self.assertEqual(names, ["WO-1", "WO-2", "WO-3"])
		self.assertEqual([c.args[0] for c in close_one.call_args_list], names)
		self.assertEqual(len(inserted), 1)
		self.assertIn("3 open Work Orders closed", inserted[0]["content"])
		self.assertIn("MAT-STE-1", inserted[0]["content"])
		self.assertIn("12.35", msg.call_args.args[0])  # 5.35 + 5 + 2 t not made

	def test_order_without_work_orders_closes_as_before(self):
		with patch(f"{MOD}.open_work_orders", return_value=[]), \
			patch(f"{MOD}._close_work_order") as close_one, \
			patch.object(cso.frappe, "get_doc") as get_doc, \
			patch.object(cso.frappe, "msgprint") as msg:
			self.assertEqual(cso.close_work_orders_on_close(frappe._dict(name="SO-1")), [])
		close_one.assert_not_called()
		get_doc.assert_not_called()
		msg.assert_not_called()

	def test_close_summary_counts_work_orders(self):
		plan = frappe._dict(target="For Mill (EXTRA) - MUPL", reservations=[], moves=[], unreserve_only=[])
		rows = [_wo("WO-1", "In Process", 20, 14.65), _wo("WO-2", "Not Started", 5, 0)]
		with patch.object(cso.frappe, "has_permission"), patch(f"{MOD}.plan_release", return_value=plan), \
			patch(f"{MOD}.open_work_orders", return_value=rows):
			out = cso.get_close_summary("SO-1")
		self.assertEqual((out["work_orders"], out["work_orders_in_process"], out["work_order_not_made_qty"]), (2, 1, 10.35))

	def test_one_time_dry_run_changes_nothing(self):
		with patch.object(cso.frappe.db, "sql_list", return_value=["SO-1", "SO-2"]), \
			patch(f"{MOD}.open_work_orders", side_effect=[[_wo("WO-1", "In Process", 20, 14.65)], [_wo("WO-2", "Not Started", 5, 0)]]), \
			patch(f"{MOD}.close_work_orders_on_close") as close_wos:
			out = cso.close_work_orders_of_closed_orders(dry_run=True)
		close_wos.assert_not_called()
		self.assertEqual((out.orders, out.work_orders, out.not_made_qty), (2, 2, 10.35))
		self.assertEqual(out.by_status, {"In Process": 1, "Not Started": 1})


class TestCloseOneWorkOrder(unittest.TestCase):
	def test_uses_erpnext_close_and_skips_user_permission(self):
		class WO:
			name, status = "WO-1", "In Process"
			calls = []

			def get(self, key):
				return []

			def update_status(self, status):
				self.calls.append(("update_status", status))

			def on_close_or_cancel(self):
				self.calls.append(("on_close_or_cancel",))

			def notify_update(self):
				pass

			def check_permission(self, *a):
				raise AssertionError("closing the order must not need Work Order write permission")

		wo = WO()
		with patch.object(cso.frappe, "get_doc", return_value=wo):
			cso._close_work_order("WO-1")
		self.assertEqual(wo.calls, [("update_status", "Closed"), ("on_close_or_cancel",)])


def _open_order(with_wo=True, max_reservations=40, exclude=(), min_open=1):
	count = "(select count(*) from `tabWork Order` wo where wo.sales_order = so.name and wo.docstatus = 1 and wo.status in ('In Process', 'Not Started'))"
	cond = f"{count} >= {int(min_open)}" if with_wo else f"{count} = 0 and not exists (select 1 from `tabWork Order` w2 where w2.sales_order = so.name)"
	rows = frappe.db.sql(
		f"""select so.name from `tabSales Order` so
		where so.docstatus = 1 and so.status = 'To Deliver and Bill'
			and {cond}
			and (select count(*) from `tabStock Reservation Entry` sre where sre.voucher_no = so.name
				and sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')) <= %s
			and so.name not in %s
		order by so.creation desc limit 1""",
		(max_reservations, tuple(exclude) or ("",)),
	)
	return rows[0][0] if rows else None


def _wo_state(sales_order):
	return {w.name: w for w in frappe.get_all("Work Order", {"sales_order": sales_order, "docstatus": 1},
		["name", "status", "qty", "produced_qty", "sales_order_item"])}


class TestOnLocalData(unittest.TestCase):
	def setUp(self):
		import madhav.hooks  # noqa: F401  (the web workers load the patches)

		frappe.set_user("Administrator")
		frappe.db.savepoint("so_close_wo")
		self._mute = frappe.flags.mute_messages
		frappe.flags.mute_messages = True

	def tearDown(self):
		frappe.db.rollback(save_point="so_close_wo")
		frappe.flags.mute_messages = self._mute

	def _close(self, name):
		so = frappe.get_doc("Sales Order", name)
		so.update_status("Closed")
		return so

	def test_close_closes_open_work_orders_and_keeps_what_was_made(self):
		name = _open_order()
		if not name:
			self.skipTest("no open order with open Work Orders")
		before = _wo_state(name)
		lines = {w.sales_order_item for w in before.values() if w.sales_order_item}
		self._close(name)
		after = _wo_state(name)
		self.assertEqual(frappe.db.get_value("Sales Order", name, "status"), "Closed")
		for wo, b in before.items():
			a = after[wo]
			self.assertEqual(flt(a.produced_qty), flt(b.produced_qty), wo)
			self.assertEqual(flt(a.qty), flt(b.qty), wo)
			self.assertEqual(a.status, "Closed" if b.status in OPEN else b.status, wo)
		# The order line's Work Order qty counts a closed Work Order only for what it made.
		for line in lines:
			wos = [w for w in after.values() if w.sales_order_item == line]
			expected = sum(min(flt(w.produced_qty), flt(w.qty)) if w.status == "Closed" else flt(w.qty) for w in wos)
			self.assertAlmostEqual(flt(frappe.db.get_value("Sales Order Item", line, "work_order_qty")), expected, places=3)
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": name, "content": ["like", "%open Work Orders closed%"]}))

	def test_reopen_does_not_reopen_and_close_again_is_quiet(self):
		name = _open_order()
		if not name:
			self.skipTest("no open order with open Work Orders")
		self._close(name)
		closed = _wo_state(name)
		self.assertFalse([w for w in closed.values() if w.status in OPEN])
		so = frappe.get_doc("Sales Order", name)
		so.update_status("Draft")
		self.assertNotEqual(frappe.db.get_value("Sales Order", name, "status"), "Closed")
		self.assertEqual(_wo_state(name), closed)
		comments = frappe.db.count("Comment", {"reference_name": name, "content": ["like", "%open Work Orders closed%"]})
		self._close(name)
		self.assertEqual(frappe.db.get_value("Sales Order", name, "status"), "Closed")
		self.assertEqual(
			frappe.db.count("Comment", {"reference_name": name, "content": ["like", "%open Work Orders closed%"]}), comments
		)

	def test_order_without_work_orders(self):
		name = _open_order(with_wo=False)
		if not name:
			self.skipTest("no open order without Work Orders")
		self._close(name)
		self.assertEqual(frappe.db.get_value("Sales Order", name, "status"), "Closed")

	def test_other_order_on_the_same_production_plan_is_untouched(self):
		pair = frappe.db.sql(
			"""select wo.production_plan, group_concat(distinct wo.sales_order) from `tabWork Order` wo
			join `tabSales Order` so on so.name = wo.sales_order
			where wo.docstatus = 1 and wo.status in ('Not Started', 'In Process')
				and so.status = 'To Deliver and Bill' and ifnull(wo.production_plan, '') != ''
			group by wo.production_plan having count(distinct wo.sales_order) >= 2 limit 1"""
		)
		if not pair:
			self.skipTest("no Production Plan shared by two open orders")
		pp, orders = pair[0][0], pair[0][1].split(",")
		mine, other = orders[0], orders[1]
		other_before = _wo_state(other)
		other_lines = frappe.get_all("Sales Order Item", {"parent": other}, ["name", "work_order_qty", "work_order_pieces"])
		pp_before = frappe.db.get_value("Production Plan", pp, ["docstatus", "status"])
		self._close(mine)
		self.assertTrue(all(w.status == "Closed" for w in _wo_state(mine).values() if w.status not in ("Completed",)))
		self.assertEqual(_wo_state(other), other_before)
		self.assertEqual(frappe.get_all("Sales Order Item", {"parent": other}, ["name", "work_order_qty", "work_order_pieces"]), other_lines)
		self.assertEqual(frappe.db.get_value("Production Plan", pp, ["docstatus", "status"])[0], pp_before[0])

	def test_failure_midway_leaves_nothing_closed(self):
		name = _open_order(min_open=2)
		if not name:
			self.skipTest("no open order with open Work Orders")
		before = _wo_state(name)
		if sum(1 for w in before.values() if w.status in OPEN) < 2:
			self.skipTest("order needs two open Work Orders")
		real, calls = cso._close_work_order, []

		def fail_on_second(wo_name):
			calls.append(wo_name)
			if len(calls) == 2:
				frappe.throw("boom")
			return real(wo_name)

		frappe.db.savepoint("midway")
		with patch(f"{MOD}._close_work_order", side_effect=fail_on_second):
			with self.assertRaises(frappe.ValidationError):
				self._close(name)
		# As a failed request does: everything since the click is rolled back.
		frappe.db.rollback(save_point="midway")
		self.assertEqual(_wo_state(name), before)
		self.assertNotEqual(frappe.db.get_value("Sales Order", name, "status"), "Closed")

	def test_draft_stock_entry_on_in_process_work_order(self):
		wo_name = frappe.db.sql(
			"""select wo.name from `tabWork Order` wo join `tabSales Order` so on so.name = wo.sales_order
			where wo.docstatus = 1 and wo.status = 'In Process' and so.status = 'To Deliver and Bill'
				and (select count(*) from `tabStock Reservation Entry` sre where sre.voucher_no = so.name
					and sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')) <= 40
			order by wo.creation desc limit 1"""
		)
		if not wo_name:
			self.skipTest("no In Process Work Order on an open order")
		wo = frappe.get_doc("Work Order", wo_name[0][0])
		se = frappe.new_doc("Stock Entry")
		se.stock_entry_type = se.purpose = "Material Transfer for Manufacture"
		se.company, se.work_order = wo.company, wo.name
		se.from_bom, se.bom_no, se.fg_completed_qty = 1, wo.bom_no, 1
		se.append("items", {"item_code": wo.production_item, "qty": 1, "s_warehouse": wo.fg_warehouse,
			"t_warehouse": wo.wip_warehouse or wo.fg_warehouse, "allow_zero_valuation_rate": 1})
		se.flags.ignore_validate = se.flags.ignore_mandatory = se.flags.ignore_links = True
		se.insert(ignore_permissions=True)
		self._close(wo.sales_order)
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "Closed")
		self.assertEqual(frappe.db.get_value("Stock Entry", se.name, "docstatus"), 0)
		self.assertIn(se.name, cso._drafts_on([wo.name]))
		comment = frappe.get_all("Comment", {"reference_name": wo.sales_order, "content": ["like", "%open Work Orders closed%"]},
			pluck="content")
		self.assertIn(se.name, comment[0])
