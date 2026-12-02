# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team answer 4.2 (1 Dec 2026): the reservation tool lists fully delivered
order lines and allows reserving on them while the order's 20 % is not used
up. Scenario checks on real data: tools/fb6_reserve_delivered_line.py in the
project notes."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FG_WAREHOUSES = ("Finished Goods RD - MUPL", "Finished Goods - MUPL", "For Mill (EXTRA) - MUPL")


def delivered_lines(open_orders=True):
	status = "not in" if open_orders else "in"
	return frappe.db.sql(
		f"""select soi.parent so, soi.name line, soi.item_code, soi.qty, soi.delivered_qty
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status {status} ('Closed', 'Completed', 'On Hold')
			and so.per_delivered < 99.99 and soi.qty > 0 and soi.delivered_qty >= soi.qty
		order by so.name, soi.idx""",
		as_dict=True,
	)


class TestLineOpenForReservation(FrappeTestCase):
	def test_line_with_qty_to_deliver_is_listed_as_before(self):
		self.assertTrue(bwrt.line_open_for_reservation(2.5, "To Deliver and Bill", 40, 0))
		self.assertTrue(bwrt.line_open_for_reservation(2.5, "Closed", 40, 0))  # unchanged

	def test_delivered_line_is_listed_while_the_order_allowance_lasts(self):
		self.assertTrue(bwrt.line_open_for_reservation(0, "To Deliver and Bill", 40, 3.2))
		self.assertTrue(bwrt.line_open_for_reservation(-0.5, "To Deliver and Bill", 40, 3.2))  # over-delivered
		self.assertFalse(bwrt.line_open_for_reservation(0, "To Deliver and Bill", 40, 0))  # 20 % used up

	def test_delivered_line_of_an_order_closed_for_delivery_is_not_listed(self):
		for status in ("Closed", "Completed", "On Hold"):
			self.assertFalse(bwrt.line_open_for_reservation(0, status, 40, 3.2), status)
		# Fully delivered order: the Delivery Note's order selector skips it.
		self.assertFalse(bwrt.line_open_for_reservation(0, "To Bill", 100, 3.2))


class TestFetchListsDeliveredLines(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _open_delivered_line(self):
		for line in delivered_lines():
			allowance = bwrt.get_so_line_allowance(line.so, line.line)
			if allowance > 0:
				return line, allowance
		self.skipTest("no open order with a fully delivered line on this site")

	def test_fully_delivered_line_is_listed_with_the_order_allowance(self):
		line, allowance = self._open_delivered_line()
		rows = {r["sales_order_item"]: r for r in bwrt.fetch_sales_order_items({"sales_order": line.so})}
		self.assertTrue(line.line in rows, f"{line.so} {line.line} not listed")
		self.assertEqual(rows[line.line]["pending_qty"], 0)
		self.assertAlmostEqual(rows[line.line]["reserve_qty"], allowance, places=3)

	def test_not_listed_once_the_order_allowance_is_used_up(self):
		line, _ = self._open_delivered_line()
		with patch.object(bwrt, "get_so_line_allowance", return_value=0):
			rows = [r["sales_order_item"] for r in bwrt.fetch_sales_order_items({"sales_order": line.so})]
		self.assertNotIn(line.line, rows)

	def test_delivered_line_of_a_closed_order_is_not_listed(self):
		closed = delivered_lines(open_orders=False)
		if not closed:
			self.skipTest("no closed order with a delivered line on this site")
		line = closed[0]
		rows = [r["sales_order_item"] for r in bwrt.fetch_sales_order_items({"sales_order": line.so})]
		self.assertNotIn(line.line, rows)


class TestReserveOnDeliveredLine(FrappeTestCase):
	"""What the Reserve button and Submit do with a fully delivered line."""

	def tearDown(self):
		frappe.db.rollback()

	def _case(self):
		for line in delivered_lines():
			allowance = bwrt.get_so_line_allowance(line.so, line.line)
			if allowance <= 0:
				continue
			for wh in FG_WAREHOUSES:
				for b in bwrt.fetch_available_batches(line.item_code, wh):
					if 0 < flt(b["available_qty"]) <= allowance and cint(b["pieces"]) > 0:
						return line, wh, b, allowance
		self.skipTest("no free batch for a fully delivered open line on this site")

	def _tool(self, line, wh):
		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company = COMPANY
		t.posting_date = today()
		t.sales_order = line.so
		t.warehouse = wh
		t.insert()
		return t

	def test_reserve_and_submit_on_a_delivered_line(self):
		line, wh, b, _ = self._case()
		t = self._tool(line, wh)
		bwrt.add_to_reservation_batches(
			t.name, line.so, line.line, line.item_code, line.item_code, b["batch"],
			flt(b["available_qty"], 3), sales_order_item_qty=line.qty, pieces=b["pieces"], warehouse=wh,
		)
		t.reload()
		t.submit()
		sre = frappe.get_all("Stock Reservation Entry",
			{"from_voucher_no": t.name, "docstatus": 1}, ["voucher_detail_no", "reserved_qty"])
		self.assertEqual([(s.voucher_detail_no, flt(s.reserved_qty, 3)) for s in sre],
			[(line.line, flt(b["available_qty"], 3))])

	def test_more_than_the_order_allowance_is_refused(self):
		line, wh, b, allowance = self._case()
		t = self._tool(line, wh)
		with patch.object(bwrt, "get_so_line_allowance", return_value=flt(b["available_qty"]) - 0.1):
			with self.assertRaises(frappe.ValidationError):
				bwrt.add_to_reservation_batches(
					t.name, line.so, line.line, line.item_code, line.item_code, b["batch"],
					flt(b["available_qty"], 3), sales_order_item_qty=line.qty, warehouse=wh,
				)


class TestNoDebugRowsInErrorLog(TestReserveOnDeliveredLine):
	"""2 Dec 2026: every reservation wrote a "Stock Reservation Debug" row to the
	Error Log (1,387 on the production copy, 669 for one full Stock Upload),
	which hid real errors. The diagnostics now go to the log file."""

	def _debug_rows(self):
		return frappe.db.count("Error Log", {"method": "Stock Reservation Debug"})

	def test_reserve_and_submit_write_no_debug_rows(self):
		line, wh, b, _ = self._case()
		before = self._debug_rows()
		t = self._tool(line, wh)
		bwrt.add_to_reservation_batches(
			t.name, line.so, line.line, line.item_code, line.item_code, b["batch"],
			flt(b["available_qty"], 3), sales_order_item_qty=line.qty, pieces=b["pieces"], warehouse=wh,
		)
		t.reload()
		t.submit()
		self.assertEqual(self._debug_rows(), before)

	def test_reserve_writes_no_stock_reserved_row(self):
		# "Stock Reserved" was one Error Log row per reservation (56 on demo).
		line, wh, b, _ = self._case()
		before = frappe.db.count("Error Log", {"method": "Stock Reserved"})
		t = self._tool(line, wh)
		bwrt.add_to_reservation_batches(
			t.name, line.so, line.line, line.item_code, line.item_code, b["batch"],
			flt(b["available_qty"], 3), sales_order_item_qty=line.qty, pieces=b["pieces"], warehouse=wh,
		)
		t.reload()
		t.submit()
		self.assertEqual(frappe.db.count("Error Log", {"method": "Stock Reserved"}), before)

	def test_auto_pick_code_writes_no_debug_rows(self):
		import inspect

		from madhav.madhav.monkey_patch import stock_reservation_entry as sre_patch

		self.assertNotIn('"Stock Reservation Debug"', inspect.getsource(sre_patch))
		self.assertNotIn('"Stock Reservation Debug"', inspect.getsource(bwrt))
