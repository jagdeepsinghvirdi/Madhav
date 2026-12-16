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
		where so.docstatus = 1 and so.status {status} ('Closed', 'On Hold')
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
		for status in ("Closed", "On Hold"):
			self.assertFalse(bwrt.line_open_for_reservation(0, status, 40, 3.2), status)
		# Fully delivered order (To Bill / Completed): listed while its 20 % lasts
		# (team feedback 7, BWRT 4; test_fb7_tools.py).
		self.assertTrue(bwrt.line_open_for_reservation(0, "To Bill", 100, 3.2))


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
		# The item must also be free in the warehouse as a whole (ERPNext's own
		# figure, the third ceiling of get_reservation_ceiling): on the 16 Dec
		# copy MUBT-13768 is free by batch, but a stale reservation on a batch
		# that has left the warehouse (MAT-SRE-2026-03746, MUBT-14991) takes
		# all of FG002776 in Finished Goods RD.
		from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
			get_available_qty_to_reserve,
		)

		item_free = {}
		for line in delivered_lines():
			allowance = bwrt.get_so_line_allowance(line.so, line.line)
			if allowance <= 0:
				continue
			for wh in FG_WAREHOUSES:
				for b in bwrt.fetch_available_batches(line.item_code, wh):
					if not (0 < flt(b["available_qty"]) <= allowance and cint(b["pieces"]) > 0):
						continue
					key = (line.item_code, wh)
					if key not in item_free:
						item_free[key] = flt(get_available_qty_to_reserve(line.item_code, wh))
					if flt(b["available_qty"], 3) <= item_free[key] + 0.0005:
						return line, wh, b, allowance
		# None on the 16 Dec copy: the free stock left in the finished-goods
		# warehouses is not of an item a delivered line ordered. Then an open
		# line with a free batch is marked delivered in full (rolled back in
		# tearDown), as a dispatch would leave it.
		# The order's 20 % must be able to take the batch; the line's allowance
		# is then not checked here, so a tool that refuses a delivered line
		# fails the test instead of skipping it.
		case = free_batch_for_open_line(min_pieces=1)
		if case and flt(case[2]["available_qty"]) <= bwrt.get_remaining_tolerance_qty(case[0].so):
			line, wh, b = case
			frappe.db.set_value("Sales Order Item", line.line, "delivered_qty", line.qty, update_modified=False)
			line = frappe._dict(line, delivered_qty=line.qty)
			self.assertIn(line.line, [d.line for d in delivered_lines()])
			return line, wh, b, bwrt.get_so_line_allowance(line.so, line.line)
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


class TestPiecesGiveQty(FrappeTestCase):
	"""Team feedback 7, BWRT 3: changing the pieces must change the qty, at
	the batch's own weight per piece (MUBT-11879: 3 pieces, 1.74 t)."""

	def test_part_of_the_pieces(self):
		self.assertEqual(bwrt.qty_for_pieces(2, 1.74, 3), 1.16)
		self.assertEqual(bwrt.qty_for_pieces(1, 1.74, 3), 0.58)

	def test_all_pieces_give_the_whole_qty(self):
		self.assertEqual(bwrt.qty_for_pieces(3, 1.74, 3), 1.74)
		self.assertEqual(bwrt.qty_for_pieces(3, 1.745, 3), 1.745)  # no rounding left over
		self.assertEqual(bwrt.qty_for_pieces(5, 1.74, 3), 1.74)  # never more than the batch

	def test_parts_never_add_up_to_more_than_the_batch(self):
		one, two = bwrt.qty_for_pieces(1, 1.745, 3), bwrt.qty_for_pieces(2, 1.745, 3)
		self.assertLessEqual(one + two, 1.745)

	def test_no_pieces_no_qty(self):
		self.assertEqual(bwrt.qty_for_pieces(0, 1.74, 3), 0)
		self.assertEqual(bwrt.qty_for_pieces(2, 1.74, 0), 0)  # batch without a piece count

	def test_single_piece_batch(self):
		self.assertEqual(bwrt.qty_for_pieces(1, 0.62, 1), 0.62)
		self.assertIsNone(bwrt.pieces_out_of_step(0.62, 1, 0.62, 1))

	def test_two_of_three_pieces_with_the_whole_qty_is_out_of_step(self):
		# The reported case: 2 of 3 pieces still reserved 1.74 t.
		self.assertEqual(bwrt.pieces_out_of_step(1.74, 2, 1.74, 3), 1.16)

	def test_qty_and_pieces_that_agree(self):
		self.assertIsNone(bwrt.pieces_out_of_step(1.16, 2, 1.74, 3))
		self.assertIsNone(bwrt.pieces_out_of_step(1.74, 3, 1.74, 3))
		# qty typed with its rounded pieces (calc_proportional_pieces) passes
		self.assertIsNone(bwrt.pieces_out_of_step(1.0, 2, 1.74, 3))
		self.assertIsNone(bwrt.pieces_out_of_step(1.5, 3, 1.74, 3))

	def test_no_check_without_pieces(self):
		self.assertIsNone(bwrt.pieces_out_of_step(1.74, 0, 1.74, 3))
		self.assertIsNone(bwrt.pieces_out_of_step(1.74, 2, 1.74, 0))


def free_batch_for_open_line(min_pieces=3):
	"""An open order line and a free batch of its item with at least
	``min_pieces`` pieces that the line's allowance can take whole.

	Not a line whose batches go to Quality Inspection first (MAD-134): the
	tool holds those in QC without a reservation."""
	from madhav.madhav.utils.qc_line import needs_qc_route

	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	# Lines of items with free stock in a finished-goods warehouse. It was the
	# newest 300 open lines; on the 16 Dec copy none of those has free stock,
	# so the search starts from the stock.
	lines = frappe.db.sql(
		"""select distinct soi.parent so, soi.name line, soi.item_code, soi.qty, soi.idx
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		join `tabBin` bin on bin.item_code = soi.item_code and bin.warehouse in %(wh)s
			and bin.actual_qty - bin.reserved_stock > 0.001
		where so.docstatus = 1 and so.company = %(company)s
			and so.status not in ('Closed', 'Completed', 'On Hold') and so.per_delivered < 99.99
			and soi.stock_qty > soi.delivered_qty * ifnull(soi.conversion_factor, 1)
		order by so.name desc, soi.idx limit 300""",
		{"company": COMPANY, "wh": FG_WAREHOUSES}, as_dict=True,
	)
	batches = {}
	item_free = {}
	for line in lines:
		allowance = None
		for wh in FG_WAREHOUSES:
			if needs_qc_route(line.line, wh, line.so):
				continue
			key = (line.item_code, wh)
			if key not in batches:
				batches[key] = bwrt.fetch_available_batches(line.item_code, wh)
			for b in batches[key]:
				if cint(b["pieces"]) < min_pieces:
					continue
				if allowance is None:
					allowance = bwrt.get_so_line_allowance(line.so, line.line)
				if not 0 < flt(b["available_qty"]) <= allowance:
					continue
				# Free in the warehouse as a whole too (ERPNext's own figure).
				if key not in item_free:
					item_free[key] = flt(get_available_qty_to_reserve(line.item_code, wh))
				if flt(b["available_qty"], 3) <= item_free[key] + 0.0005:
					return line, wh, b
	return None


class TestReservePiecesAndQty(FrappeTestCase):
	"""Reserve button and Save with pieces and qty, on real data."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.case = free_batch_for_open_line()

	def setUp(self):
		if not self.case:
			self.skipTest("no free batch of 3+ pieces for an open order line on this site")
		self.line, self.wh, self.b = self.case
		self.qty = flt(self.b["available_qty"], 3)
		self.pieces = cint(self.b["pieces"])

	def tearDown(self):
		frappe.db.rollback()

	def _tool(self):
		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company = COMPANY
		t.posting_date = today()
		t.sales_order = self.line.so
		t.warehouse = self.wh
		t.insert()
		return t

	def _reserve(self, t, qty, pieces):
		line = self.line
		return bwrt.add_to_reservation_batches(
			t.name, line.so, line.line, line.item_code, line.item_code, self.b["batch"],
			qty, sales_order_item_qty=line.qty, pieces=pieces, warehouse=self.wh,
		)

	def _sre(self, t):
		return frappe.db.sql(
			"""select sre.reserved_qty, sbe.pieces from `tabStock Reservation Entry` sre
			join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
			where sre.from_voucher_no = %s and sre.docstatus = 1""",
			t.name, as_dict=True,
		)

	def test_fewer_pieces_reserve_their_share(self):
		pieces = self.pieces - 1
		qty = bwrt.floor_qty(self.qty * pieces / self.pieces, 3)
		t = self._tool()
		row = self._reserve(t, qty, pieces)
		self.assertEqual((flt(row["reserved_qty"], 3), cint(row["reserved_pieces"])), (qty, pieces))
		t.reload()
		t.submit()
		self.assertEqual([(flt(s.reserved_qty, 3), cint(s.pieces)) for s in self._sre(t)], [(qty, pieces)])

	def test_fewer_pieces_with_the_whole_qty_is_refused(self):
		t = self._tool()
		with self.assertRaises(frappe.ValidationError):
			self._reserve(t, self.qty, self.pieces - 1)

	def test_pieces_put_back_to_all_reserve_the_whole_batch(self):
		t = self._tool()
		row = self._reserve(t, bwrt.qty_for_pieces(self.pieces, self.qty, self.pieces), self.pieces)
		self.assertEqual(flt(row["reserved_qty"], 3), self.qty)

	def test_qty_typed_directly_keeps_its_rounded_pieces(self):
		qty = bwrt.floor_qty(self.qty / self.pieces * 1.8, 3)  # 1.8 pieces' worth -> 2 pieces
		pieces = bwrt.calc_proportional_pieces(qty, self.b["batch"])
		t = self._tool()
		row = self._reserve(t, qty, pieces)
		self.assertEqual((flt(row["reserved_qty"], 3), cint(row["reserved_pieces"])), (qty, 2))
		# Without pieces the server still works them out from the qty.
		t2 = self._tool()
		row = self._reserve(t2, qty, 0)
		self.assertEqual(cint(row["reserved_pieces"]), 2)

	def test_zero_pieces_zero_qty_is_refused(self):
		t = self._tool()
		with self.assertRaises(frappe.ValidationError):
			self._reserve(t, 0, 0)

	def test_staged_pieces_edited_without_the_qty_are_refused_on_save(self):
		t = self._tool()
		self._reserve(t, self.qty, self.pieces)
		t.reload()
		t.reservation_batches[0].reserved_pieces = self.pieces - 1
		with self.assertRaises(frappe.ValidationError):
			t.save()
		t.reload()
		t.reservation_batches[0].reserved_pieces = self.pieces - 1
		t.reservation_batches[0].reserved_qty = bwrt.qty_for_pieces(self.pieces - 1, self.qty, self.pieces)
		t.save()

	def test_batch_partly_reserved_by_another_order(self):
		# One piece goes first; the rest is then priced on what is left.
		first = self._tool()
		one = bwrt.qty_for_pieces(1, self.qty, self.pieces)
		self._reserve(first, one, 1)
		first.reload()
		first.submit()
		limits = bwrt.get_batch_reservation_limits(self.line.item_code, self.wh, self.b["batch"])
		self.assertEqual(cint(limits["pieces"]), self.pieces - 1)
		self.assertAlmostEqual(flt(limits["qty"]), self.qty - one, places=3)

		second = self._tool()
		with self.assertRaises(frappe.ValidationError):
			# the old Reserve: the batch row's qty with one piece fewer
			self._reserve(second, flt(limits["qty"], 3), self.pieces - 2)
		rest = bwrt.qty_for_pieces(self.pieces - 1, limits["qty"], limits["pieces"])
		row = self._reserve(second, rest, self.pieces - 1)
		self.assertEqual(flt(row["reserved_qty"], 3), flt(limits["qty"], 3))
