# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Rejected steel goes back to the Production Plan (team feedback 11, 2.3; MAD-200).

The team rejected 0.242 t (3 pcs) with STE-26-0673 (Quality Inspection RD ->
Rejected, demo, 8 Dec 2026) and Get Sales Orders did not list the order:
the plan only looked at what was planned, and the plan already covered the
line. Team answer PS1 (30 Nov 2026): rejected qty and pieces always go back
to the line's pending.

Real data on the local copy; every test rolls back. Stand-ins have the shape
of the team's line (MU-SO26-00672 on demo: 2 t / 17 pcs ordered, the Work
Order Completed with 2.242 t / 19 pcs in Quality Inspection, 16 pcs
accepted, 3 pcs rejected).
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate

from madhav.madhav.override import production_plan as ppm
from madhav.madhav.override.production_plan import pending_for_new_production_plan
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


def batch_qty(batch, warehouse):
	return flt(frappe.db.sql(
		"""select sum(sbe.qty) from `tabSerial and Batch Entry` sbe
		join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
		where sbb.docstatus = 1 and sbb.is_cancelled = 0 and sbe.batch_no = %s and sbb.warehouse = %s""",
		(batch, warehouse),
	)[0][0], 3)


def made_lines(target_like, wo_status, min_pieces=4, reserved=None, team_shape=False, limit=40):
	"""Open manufactured lines with one manufacture entry whose whole batch is
	still where the mill put it, the line fully planned and nothing left to plan.

	``team_shape``: the batch is the whole order and a little more, in pieces
	and weight (MU-SO26-00672: 19 pcs / 2.242 t for 17 pcs / 2 t)."""
	rows = frappe.db.sql(
		"""
		select se.name se, wo.name wo, wo.status, wo.sales_order so, wo.sales_order_item line,
			sed.item_code, sed.batch_no, sed.transfer_qty qty, sed.pieces, sed.t_warehouse warehouse,
			soi.qty so_qty, soi.pieces so_pieces, soi.warehouse so_warehouse
		from `tabStock Entry` se
		join `tabStock Entry Detail` sed on sed.parent = se.name and sed.is_finished_item = 1
		join `tabWork Order` wo on wo.name = se.work_order
		join `tabSales Order Item` soi on soi.name = wo.sales_order_item
		join `tabSales Order` so on so.name = soi.parent
		where se.docstatus = 1 and se.purpose = 'Manufacture' and wo.status = %(status)s
			and sed.t_warehouse like %(wh)s and sed.pieces >= %(pcs)s
			and so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'On Hold')
			and soi.delivered_qty = 0 and soi.production_plan_qty >= soi.qty
			and so.company = %(company)s
		order by se.posting_date desc limit 400
		""",
		{"status": wo_status, "wh": target_like, "pcs": min_pieces, "company": COMPANY},
		as_dict=True,
	)
	out = []
	for r in rows:
		if team_shape and not (
			cint(r.so_pieces) <= cint(r.pieces) <= cint(r.so_pieces) + 3
			and flt(r.so_qty) <= flt(r.qty) <= flt(r.so_qty) * 1.15
		):
			continue
		if abs(batch_qty(r.batch_no, r.warehouse) - flt(r.qty, 3)) > 0.001:
			continue
		sres = frappe.get_all(
			"Stock Reservation Entry",
			filters={"voucher_detail_no": r.line, "docstatus": 1},
			fields=["name", "from_voucher_type", "reserved_qty", "delivered_qty"],
		)
		if reserved is False and sres:
			continue
		if reserved == "Finish Work Order" and not any(
			s.from_voucher_type == "Finish Work Order" for s in sres
		):
			continue
		if ppm.get_remaining_unreserved_stock_qty(r.line) > 0.0005:
			continue
		out.append(r)
		if len(out) >= limit:
			break
	return out


def transfer(case, target, pieces, qty=None):
	"""Stock Transfer of part of the line's batch, as the team does it."""
	qty = flt(qty if qty is not None else flt(case.qty) * pieces / flt(case.pieces), 3)
	length = flt(frappe.db.get_value("Batch", case.batch_no, "average_length"))
	st = frappe.new_doc("Stock Transfer")
	st.company = COMPANY
	st.posting_date = nowdate()
	st.cost_center = frappe.db.get_value("Cost Center", {"is_group": 0, "company": COMPANY}, "name")
	st.branch = frappe.db.get_value("Branch", {}, "name")
	st.source_warehouse = case.warehouse
	st.target_warehouse = target
	st.append("transfer_item", {
		"item_code": case.item_code, "batch": case.batch_no, "qty": qty, "pieces": pieces,
		"length": length, "source_warehouse": case.warehouse, "target_warehouse": target,
		"source_document_type": "Stock Entry", "source_document_name": case.se,
	})
	st.insert(ignore_permissions=True)
	st.submit()
	return st


def get_sales_orders(item_code):
	pp = frappe.new_doc("Production Plan")
	pp.company = COMPANY
	pp.posting_date = nowdate()
	pp.get_items_from = "Sales Order"
	pp.item_code = item_code
	pp.get_open_sales_orders()
	return pp


def plan_row(pp, line):
	pp.get_items()
	return next((r for r in pp.po_items if r.sales_order_item == line), None)


def po_sheet_line(so, line):
	from madhav.madhav.report.po_sheet import po_sheet

	return next(r for r in po_sheet.get_data(frappe._dict(sales_order=so, type="")) if r["sales_order_item"] == line)


class RejectedCase(FrappeTestCase):
	"""One line per test class; each test rolls back."""

	target_like = "Quality Inspection%"
	wo_status = "Completed"
	reserved = None
	team_shape = False

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.cases = made_lines(cls.target_like, cls.wo_status, reserved=cls.reserved, team_shape=cls.team_shape)

	def setUp(self):
		_reset_hooks()
		if not self.cases:
			self.skipTest(f"no {self.wo_status} line with its batch in {self.target_like} on this copy")
		self.case = self.cases[0]
		frappe.db.set_value("Warehouse", REJECTED, "is_rejected_warehouse", 1)
		from madhav.madhav.utils import qc_line

		qc_line.clear_cache()

	def tearDown(self):
		frappe.db.rollback()

	def listed(self):
		return self.case.so in [r.sales_order for r in get_sales_orders(self.case.item_code).sales_orders]

	def offered(self):
		pp = get_sales_orders(self.case.item_code)
		if self.case.so not in [r.sales_order for r in pp.sales_orders]:
			pp.append("sales_orders", {"sales_order": self.case.so})
		row = plan_row(pp, self.case.line)
		return (flt(row.planned_qty, 3), cint(row.pieces)) if row else (0, 0)


class TestRejectedFromQualityInspection(RejectedCase):
	"""Work Order Completed, the batch in Quality Inspection (the team's case)."""

	team_shape = True

	def test_not_listed_before(self):
		self.assertFalse(self.listed())
		self.assertEqual(self.offered(), (0, 0))

	def test_rejected_is_offered_again(self):
		c = self.case
		accept_pcs = cint(c.pieces) - 3
		transfer(c, c.so_warehouse, accept_pcs)
		st = transfer(c, REJECTED, 3)
		rejected_qty = flt(st.transfer_item[0].qty, 3)
		self.assertTrue(self.listed())
		self.assertEqual(self.offered(), (rejected_qty, 3))
		self.assertEqual(
			(flt(pd.get_rejected_production(c.line).qty, 3), pd.get_rejected_production(c.line).pieces),
			(rejected_qty, 3),
		)

	def test_reject_before_the_rest_is_accepted(self):
		c = self.case
		st = transfer(c, REJECTED, 2)
		self.assertTrue(self.listed())
		self.assertEqual(self.offered(), (flt(st.transfer_item[0].qty, 3), 2))

	def test_cancel_the_reject_undoes_it(self):
		c = self.case
		st = transfer(c, REJECTED, 3)
		self.assertTrue(self.listed())
		st.reload()
		st.cancel()
		self.assertFalse(self.listed())
		self.assertEqual(self.offered(), (0, 0))
		self.assertEqual(pd.get_rejected_production(c.line).qty, 0)

	def test_planned_again_then_nothing_left(self):
		# A new plan for the rejected steel takes the line off the list.
		c = self.case
		st = transfer(c, REJECTED, 3)
		qty = flt(st.transfer_item[0].qty, 3)
		frappe.db.set_value("Sales Order Item", c.line, {
			"production_plan_qty": flt(frappe.db.get_value("Sales Order Item", c.line, "production_plan_qty")) + qty,
			"production_plan_pieces": flt(frappe.db.get_value("Sales Order Item", c.line, "production_plan_pieces")) + 3,
		})
		self.assertFalse(self.listed())
		self.assertEqual(self.offered(), (0, 0))

	def test_po_sheet_shows_the_same_rejection(self):
		c = self.case
		before = po_sheet_line(c.so, c.line)
		transfer(c, c.so_warehouse, cint(c.pieces) - 3)
		st = transfer(c, REJECTED, 3)
		qty = flt(st.transfer_item[0].qty, 3)
		row = po_sheet_line(c.so, c.line)
		self.assertAlmostEqual(row["after_clr_rejected"] - before["after_clr_rejected"], qty, 3)
		self.assertEqual(cint(row["qc_rejected_pc"]) - cint(before["qc_rejected_pc"]), 3)
		# Pending To Ready = SO - Ready - Reserved + Rejected: it nets what the
		# mill made beyond the order, the plan gives the rejected steel back in
		# full (team answer PS1). Without over-production they are the same.
		# Ready is the actual weight (team feedback 12, MAD-187), which older
		# Deliver-as-Qty-off rows did not post: net what the mill made by it.
		ready = frappe.db.get_value(
			"Pending Work Orders", {"stock_entry_reference": c.se, "docstatus": 1}, "ready_qty"
		)
		over_qty = max(0, flt(ready if ready is not None else c.qty) - flt(c.so_qty))
		over_pcs = max(0, cint(c.pieces) - cint(c.so_pieces))
		self.assertAlmostEqual(row["pending_ready_weight"], max(0, qty - over_qty), 3)
		self.assertEqual(cint(row["pending_ready_pc"]), max(0, 3 - over_pcs))
		self.assertEqual(self.offered(), (qty, 3))


class TestRejectedWhileWorkOrderOpen(RejectedCase):
	"""Work Order still In Process: part made, in Quality Inspection."""

	wo_status = "In Process"

	def test_partial_reject_is_offered(self):
		c = self.case
		self.assertFalse(self.listed())
		st = transfer(c, REJECTED, 2)
		self.assertTrue(self.listed())
		# The open Work Order still makes the rest of its plan.
		self.assertEqual(self.offered(), (flt(st.transfer_item[0].qty, 3), 2))


class TestRejectedOnLineWithoutQc(RejectedCase):
	"""No QC: the mill put the batch straight into Finished Goods, reserved.
	Reserved stock can't be moved, so it is unreserved first (as on the Sales
	Order), then moved to Rejected."""

	target_like = "Finished Goods%"
	reserved = "Finish Work Order"

	def test_reject_from_finished_goods(self):
		c = self.case
		for name in frappe.get_all(
			"Stock Reservation Entry",
			filters={"voucher_detail_no": c.line, "docstatus": 1, "from_voucher_type": "Finish Work Order"},
			pluck="name",
		):
			frappe.get_doc("Stock Reservation Entry", name).cancel()
		st = transfer(c, REJECTED, 2)
		self.assertTrue(self.listed())
		self.assertEqual(self.offered(), (flt(st.transfer_item[0].qty, 3), 2))


class TestRule(FrappeTestCase):
	"""The pending rule with a rejection, without the database."""

	def test_team_case(self):
		# MU-SO26-00672 (demo): 2 t / 17 pcs, 2.242 t / 19 pcs made, 2 t / 16
		# pcs accepted and reserved, 0.242 t / 3 pcs rejected.
		self.assertAlmostEqual(pending_for_new_production_plan(2, 2, 0, production_open=2, rejected=0.242), 0.242)
		self.assertEqual(pending_for_new_production_plan(17, 17, 0, production_open=17, rejected=3), 3)

	def test_no_rejection_unchanged(self):
		self.assertEqual(pending_for_new_production_plan(2, 2, 0, production_open=2), 0)

	def test_open_work_order(self):
		# Plan 10, 5 made, 1 rejected: the Work Order still makes 5.
		self.assertAlmostEqual(pending_for_new_production_plan(10, 10, 0, rejected=1), 1)

	def test_planned_again(self):
		self.assertEqual(pending_for_new_production_plan(2, 2.242, 0, production_open=2, rejected=0.242), 0)

	def test_never_beyond_what_is_left_to_deliver(self):
		# Delivered in full from the good steel: nothing to roll again.
		self.assertEqual(pending_for_new_production_plan(2, 2, 2, rejected=0.242), 0)
		self.assertAlmostEqual(pending_for_new_production_plan(2, 2, 1.9, rejected=0.242), 0.1)

	def test_accepted_beyond_the_order_nets_it(self):
		# 2.5 accepted for a 2 t line: the good steel already covers it.
		self.assertEqual(pending_for_new_production_plan(2, 2, 0, production_open=2.5, rejected=0.242), 0)
