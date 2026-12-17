# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 12 (10 Dec 2026), MAD-199: "when quantity is transferred from
Quality to rejected warehouse then it should give msg that this quantity will
be fetched again in the production plan for the information of the user."

The Stock Transfer says so on Submit, only when the line's quantity still to
plan really goes up (the MAD-200 rule, 62c8514): the line's own production
sent to a rejected warehouse, an open order, not planned again already.

Real data on the local copy (the stand-ins of test_rejected_production);
every test rolls back.
"""

import frappe
from frappe.utils import cint, flt

from madhav.madhav.utils import test_rejected_production as trp
from madhav.madhav.utils.test_rejected_production import REJECTED, RejectedCase, transfer

TITLE = "Back to Production Plan"
SKIPPED = "Reservation Skipped"


def setUpModule():
	trp.setUpModule()


def tearDownModule():
	trp.tearDownModule()


def shown_qty(msg, prefix=""):
	"""The MT figure in the message after ``prefix``, as a number. The message uses Frappe's
	Float format (precision 3), which drops a trailing zero (0.870 shows as "0.87"), so the
	figure is compared as a number, not as text."""
	import re

	m = re.search(re.escape(prefix) + r"([\d,]+(?:\.\d+)?) MT, (\d+) pcs", msg)
	if not m:
		raise AssertionError(f"no '{prefix}<qty> MT, <n> pcs' in {msg!r}")
	return flt(m.group(1).replace(",", "")), cint(m.group(2))


def messages(title=TITLE):
	out = []
	for m in frappe.local.message_log or []:
		m = frappe.parse_json(m) if isinstance(m, str) else m
		if m.get("title") == title:
			out.append(m.get("message"))
	return out


class BackToPlanCase(RejectedCase):
	def setUp(self):
		super().setUp()
		frappe.local.message_log = []

	def send(self, target, pieces):
		frappe.local.message_log = []
		st = transfer(self.case, target, pieces)
		return st, messages()


class TestFromQualityInspection(BackToPlanCase):
	"""The team's case: Work Order Completed, the batch in Quality Inspection."""

	team_shape = True

	def test_reject_says_it_comes_back_with_qty_and_pieces(self):
		c = self.case
		st, msgs = self.send(REJECTED, 3)
		self.assertEqual(len(msgs), 1)
		qty = flt(st.transfer_item[0].qty, 3)
		idx = frappe.db.get_value("Sales Order Item", c.line, "idx")
		self.assertIn("will come back into the Production Plan", msgs[0])
		shown, pcs = shown_qty(msgs[0], f"{c.so} line {idx} ({c.item_code}): ")
		self.assertAlmostEqual(shown, qty, 3)
		self.assertEqual(pcs, 3)
		self.assertEqual(self.offered(), (qty, 3))  # what the message says is what the plan offers

	def test_reject_shows_only_the_back_to_plan_message(self):
		# fb12 fixes2 (MAD-199, local browser check 11 Dec): the same pop-up
		# also said "Stock reservation was skipped ...". Rejected stock is not
		# meant to be reserved; only the blue message shows.
		_st, msgs = self.send(REJECTED, 3)
		self.assertEqual(len(msgs), 1)
		self.assertEqual(messages(SKIPPED), [])

	def test_closed_order_still_says_reservation_skipped(self):
		# Nothing comes back to the plan: the old note still applies.
		frappe.db.set_value("Sales Order", self.case.so, "status", "Closed", update_modified=False)
		_st, msgs = self.send(REJECTED, 3)
		self.assertEqual(msgs, [])
		skipped = messages(SKIPPED)
		self.assertEqual(len(skipped), 1)
		self.assertIn(f"Row #1: {self.case.item_code}", skipped[0])

	def test_accept_to_the_order_warehouse_says_nothing(self):
		c = self.case
		_st, msgs = self.send(c.so_warehouse, cint(c.pieces) - 3)
		self.assertEqual(msgs, [])

	def test_accept_then_reject_the_rest(self):
		c = self.case
		self.send(c.so_warehouse, cint(c.pieces) - 3)
		st, msgs = self.send(REJECTED, 3)
		self.assertEqual(len(msgs), 1)
		self.assertEqual(shown_qty(msgs[0]), (flt(st.transfer_item[0].qty, 3), 3))

	def test_closed_order_says_nothing(self):
		frappe.db.set_value("Sales Order", self.case.so, "status", "Closed", update_modified=False)
		_st, msgs = self.send(REJECTED, 3)
		self.assertEqual(msgs, [])

	def test_already_planned_again_says_nothing(self):
		# A new plan already took the steel the mill is short of: nothing more comes back.
		c = self.case
		qty = flt(flt(c.qty) * 3 / flt(c.pieces), 3)
		frappe.db.set_value("Sales Order Item", c.line, {
			"production_plan_qty": flt(frappe.db.get_value("Sales Order Item", c.line, "production_plan_qty")) + qty,
			"production_plan_pieces": flt(frappe.db.get_value("Sales Order Item", c.line, "production_plan_pieces")) + 3,
		})
		_st, msgs = self.send(REJECTED, 3)
		self.assertEqual(msgs, [])

	def test_line_delivered_in_full_says_nothing(self):
		c = self.case
		so_qty = frappe.db.get_value("Sales Order Item", c.line, "qty")
		frappe.db.set_value("Sales Order Item", c.line, "delivered_qty", so_qty, update_modified=False)
		_st, msgs = self.send(REJECTED, 3)
		self.assertEqual(msgs, [])

	def test_cancel_says_nothing(self):
		st, _msgs = self.send(REJECTED, 3)
		frappe.local.message_log = []
		st.reload()
		st.cancel()
		self.assertEqual(messages(), [])


class TestFromFinishedGoods(BackToPlanCase):
	"""No QC on the line: unreserved in Finished Goods, then rejected (MAD-200 counts it too)."""

	target_like = "Finished Goods%"
	reserved = "Finish Work Order"

	def test_reject_from_finished_goods_says_it_comes_back(self):
		c = self.case
		for name in frappe.get_all(
			"Stock Reservation Entry",
			filters={"voucher_detail_no": c.line, "docstatus": 1, "from_voucher_type": "Finish Work Order"},
			pluck="name",
		):
			frappe.get_doc("Stock Reservation Entry", name).cancel()
		before = self.offered()
		st, msgs = self.send(REJECTED, 2)
		self.assertEqual(len(msgs), 1)
		qty = flt(st.transfer_item[0].qty, 3)
		self.assertAlmostEqual(shown_qty(msgs[0])[0], flt(self.offered()[0] - before[0], 3), 3)
		self.assertAlmostEqual(self.offered()[0] - before[0], qty, 3)


from madhav.madhav.utils import test_qc_line as tql  # noqa: E402


class TestHeldInQcForTheLine(tql.QcCase):
	"""Free stock the reservation tool moved to QC for a line (MAD-134), then
	rejected: the message follows what the plan offers for the line."""

	def setUp(self):
		super().setUp()
		from madhav.madhav.override.production_plan import get_remaining_unreserved_stock_qty

		self.left = lambda: flt(get_remaining_unreserved_stock_qty(self.line.line), 3)
		self.tool = self.reserve()
		self.move = tql.qc_line.qc_moves_of(self.tool.doctype, self.tool.name)[0]

	def test_full_reject(self):
		before = self.left()
		frappe.local.message_log = []
		self.decide(self.move, [(tql.REJECTED, self.qty, self.pieces)])
		back = flt(self.left() - before, 3)
		msgs = messages()
		if back > 0.0005:
			self.assertEqual(len(msgs), 1)
			self.assertAlmostEqual(shown_qty(msgs[0])[0], back, 3)
		else:
			self.assertEqual(msgs, [])

	def test_full_accept_says_nothing(self):
		frappe.local.message_log = []
		self.decide(self.move, [(self.wh, self.qty, self.pieces)])
		self.assertEqual(messages(), [])
