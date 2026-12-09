# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 11, 3.1 (8 Dec 2026, live): MU-SO26-00459 would not close.

Close said "Sales Order MU-SO26-00459 has reserved stock. Unreserve it before closing." (ERPNext's
own check: the worker had not loaded the patch in hooks.py). Unreserving then failed on
MAT-SRE-2026-03224, which Delivery Note DCA/26-27/1445 delivered in part. With the patch loaded,
Close still failed: the order has no cost center, so the move to For Mill (EXTRA) was refused.

Real orders of the local copy; every test rolls back.
"""

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe import _
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from erpnext.selling.doctype.sales_order.sales_order import SalesOrder
from madhav.madhav.utils import close_sales_order as cso
from madhav.madhav.utils.reservation_release_log import ORDER_CLOSED

TEAM_ORDER = "MU-SO26-00459"
OPEN_STATUSES = ("To Deliver and Bill", "To Deliver")


def _erpnext_check(self):
	"""ERPNext's own SalesOrder.validate_no_reserved_stock: what a worker without the patch runs."""
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import has_reserved_stock

	if has_reserved_stock(self.doctype, self.name):
		frappe.throw(
			_("Sales Order {0} has reserved stock. Unreserve it before closing.").format(frappe.bold(self.name))
		)


def _shaped_orders():
	"""Open orders like MU-SO26-00459: a reservation partly delivered by a submitted Delivery Note
	and one with nothing delivered, both on batches. The team's order first."""
	rows = frappe.db.sql(
		"""select so.name from `tabSales Order` so
		where so.docstatus = 1 and so.status in %(open)s
			and exists (select 1 from `tabStock Reservation Entry` p
				join `tabDelivery Note Item` dni on dni.so_detail = p.voucher_detail_no and dni.docstatus = 1
				where p.voucher_no = so.name and p.docstatus = 1 and p.status = 'Partially Delivered'
					and p.reservation_based_on = 'Serial and Batch')
			and exists (select 1 from `tabStock Reservation Entry` u where u.voucher_no = so.name
				and u.docstatus = 1 and u.delivered_qty = 0 and u.status in ('Reserved', 'Partially Reserved')
				and u.reservation_based_on = 'Serial and Batch')
		order by so.name = %(team)s desc, so.modified desc limit 5""",
		{"open": OPEN_STATUSES, "team": TEAM_ORDER},
		pluck=True,
	)
	return [so for so in rows if cso.plan_release(so).moves]


def _sres(so):
	return {
		r.name: r
		for r in frappe.get_all(
			"Stock Reservation Entry",
			filters={"voucher_type": "Sales Order", "voucher_no": so},
			fields=["name", "status", "docstatus", "reserved_qty", "delivered_qty"],
		)
	}


def _close_moves(so):
	return frappe.get_all(
		"Stock Entry",
		filters={"docstatus": 1, "remarks": ["like", f"Reserved stock of Sales Order {so},%"]},
		fields=["name", "branch"],
	)


class _RealOrderCase(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.flags.mute_emails = True
		orders = _shaped_orders()
		if not orders:
			self.skipTest("no open order with partly delivered and undelivered reservations")
		self.so = orders[0]

	def tearDown(self):
		frappe.db.rollback()
		frappe.local.message_log = []


class TestCloseInWorkerWithoutHooksPatch(_RealOrderCase):
	"""A worker that read the hooks from the cache never imported hooks.py: SalesOrder still has
	ERPNext's check. Close (form) and Close (list) must still release and close."""

	def setUp(self):
		super().setUp()
		self.patched = SalesOrder.validate_no_reserved_stock
		SalesOrder.validate_no_reserved_stock = _erpnext_check

	def tearDown(self):
		SalesOrder.validate_no_reserved_stock = self.patched
		super().tearDown()

	def test_form_close(self):
		cso.update_status("Closed", self.so)
		self.assertEqual(frappe.db.get_value("Sales Order", self.so, "status"), "Closed")
		self.assertFalse(cso._open_reservations(self.so))

	def test_list_close(self):
		cso.close_or_unclose_sales_orders(json.dumps([self.so]), "Closed")
		self.assertEqual(frappe.db.get_value("Sales Order", self.so, "status"), "Closed")
		self.assertFalse(cso._open_reservations(self.so))

	def test_hold_and_reopen_leave_the_class_alone(self):
		cso.update_status("On Hold", self.so)
		self.assertIs(SalesOrder.validate_no_reserved_stock, _erpnext_check)


class TestCloseOrderWithoutCostCenter(_RealOrderCase):
	def setUp(self):
		super().setUp()
		# MU-SO26-00459 has neither; blank them on a stand-in order (rolled back).
		frappe.db.set_value("Sales Order", self.so, {"cost_center": None, "branch": None}, update_modified=False)
		frappe.db.sql("update `tabSales Order Item` set cost_center = null where parent = %s", self.so)

	def test_closes_and_releases_only_the_undelivered_part(self):
		before = _sres(self.so)
		plan = cso.plan_release(self.so)
		cso.update_status("Closed", self.so)
		self.assertEqual(frappe.db.get_value("Sales Order", self.so, "status"), "Closed")

		after = _sres(self.so)
		for r in plan.reservations:
			if flt(r.delivered_qty) > cso.QTY_EPSILON:
				# delivered part stays (the Delivery Note links to it), the rest is released
				self.assertEqual(after[r.name].docstatus, 1, r.name)
				self.assertEqual(after[r.name].status, "Delivered", r.name)
				self.assertAlmostEqual(flt(after[r.name].reserved_qty), flt(r.delivered_qty), 3)
			else:
				self.assertEqual(after[r.name].docstatus, 2, r.name)
		for name, r in before.items():
			if r.status == "Delivered":
				self.assertEqual(after[name], r)

		moves = _close_moves(self.so)
		self.assertEqual(len(moves), 1)
		rows = frappe.get_all("Stock Entry Detail", filters={"parent": moves[0].name}, fields=["cost_center", "qty"])
		self.assertTrue(rows and all(r.cost_center for r in rows), rows)
		self.assertAlmostEqual(sum(flt(r.qty) for r in rows), sum(flt(m.qty) for m in plan.moves), 3)

		logged = frappe.get_all(
			"Reservation Release Log",
			filters={"source_doctype": "Sales Order", "source_name": self.so, "reason": ORDER_CLOSED},
			fields=["stock_reservation_entry", "released"],
		)
		self.assertEqual({r.stock_reservation_entry for r in logged}, {r.name for r in plan.reservations})
		self.assertAlmostEqual(sum(flt(r.released) for r in logged), sum(flt(r.open_qty) for r in plan.reservations), 3)

	def test_kept_part_has_the_delivered_bars(self):
		partly = [r for r in cso.plan_release(self.so).reservations if flt(r.delivered_qty) > cso.QTY_EPSILON]
		expected = {}
		for r in partly:
			for e in frappe.get_all("Serial and Batch Entry", filters={"parent": r.name},
					fields=["name", "qty", "delivered_qty", "pieces"]):
				if flt(e.qty) - flt(e.delivered_qty) > cso.QTY_EPSILON:
					open_pieces = cint(round(flt(e.pieces) * (flt(e.qty) - flt(e.delivered_qty)) / flt(e.qty)))
					expected[e.name] = (flt(e.delivered_qty, 3), cint(flt(e.pieces)) - open_pieces)
		cso.update_status("Closed", self.so)
		for name, (qty, pieces) in expected.items():
			e = frappe.db.get_value("Serial and Batch Entry", name, ["qty", "pieces"], as_dict=True)
			self.assertEqual((flt(e.qty, 3), cint(flt(e.pieces))), (qty, pieces), name)


class TestMoveCostCenter(FrappeTestCase):
	def _move(self, so):
		plan = frappe._dict(target="For Mill (EXTRA) - MUPL", moves=[frappe._dict(
			item_code="FG000873", warehouse="Finished Goods RD - MUPL", batch_no="B-1", qty=1.0, pieces=5,
			length=8.43, section_weight=19.72)])
		se = MagicMock(meta=MagicMock(has_field=lambda f: True), items=[])
		se.append.side_effect = lambda t, row: se.items.append(row)
		with patch.object(cso.frappe, "new_doc", return_value=se), \
				patch("madhav.madhav.utils.qc_line.move_dimensions", return_value=("Batch CC - MUPL", "Batch Branch")) as md:
			cso._move_to_for_mill(so, plan)
		return se, md

	def test_order_cost_center_first(self):
		se, md = self._move(frappe._dict(name="SO-1", company="C", cost_center="SO CC", branch="SO Branch", items=[]))
		self.assertEqual((se.items[0]["cost_center"], se.items[0]["branch"]), ("SO CC", "SO Branch"))
		md.assert_not_called()

	def test_line_then_batch(self):
		so = frappe._dict(name="SO-1", company="C", cost_center=None, branch=None,
			items=[frappe._dict(cost_center=None), frappe._dict(cost_center="Line CC")])
		se, md = self._move(so)
		self.assertEqual((se.items[0]["cost_center"], se.items[0]["branch"]), ("Line CC", "Batch Branch"))
		so.items = []
		se, md = self._move(so)
		self.assertEqual((se.items[0]["cost_center"], se.items[0]["branch"]), ("Batch CC - MUPL", "Batch Branch"))


class TestAroundClose(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.flags.mute_emails = True

	def tearDown(self):
		frappe.db.rollback()
		frappe.local.message_log = []

	def _order(self, where):
		rows = frappe.db.sql(
			f"""select so.name from `tabSales Order` so where so.docstatus = 1 and so.status in %(open)s
			and ifnull(so.cost_center, '') != '' and {where} order by so.modified desc limit 1""",
			{"open": OPEN_STATUSES},
			pluck=True,
		)
		if not rows:
			self.skipTest("no such order")
		return rows[0]

	def test_close_reopen_close_again(self):
		orders = _shaped_orders()
		if not orders:
			self.skipTest("no shaped order")
		so = orders[0]
		cso.update_status("Closed", so)
		closed = _sres(so)
		cso.update_status("Draft", so)
		self.assertIn(frappe.db.get_value("Sales Order", so, "status"), OPEN_STATUSES)
		self.assertEqual(_sres(so), closed)  # nothing comes back reserved
		cso.update_status("Closed", so)
		self.assertEqual(frappe.db.get_value("Sales Order", so, "status"), "Closed")
		self.assertEqual(len(_close_moves(so)), 1)  # the second Close had nothing to move

	def test_only_delivered_reservations(self):
		so = self._order(
			"""exists (select 1 from `tabStock Reservation Entry` s where s.voucher_no = so.name and s.docstatus = 1)
			and not exists (select 1 from `tabStock Reservation Entry` s where s.voucher_no = so.name
				and s.docstatus = 1 and s.status != 'Delivered')"""
		)
		before = _sres(so)
		cso.update_status("Closed", so)
		self.assertEqual(frappe.db.get_value("Sales Order", so, "status"), "Closed")
		self.assertEqual(_sres(so), before)
		self.assertFalse(_close_moves(so))

	def test_no_reservations(self):
		so = self._order(
			"not exists (select 1 from `tabStock Reservation Entry` s where s.voucher_no = so.name and s.docstatus = 1)"
		)
		cso.update_status("Closed", so)
		self.assertEqual(frappe.db.get_value("Sales Order", so, "status"), "Closed")
		self.assertFalse(_close_moves(so))

	def test_note_cancelled_after_close(self):
		"""A note can't be cancelled while its order is Closed (ERPNext). After Re-open the
		cancelled note's bars come back reserved to the order, with their own count."""
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		orders = _shaped_orders()
		line = None
		for so in orders:
			line = frappe.db.sql(
				"""select sre.voucher_detail_no, sre.name, sbe.qty, sbe.pieces from `tabStock Reservation Entry` sre
				join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
				where sre.voucher_no = %s and sre.docstatus = 1 and sre.status in ('Reserved', 'Partially Reserved')
					and sre.delivered_qty = 0 and sre.reservation_based_on = 'Serial and Batch' and sbe.pieces >= 4
				group by sre.name having count(*) = 1 limit 1""",
				so,
				as_dict=True,
			)
			if line:
				line = line[0]
				break
		if not line:
			self.skipTest("no undelivered single-batch line")

		frappe.flags.args = None
		dn = make_delivery_note_custom(so, kwargs={"for_reserved_stock": True, "selected_sre": [line.voucher_detail_no]})
		dn.posting_date = today()
		dn.set_posting_time = 0
		dn.cost_center, dn.branch = "Rolling Division - MUPL", "Rolling Division"
		bars = cint(flt(line.pieces) / 2)
		for d in dn.items:
			d.pieces = bars
			d.qty = flt(flt(line.qty) * bars / flt(line.pieces), 3)
			d.invoice_qty = d.qty
			d.cost_center, d.branch = dn.cost_center, dn.branch
		dn.insert()
		dn.submit()
		delivered = flt(frappe.db.get_value("Stock Reservation Entry", line.name, "delivered_qty"), 3)
		self.assertGreater(delivered, 0)

		cso.update_status("Closed", so)
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", line.name, ["status", "reserved_qty"]),
			("Delivered", delivered))

		frappe.db.savepoint("cancel_on_closed")
		with self.assertRaisesRegex(frappe.ValidationError, "is Closed"):
			frappe.get_doc("Delivery Note", dn.name).cancel()
		frappe.db.rollback(save_point="cancel_on_closed")
		frappe.local.message_log = []

		cso.update_status("Draft", so)
		frappe.get_doc("Delivery Note", dn.name).cancel()
		sre = frappe.db.get_value("Stock Reservation Entry", line.name, ["reserved_qty", "delivered_qty", "docstatus"], as_dict=True)
		self.assertEqual((flt(sre.reserved_qty, 3), flt(sre.delivered_qty, 3), sre.docstatus), (delivered, 0, 1))
		entry = frappe.db.get_value("Serial and Batch Entry", {"parent": line.name}, ["qty", "pieces"], as_dict=True)
		self.assertEqual((flt(entry.qty, 3), cint(flt(entry.pieces))), (delivered, bars))
