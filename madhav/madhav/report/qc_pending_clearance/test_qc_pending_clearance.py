# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""QC Pending Clearance (team feedback 11, B1; MAD-026): batches waiting in
Quality Inspection, the order they are for, and how long they have waited.
DB tests use real data and roll back."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate

from madhav.madhav.report.qc_pending_clearance import qc_pending_clearance as qpc


def res(so, line, left):
	return frappe._dict(sales_order=so, so_detail=line, left_qty=left)


def entry(qty, qc_for=None, name=None, detail=None):
	return frappe._dict(qty=qty, qc_for_doctype=qc_for, qc_for_name=name, qc_for_detail=detail)


class TestAgeing(FrappeTestCase):
	def test_buckets(self):
		self.assertEqual([qpc.ageing_bucket(d) for d in (0, 7, 8, 15, 16, 40)],
			["0-7 days", "0-7 days", "8-15 days", "8-15 days", "Over 15 days", "Over 15 days"])
		self.assertEqual(qpc.ageing_bucket(None), "")

	def test_days_in_qc(self):
		self.assertEqual(qpc.days_in_qc("2026-11-24", today="2026-12-09"), 15)
		self.assertEqual(qpc.days_in_qc("2026-12-09", today="2026-12-09"), 0)
		self.assertEqual(qpc.days_in_qc("2026-12-10", today="2026-12-09"), 0)  # posted ahead
		self.assertIsNone(qpc.days_in_qc(None, today="2026-12-09"))


class TestOrderLookup(FrappeTestCase):
	def test_reservation_in_qc_comes_first(self):
		self.assertEqual(
			qpc.resolve_order(5, [res("SO-R", "LR", 5)], [("SO-Q", "LQ", 5)], ("SO-B", "LB")),
			("SO-R", "LR", qpc.FROM_RESERVATION, []))

	def test_qc_move_when_not_reserved(self):
		self.assertEqual(qpc.resolve_order(5, [], [("SO-Q", "LQ", 5)], ("SO-B", "LB")),
			("SO-Q", "LQ", qpc.FROM_QC_MOVE, []))

	def test_order_the_batch_was_made_for_last(self):
		self.assertEqual(qpc.resolve_order(5, None, [], ("SO-B", None)), ("SO-B", None, qpc.FROM_BATCH, []))

	def test_blank_when_no_source_names_an_order(self):
		self.assertEqual(qpc.resolve_order(5, None, [], None), (None, None, None, []))

	def test_batch_held_for_two_orders_shows_the_bigger_and_lists_the_other(self):
		self.assertEqual(
			qpc.resolve_order(5, [res("SO-1", "L1", 1), res("SO-2", "L2", 4)], [], None),
			("SO-2", "L2", qpc.FROM_RESERVATION, ["SO-1"]))

	def test_qc_moves_count_only_as_far_as_the_stock_now_in_qc(self):
		orders = {"MOVE-OLD": ("SO-A", "LA"), "MOVE-NEW": ("SO-B", "LB")}
		with patch.object(qpc, "order_of_qc_move", side_effect=lambda dt, name, detail, batch: orders[name]):
			# Latest first: 3 t moved for SO-B, earlier 5 t for SO-A (since accepted and gone).
			moves = [entry(3, "Party Transfer", "MOVE-NEW"), entry(5, "Party Transfer", "MOVE-OLD")]
			self.assertEqual(qpc.orders_from_qc_moves(moves, 3, "B1"), [("SO-B", "LB", 3)])
			self.assertEqual(qpc.orders_from_qc_moves(moves, 6, "B1"), [("SO-B", "LB", 3), ("SO-A", "LA", 3)])
			# The stock now in QC came by a later entry with no QC route.
			self.assertEqual(qpc.orders_from_qc_moves([entry(4), entry(5, "Party Transfer", "MOVE-OLD")], 4, "B1"), [])


class TestQcMoveSources(FrappeTestCase):
	"""Each document a QC move can name gives its order line."""

	def tearDown(self):
		frappe.db.rollback()

	def test_order_line_named_directly(self):
		line = frappe.db.get_value("Sales Order Item", {"docstatus": 1}, ["name", "parent"], as_dict=True)
		self.assertEqual(qpc.order_of_qc_move("Sales Order", line.parent, line.name), (line.parent, line.name))
		self.assertEqual(qpc.order_of_qc_move("Sales Order Item", line.name), (line.parent, line.name))
		self.assertIsNone(qpc.order_of_qc_move(None, None))

	def test_party_transfer(self):
		pt = frappe.db.get_value("Party Transfer", {"docstatus": 1, "to_sales_order": ["is", "set"]},
			["name", "to_sales_order", "to_sales_order_item"], as_dict=True)
		if not pt:
			self.skipTest("no Party Transfer on this site")
		self.assertEqual(qpc.order_of_qc_move("Party Transfer", pt.name),
			(pt.to_sales_order, pt.to_sales_order_item or None))

	def test_batch_wise_reservation_tool_row(self):
		row = frappe.db.sql(
			"""select parent, name, sales_order, sales_order_item, batch_no
			from `tabStaged Batch Reservations Verification`
			where parenttype = 'Batch Wise Reservation Tool' and ifnull(sales_order, '') != ''
				and ifnull(batch_no, '') != '' limit 1""", as_dict=True)
		if not row:
			self.skipTest("no Batch Wise Reservation Tool rows on this site")
		r = row[0]
		expected = (r.sales_order, r.sales_order_item or None)
		self.assertEqual(qpc.order_of_qc_move("Batch Wise Reservation Tool", r.parent, r.name), expected)
		# A move with no row named: the tool's row for the batch.
		self.assertEqual(qpc.order_of_qc_move("Batch Wise Reservation Tool", r.parent, None, r.batch_no), expected)

	def test_stock_upload_row_of_the_batch(self):
		line = frappe.db.get_value("Sales Order Item", {"docstatus": 1}, ["name", "parent"], as_dict=True)
		frappe.db.sql(
			"""insert into `tabStock Upload Item` (name, parent, parenttype, parentfield, idx, sales_order,
				sales_order_item, batch_no)
			values ('test-qpc-sui-1', 'test-qpc-su', 'Stock Upload', 'items', 1, null, null, 'test-qpc-b0'),
				('test-qpc-sui-2', 'test-qpc-su', 'Stock Upload', 'items', 2, %s, %s, 'test-qpc-b1')""",
			(line.parent, line.name))
		self.assertEqual(qpc.order_of_qc_move("Stock Upload", "test-qpc-su", None, "test-qpc-b1"),
			(line.parent, line.name))
		self.assertIsNone(qpc.order_of_qc_move("Stock Upload", "test-qpc-su", None, "test-qpc-b0"))


class TestOnRealStock(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def qc_stock(self):
		from madhav.madhav.utils.qc_line import qc_warehouses

		return frappe.db.sql(
			"""select count(*), sum(q) from (
				select sbe.batch_no, sle.warehouse, sum(sbe.qty) q
				from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				where sle.is_cancelled = 0 and sle.warehouse in %s
				group by sbe.batch_no, sle.warehouse having sum(sbe.qty) > 0.0005) x""",
			(tuple(qc_warehouses()),))[0]

	def test_one_row_per_batch_in_qc_and_the_same_total(self):
		count, total = self.qc_stock()
		if not count:
			self.skipTest("no stock in Quality Inspection on this site")
		rows = qpc.execute({})[1]
		self.assertEqual(len(rows), count)
		self.assertAlmostEqual(sum(r.qty for r in rows), flt(total), places=3)
		self.assertEqual(len({(r.batch_no, r.warehouse) for r in rows}), count)
		dates = [str(r.entry_date) for r in rows]
		self.assertEqual(dates, sorted(dates), "oldest first")
		for r in rows:
			self.assertEqual(r.days_in_qc, qpc.days_in_qc(r.entry_date))
			self.assertEqual(r.ageing, qpc.ageing_bucket(r.days_in_qc))
			if r.sales_order:
				self.assertEqual(r.customer, frappe.db.get_value("Sales Order", r.sales_order, "customer"))
		old = qpc.execute({"min_days": 16})[1]
		self.assertEqual(len(old), sum(1 for r in rows if r.days_in_qc >= 16))

	def test_entry_date_is_the_latest_inward_entry(self):
		rows = qpc.execute({})[1]
		if not rows:
			self.skipTest("no stock in Quality Inspection on this site")
		r = rows[-1]
		latest = frappe.db.sql(
			"""select max(sle.posting_date) from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.is_cancelled = 0 and sle.actual_qty > 0 and sle.warehouse = %s and sbe.batch_no = %s""",
			(r.warehouse, r.batch_no))[0][0]
		self.assertEqual(r.entry_date, latest)

	def test_batch_made_for_an_order_shows_it(self):
		rows = [r for r in qpc.execute({})[1] if r.order_source == qpc.FROM_BATCH]
		if not rows:
			self.skipTest("no batch in QC made for an open order")
		r = rows[0]
		from madhav.madhav.report.stock_report_sales.stock_report_sales import made_for_orders

		self.assertEqual(r.sales_order, made_for_orders([r.batch_no], include_closed=True)[r.batch_no][0])
		filtered = qpc.execute({"sales_order": r.sales_order, "customer": r.customer, "item_code": r.item_code})[1]
		self.assertIn(r.batch_no, [x.batch_no for x in filtered])
		self.assertTrue(all(x.customer == r.customer and x.item_code == r.item_code for x in filtered))

	def test_reservation_in_qc_beats_the_order_the_batch_was_made_for(self):
		rows = [r for r in qpc.execute({})[1] if r.order_source == qpc.FROM_BATCH]
		if not rows:
			self.skipTest("no batch in QC made for an open order")
		r = rows[0]
		other = frappe.db.sql(
			"""select soi.name, soi.parent from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and so.status not in ('Closed', 'Completed') and so.name != %s limit 1""",
			r.sales_order, as_dict=True)[0]
		frappe.db.sql(
			"""insert into `tabStock Reservation Entry` (name, docstatus, voucher_type, voucher_no,
				voucher_detail_no, item_code, warehouse, status, reserved_qty, delivered_qty,
				reservation_based_on, from_voucher_type, creation, modified)
			values ('test-qpc-sre', 1, 'Sales Order', %s, %s, %s, %s, 'Reserved', %s, 0, 'Serial and Batch',
				'Batch Wise Reservation Tool', now(), now())""",
			(other.parent, other.name, r.item_code, r.warehouse, r.qty))
		frappe.db.sql(
			"""insert into `tabSerial and Batch Entry` (name, parent, parenttype, parentfield, idx, batch_no,
				qty, delivered_qty, pieces, warehouse, creation, modified)
			values ('test-qpc-sbe', 'test-qpc-sre', 'Stock Reservation Entry', 'sb_entries', 1, %s, %s, 0, %s,
				%s, now(), now())""",
			(r.batch_no, r.qty, r.pcs, r.warehouse))
		row = next(x for x in qpc.execute({"sales_order": other.parent})[1] if x.batch_no == r.batch_no)
		self.assertEqual((row.sales_order, row.order_source), (other.parent, qpc.FROM_RESERVATION))
		self.assertEqual(row.line, cint(frappe.db.get_value("Sales Order Item", other.name, "idx")))

	def test_stock_moved_to_qc_for_a_party_transfer_shows_its_order(self):
		"""MAD-147 QC route: a real Material Transfer into QC naming a Party Transfer."""
		from madhav.madhav.utils.qc_line import move_to_qc, qc_warehouses

		if not frappe.get_meta("Stock Entry").has_field("qc_for_doctype"):
			self.skipTest("Stock Entry.qc_for_* not on this site")
		pt = frappe.db.get_value("Party Transfer", {"docstatus": 1, "to_sales_order": ["is", "set"]},
			["name", "to_sales_order", "to_sales_order_item", "company"], as_dict=True)
		if not pt:
			self.skipTest("no Party Transfer on this site")
		qc_wh = "Quality Inspection RD - MUPL"
		if qc_wh not in qc_warehouses(pt.company):
			self.skipTest("no QI RD warehouse")
		# A batch with free stock in Finished Goods, none in QC, not reserved.
		cand = frappe.db.sql(
			"""select sle.item_code, sbe.batch_no, sum(sbe.qty) q
			from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.is_cancelled = 0 and sle.warehouse = 'Finished Goods RD - MUPL'
				and sbe.batch_no not in (
					select e.batch_no from `tabSerial and Batch Entry` e
					join `tabStock Reservation Entry` s on s.name = e.parent
					where s.docstatus = 1 and s.status not in ('Delivered', 'Cancelled'))
			group by 1, 2 having q between 1 and 5 limit 1""", as_dict=True)
		if not cand:
			self.skipTest("no free batch in Finished Goods")
		c = cand[0]
		before = {(r.batch_no, r.warehouse) for r in qpc.execute({})[1]}
		self.assertNotIn((c.batch_no, qc_wh), before)
		se = move_to_qc(pt.company, [{
			"item_code": c.item_code, "batch_no": c.batch_no, "qty": flt(c.q, 3), "pieces": 0,
			"s_warehouse": "Finished Goods RD - MUPL", "t_warehouse": qc_wh,
		}], "Party Transfer", pt.name)
		rows = [r for r in qpc.execute({"sales_order": pt.to_sales_order})[1] if r.batch_no == c.batch_no]
		self.assertEqual(len(rows), 1)
		r = rows[0]
		self.assertEqual((r.sales_order, r.order_source, r.entry_voucher_no, str(r.entry_date), r.days_in_qc, r.ageing),
			(pt.to_sales_order, qpc.FROM_QC_MOVE, se, nowdate(), 0, "0-7 days"))
		self.assertAlmostEqual(r.qty, flt(c.q, 3), places=3)
		self.assertNotIn(c.batch_no, [x.batch_no for x in qpc.execute({"min_days": 1})[1]])


class TestClosedOrder(FrappeTestCase):
	"""Team feedback 12, PDF 3 (MAD-026): MUBT-14461 (FG000862, 0.240 t) waits in
	QC since 29 Oct. Its Manufacture entry MUST26-08676 is for Work Order
	MFG-WO-2026-04490 of MU-SO26-00427, which was closed later. The report left
	closed orders out, so the row showed no order and no customer."""

	def tearDown(self):
		frappe.db.rollback()

	def made_for_rows(self):
		rows = [r for r in qpc.execute({})[1] if r.order_source == qpc.FROM_BATCH]
		if not rows:
			self.skipTest("no batch in QC made for an order")
		return rows

	def test_made_for_orders_keeps_a_closed_order_only_when_asked(self):
		from madhav.madhav.report.stock_report_sales.stock_report_sales import made_for_orders

		r = self.made_for_rows()[0]
		frappe.db.set_value("Sales Order", r.sales_order, "status", "Closed", update_modified=False)
		self.assertNotIn(r.batch_no, made_for_orders([r.batch_no]))  # Stock Report-Sales: unchanged
		self.assertEqual(made_for_orders([r.batch_no], include_closed=True)[r.batch_no][0], r.sales_order)

	def test_batch_of_an_order_closed_later_keeps_its_order_and_customer(self):
		r = next((x for x in self.made_for_rows() if x.order_status != "Closed"), None)
		if not r:
			self.skipTest("no batch in QC made for an open order")
		frappe.db.set_value("Sales Order", r.sales_order, "status", "Closed", update_modified=False)
		row = next(x for x in qpc.execute({})[1] if x.batch_no == r.batch_no and x.warehouse == r.warehouse)
		self.assertEqual(
			(row.sales_order, row.so_detail, row.customer, row.customer_name, row.line, row.order_source, row.order_status),
			(r.sales_order, r.so_detail, r.customer, r.customer_name, r.line, qpc.FROM_BATCH, "Closed"))
		self.assertIn(r.batch_no, [x.batch_no for x in qpc.execute({"customer": r.customer})[1]])

	def test_work_order_gives_the_order_and_line_when_nothing_else_does(self):
		"""Every batch in QC whose Manufacture entry's Work Order names an order shows that order
		and the Work Order's line (MUBT-14461 -> MU-SO26-00427 on 9 Dec data)."""
		rows = qpc.execute({})[1]
		made = frappe.db.sql(
			"""select b.name as batch_no, wo.sales_order, wo.sales_order_item
			from `tabBatch` b
			join `tabStock Entry` se on se.name = b.reference_name and b.reference_doctype = 'Stock Entry'
			join `tabWork Order` wo on wo.name = se.work_order
			join `tabSales Order` so on so.name = wo.sales_order and so.docstatus = 1
			where b.name in %s""", (tuple({r.batch_no for r in rows}) or ("",),), as_dict=True)
		made = {m.batch_no: m for m in made}
		checked = 0
		for r in rows:
			m = made.get(r.batch_no)
			if not m or r.order_source != qpc.FROM_BATCH and r.sales_order:
				continue
			checked += 1
			self.assertEqual((r.sales_order, r.so_detail), (m.sales_order, m.sales_order_item), r.batch_no)
			self.assertTrue(r.customer, r.batch_no)
			if r.so_detail:
				self.assertEqual(r.line, cint(frappe.db.get_value("Sales Order Item", r.so_detail, "idx")))
		if not checked:
			self.skipTest("no batch in QC made by a Work Order")
		if frappe.db.exists("Batch", "MUBT-14461") and any(r.batch_no == "MUBT-14461" for r in rows):
			r = next(r for r in rows if r.batch_no == "MUBT-14461")
			self.assertEqual(r.sales_order, "MU-SO26-00427")
			self.assertTrue(r.customer_name)
