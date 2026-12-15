# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 7 (3 Dec 2026), Batch-wise Reservation Tool.

BWRT 1: the tool's Reserve Qty differed by line (MU-SO26-00526: 13.117 and
14.315 where the team expected 20 % of 66.525 = 13.305 on both). The rule
stays (the 20 % is for the whole order and over-delivery uses it up); the
tool now shows the figures: order qty, 20 %, already used, left, most still
reservable, and per line Pending / 20 % left / Max reservable, all to 3
decimals (pending showed 1.1980000000000004).

BWRT 4: a fully delivered order (To Bill, or Completed once billed) could not
take its 20 % ("No pending Sales Order items found", MU-SO26-00664). Now it
can, unless the order is Closed / On Hold; the same in the Delivery Note's
order picker and Party Transfer.

Scenario on real data: fb7_tools_scenario.py (side-session notes of 3 Dec 2026;
copy in docs/batch-deep-dive/fb7-tools.md of the project notes).
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
from madhav.madhav.doctype.batch_wise_reservation_tool.test_batch_wise_reservation_tool import (
	COMPANY,
	FG_WAREHOUSES,
)

TEAM_ORDER = "MU-SO26-00526"  # 66.525 t, line 1 delivered 32.710 of 32.522


def full_orders(statuses=("To Bill", "Completed")):
	"""Fully delivered orders with their 20 % not used up, newest first."""
	out = []
	for so in frappe.get_all(
		"Sales Order",
		filters={"docstatus": 1, "status": ["in", list(statuses)], "per_delivered": [">=", 99.99]},
		pluck="name",
		order_by="modified desc",
		limit=60,
	):
		if bwrt.get_remaining_allowable_qty(so) > 0.05 and bwrt.get_remaining_tolerance_qty(so) > 0.05:
			out.append(so)
	return out


def open_orders():
	"""Open orders with something still to deliver and their 20 % not used up, newest first."""
	return [
		so for so in frappe.get_all(
			"Sales Order",
			filters={"docstatus": 1, "status": ["in", ["To Deliver and Bill", "To Deliver"]], "per_delivered": ["<", 99.99]},
			pluck="name",
			order_by="modified desc",
			limit=30,
		)
		if bwrt.get_remaining_tolerance_qty(so) > 0.05
	]


def delivered_lines_of(so):
	return frappe.db.sql(
		"""select parent so, name line, item_code, qty, stock_qty, delivered_qty, conversion_factor
		from `tabSales Order Item` where parent = %s and docstatus = 1 and qty > 0
			and delivered_qty >= qty order by idx""",
		so,
		as_dict=True,
	)


def team_order_as_on_2_dec(test):
	lines = frappe.get_all("Sales Order Item", {"parent": TEAM_ORDER}, ["name", "stock_qty", "delivered_qty"], order_by="idx")
	if [(flt(l.stock_qty, 3), flt(l.delivered_qty, 3)) for l in lines] != [(32.522, 32.71), (34.003, 32.805)]:
		test.skipTest(f"{TEAM_ORDER} is not as on 2 Dec 2026 on this site")
	if bwrt.get_remaining_tolerance_qty(TEAM_ORDER) != 13.117:
		test.skipTest(f"{TEAM_ORDER} has other reservations now")
	return lines


# ----------------------------------------------------------------------
# BWRT 1: the figures behind Reserve Qty
# ----------------------------------------------------------------------


class TestAllowanceSummary(FrappeTestCase):
	def test_team_order_figures(self):
		lines = team_order_as_on_2_dec(self)
		[o] = bwrt.get_order_allowance_summary([TEAM_ORDER])
		self.assertEqual(
			(o["order_qty"], o["pool"], o["used"], o["left"], o["order_remaining"]),
			(66.525, 13.305, 0.188, 13.117, 14.315),
		)
		self.assertEqual(o["pct"], 20)
		self.assertEqual(
			[(l["sales_order_item"], l["pending_qty"], l["tolerance_left"], l["max_reservable"]) for l in o["lines"]],
			[(lines[0].name, 0, 13.117, 13.117), (lines[1].name, 1.198, 13.117, 14.315)],
		)

	def test_max_reservable_is_the_tools_reserve_qty(self):
		# Every line the tool lists shows the summary's Max reservable as its
		# Reserve Qty. A line it leaves out is one not open for reservation:
		# the team order was Closed on 8 Dec 2026, so its delivered line 1 is
		# left out now; open orders with their 20 % left are checked too.
		compared = 0
		for so in [TEAM_ORDER] + open_orders()[:5]:
			if not frappe.db.exists("Sales Order", so):
				continue
			[o] = bwrt.get_order_allowance_summary([so])
			status, per_delivered = frappe.db.get_value("Sales Order", so, ["status", "per_delivered"])
			rows = {r["sales_order_item"]: r for r in bwrt.fetch_sales_order_items({"sales_order": so})}
			for l in o["lines"]:
				row = rows.get(l["sales_order_item"])
				if row is None:
					self.assertFalse(
						bwrt.line_open_for_reservation(l["pending_qty"], status, per_delivered, l["max_reservable"]),
						(so, l),
					)
					continue
				self.assertAlmostEqual(row["reserve_qty"], l["max_reservable"], places=3, msg=(so, l))
				self.assertEqual(row["pending_qty"], l["pending_qty"], (so, l))
				compared += 1
		if not compared:
			self.skipTest("no open order line with its 20 % left on this site")

	def test_used_and_left_add_up_to_the_20_percent(self):
		for so in [TEAM_ORDER] + full_orders()[:5]:
			if not frappe.db.exists("Sales Order", so):
				continue
			[o] = bwrt.get_order_allowance_summary(so)
			self.assertAlmostEqual(o["used"] + o["left"], o["pool"], delta=0.0015, msg=so)

	def test_pending_is_rounded_to_3_decimals(self):
		team_order_as_on_2_dec(self)
		for r in bwrt.fetch_sales_order_items({"sales_order": TEAM_ORDER}):
			self.assertEqual(repr(r["pending_qty"]), repr(flt(r["pending_qty"], 3)))
		pending = {r["sales_order_item"]: r["pending_qty"] for r in bwrt.fetch_sales_order_items({"sales_order": TEAM_ORDER})}
		self.assertIn(1.198, pending.values())

	def test_orders_the_user_cannot_read_are_left_out(self):
		with patch.object(bwrt.frappe, "has_permission", return_value=False):
			self.assertEqual(bwrt.get_order_allowance_summary([TEAM_ORDER]), [])


# ----------------------------------------------------------------------
# BWRT 4: a fully delivered order can take its 20 %
# ----------------------------------------------------------------------


class TestFullyDeliveredOrderIsOpen(FrappeTestCase):
	def test_rule(self):
		for status in ("To Bill", "Completed"):
			self.assertTrue(bwrt.line_open_for_reservation(0, status, 100, 3.2), status)
			self.assertTrue(bwrt.line_open_for_reservation(-0.4, status, 104, 3.2), status)  # over-delivered
		for status in ("Closed", "On Hold", "Cancelled"):
			self.assertFalse(bwrt.line_open_for_reservation(0, status, 100, 3.2), status)
		# Exactly at 120 %: nothing left.
		self.assertFalse(bwrt.line_open_for_reservation(0, "To Bill", 120, 0))


class TestFetchFullyDeliveredOrder(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _order(self, statuses=("To Bill", "Completed")):
		orders = full_orders(statuses)
		if not orders:
			self.skipTest(f"no fully delivered {statuses} order with its 20 % left")
		return orders[0]

	def _listed(self, so):
		return {r["sales_order_item"]: r for r in bwrt.fetch_sales_order_items({"sales_order": so})}

	def test_to_bill_order_lists_its_lines_with_the_20_percent(self):
		so = self._order(("To Bill",))
		rows = self._listed(so)
		lines = delivered_lines_of(so)
		self.assertTrue(lines)
		for line in lines:
			self.assertIn(line.line, rows, f"{so} {line.line} not listed")
			self.assertEqual(rows[line.line]["pending_qty"], 0)
			self.assertEqual(rows[line.line]["reserve_qty"], bwrt.get_so_line_allowance(so, line.line))
			self.assertGreater(rows[line.line]["reserve_qty"], 0)

	def test_completed_order_lists_its_lines(self):
		so = self._order(("Completed",))
		self.assertTrue(set(l.line for l in delivered_lines_of(so)) <= set(self._listed(so)))

	def test_all_lines_over_delivered_share_one_20_percent(self):
		multi = [so for so in full_orders() if len(delivered_lines_of(so)) >= 2]
		if not multi:
			self.skipTest("no fully delivered order with two or more delivered lines")
		so = multi[0]
		rows = self._listed(so)
		cap = bwrt.get_remaining_allowable_qty(so)
		for line in delivered_lines_of(so):
			# Nothing pending on any line: each line's figure is the shared
			# 20 % left, capped by what the order can still take.
			self.assertEqual(rows[line.line]["reserve_qty"], min(bwrt.get_remaining_tolerance_qty(so), cap))

	def test_closed_after_delivery_is_still_left_out(self):
		so = self._order()
		frappe.db.set_value("Sales Order", so, "status", "Closed", update_modified=False)
		self.assertEqual(self._listed(so), {})

	def test_on_hold_is_left_out(self):
		so = self._order()
		frappe.db.set_value("Sales Order", so, "status", "On Hold", update_modified=False)
		self.assertEqual(self._listed(so), {})

	def test_order_exactly_at_120_percent_is_left_out(self):
		so = self._order()
		with patch.object(bwrt, "get_so_line_allowance", return_value=0):
			self.assertEqual(self._listed(so), {})


# ----------------------------------------------------------------------
# BWRT 4: reserve, deliver and return on a fully delivered order
# ----------------------------------------------------------------------


def picker(so):
	from madhav.doc_events import delivery_note as dn

	# The filters the Delivery Note's Get Items From > Sales Order dialog sends.
	return dn.get_sales_order_items_for_selector(
		{"docstatus": 1, "status": ["not in", ["Closed", "On Hold"]], "company": COMPANY, "name": so}
	)


def form_picker_filters():
	"""The dialog's fixed filters, read from public/js/delivery_note.js."""
	import os
	import re

	path = os.path.join(os.path.dirname(frappe.get_module("madhav").__file__), "public", "js", "delivery_note.js")
	src = open(path).read()
	start = src.index("function open_sales_order_items_selector_for_delivery_note")
	block = src[start : src.index("};", start)]
	return re.findall(r"^\s*(\w+):", block, re.M)


def reserve_on_full_order(test, status):
	"""Reserve a free batch on a line of a fully delivered order through the
	tool, as the team would. Returns (so, line, warehouse, batch)."""
	for so in full_orders((status,)):
		for line in delivered_lines_of(so):
			allowance = bwrt.get_so_line_allowance(so, line.line)
			for wh in FG_WAREHOUSES:
				for b in bwrt.fetch_available_batches(line.item_code, wh):
					if 0.05 <= flt(b["available_qty"]) <= min(allowance, 5) and cint(b["pieces"]) > 0:
						t = frappe.new_doc("Batch Wise Reservation Tool")
						t.company, t.posting_date, t.sales_order, t.warehouse = COMPANY, today(), so, wh
						t.insert()
						bwrt.add_to_reservation_batches(
							t.name, so, line.line, line.item_code, line.item_code, b["batch"],
							flt(b["available_qty"], 3), sales_order_item_qty=line.qty, pieces=b["pieces"], warehouse=wh,
						)
						t.reload()
						t.submit()
						return so, line, wh, b
	test.skipTest(f"no free batch fits a fully delivered {status} order")


def fill_note(d):
	d.posting_date, d.set_posting_time = today(), 0
	for r in d.items:
		r.branch = r.branch or "Rolling Division"
		if cint(r.get("custom_deliver_as_qty")) and not flt(r.get("invoice_qty")):
			r.invoice_qty = r.qty  # what the team types on a Deliver as Qty note


class TestDeliverOnFullyDeliveredOrder(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_delivery_note_dialog_sends_no_per_delivered_limit(self):
		filters = form_picker_filters()
		self.assertIn("status", filters)
		self.assertNotIn("per_delivered", filters)

	def test_to_bill_order(self):
		self._reserve_pick_deliver_and_return("To Bill")

	def test_completed_order(self):
		self._reserve_pick_deliver_and_return("Completed")

	def _reserve_pick_deliver_and_return(self, status):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		from madhav.doc_events import delivery_note as dn

		so, line, wh, b = reserve_on_full_order(self, status)
		qty = flt(b["available_qty"], 3)
		cf = flt(line.conversion_factor) or 1
		before = flt(line.delivered_qty)

		# The picker offers the reserved line of the fully delivered order.
		row = next((r for r in picker(so) if r["name"] == line.line), None)
		self.assertIsNotNone(row, "the reserved line of a fully delivered order is not offered")
		self.assertEqual(row["pending_qty"], 0)
		self.assertAlmostEqual(row["reserved_qty"], qty, places=3)

		# Get Selected Items maps the reserved qty on the 100 % delivered line.
		frappe.flags.args = None
		d = dn.make_delivery_note_custom(so, kwargs={"for_reserved_stock": True, "selected_sre": [line.line]})
		d.items = [i for i in d.items if i.so_detail == line.line]
		self.assertAlmostEqual(sum(flt(i.qty) * (flt(i.conversion_factor) or 1) for i in d.items), qty, places=3)
		fill_note(d)
		d.insert()
		d.submit()

		self.assertAlmostEqual(
			flt(frappe.db.get_value("Sales Order Item", line.line, "delivered_qty")), before + qty / cf, places=3
		)
		# The extra still has to be invoiced: the note is To Bill; the order
		# keeps its status (billing is measured on the order's amount).
		self.assertEqual(frappe.db.get_value("Delivery Note", d.name, "status"), "To Bill")
		self.assertEqual(frappe.db.get_value("Sales Order", so, "status"), status)
		sre = frappe.get_all(
			"Stock Reservation Entry",
			{"voucher_detail_no": line.line, "from_voucher_type": "Batch Wise Reservation Tool", "docstatus": 1},
			["status", "delivered_qty"], order_by="creation desc", limit=1,
		)[0]
		self.assertEqual((sre.status, flt(sre.delivered_qty, 3)), ("Delivered", qty))

		# A return of the extra puts the line back where it was.
		ret = make_sales_return(d.name)
		fill_note(ret)
		ret.insert()
		ret.submit()
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Order Item", line.line, "delivered_qty")), before, places=3)
		self.assertEqual(frappe.db.get_value("Sales Order", so, "status"), status)


# ----------------------------------------------------------------------
# BWRT 4: Party Transfer to and from a fully delivered order
# ----------------------------------------------------------------------


class TestPartyTransferFullyDeliveredOrder(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _line(self, statuses=("To Bill", "Completed")):
		for so in full_orders(statuses):
			lines = delivered_lines_of(so)
			if lines:
				return so, lines[0]
		self.skipTest(f"no fully delivered {statuses} order with its 20 % left")

	def _transfer(self, so, line):
		return frappe.get_doc({
			"doctype": "Party Transfer", "to_sales_order": so, "to_sales_order_item": line.line, "items": [],
		})

	def test_moving_stock_to_a_to_bill_order(self):
		so, line = self._line(("To Bill",))
		pt = self._transfer(so, line)
		pt.set_destination_details()  # used to refuse: "is To Bill"
		self.assertEqual(pt.item_code, line.item_code)

	def test_moving_stock_to_a_completed_order(self):
		so, line = self._line(("Completed",))
		self._transfer(so, line).set_destination_details()

	def test_refused_once_the_20_percent_is_used_up(self):
		so, line = self._line()
		with patch.object(bwrt, "get_so_line_allowance", return_value=0):
			with self.assertRaisesRegex(frappe.ValidationError, "20 % allowance is used up"):
				self._transfer(so, line).set_destination_details()

	def test_refused_for_a_closed_order(self):
		so, line = self._line()
		frappe.db.set_value("Sales Order", so, "status", "Closed", update_modified=False)
		with self.assertRaisesRegex(frappe.ValidationError, "Closed"):
			self._transfer(so, line).set_destination_details()

	def test_more_than_the_20_percent_is_refused(self):
		so, line = self._line(("To Bill",))
		pt = self._transfer(so, line)
		allowance = bwrt.get_so_line_allowance(so, line.line)
		pt.append("items", {"transfer_qty": allowance + 0.5})
		with self.assertRaisesRegex(frappe.ValidationError, "can take at most"):
			pt.validate_destination_allowance()

	def test_cancel_gives_back_to_a_fully_delivered_order(self):
		"""Stock moved away from a complete order: cancelling the transfer gives
		it back while the order's 20 % has room (it used to refuse)."""
		so, line = self._line(("To Bill",))
		room = bwrt.get_so_line_allowance(so, line.line)
		row = frappe._dict(idx=1, from_sales_order=so, from_sales_order_item=line.line, transfer_qty=min(room, 0.5), source_type="Spare")
		self._transfer(so, line).validate_giving_order_can_take_back(row, None)
		row.transfer_qty = room + 0.5
		with self.assertRaisesRegex(frappe.ValidationError, "can take back only"):
			self._transfer(so, line).validate_giving_order_can_take_back(row, None)
		frappe.db.set_value("Sales Order", so, "status", "Closed", update_modified=False)
		row.transfer_qty = min(room, 0.5)
		with self.assertRaisesRegex(frappe.ValidationError, "can't take the reservation back"):
			self._transfer(so, line).validate_giving_order_can_take_back(row, None)
