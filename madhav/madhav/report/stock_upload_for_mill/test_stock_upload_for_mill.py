# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Stock Upload For Mill (team answer 4.1, 1 Dec 2026): the rows an upload sent to
For Mill, with the reason. Uploads are made on real data and rolled back."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, today

from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import get_so_line_allowance

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FG = "Finished Goods RD - MUPL"
FM = "For Mill (EXTRA) - MUPL"


def open_line(min_allowance=3):
	rows = frappe.db.sql(
		"""select soi.name, soi.parent so, soi.item_code, soi.length_size, so.customer
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		join tabItem i on i.name = soi.item_code
		where so.docstatus = 1 and so.status = 'To Deliver and Bill' and i.has_batch_no = 1
			and i.create_new_batch = 1 and soi.length_size > 0 and soi.qty between 5 and 200
			and (select count(*) from `tabSales Order Item` x where x.parent = soi.parent
				and x.item_code = soi.item_code and abs(x.length_size - soi.length_size) < 0.005) = 1
		order by so.transaction_date desc""",
		as_dict=True,
	)
	for r in rows:
		r.allowance = flt(get_so_line_allowance(r.so, r.name))
		if r.allowance >= min_allowance:
			return r


def run(**filters):
	from madhav.madhav.report.stock_upload_for_mill.stock_upload_for_mill import execute

	return execute(filters)[1]


class TestStockUploadForMill(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def upload(self, rows):
		d = frappe.new_doc("Stock Upload")
		d.company, d.posting_date, d.branch = COMPANY, today(), "Rolling Division"
		d.cost_center, d.for_mill_warehouse = "Rolling Division - MUPL", FM
		for r in rows:
			d.append("items", dict({"warehouse": FG, "rate": 50000, "pieces": 10, "section_weight": 30}, **r))
		d.insert()
		d.submit()
		d.reload()
		return d

	def test_lists_for_mill_rows_with_reason_and_batch(self):
		line = open_line()
		if not line:
			self.skipTest("no open order line with allowance on this site")
		base = dict(sales_order=line.so, customer=line.customer, item_code=line.item_code)
		d = self.upload([
			dict(base, length=line.length_size, qty=1.0),               # reserved: not listed
			dict(base, length=flt(line.length_size) + 0.5, qty=1.5),     # no line at that length
			# Team answer Q1 (3 Dec 2026): bigger than the line, reserved whole: not listed.
			dict(base, length=line.length_size, qty=flt(line.allowance, 3) + 2, pieces=40),
		])
		rows = run(stock_upload=d.name)
		self.assertEqual([r.row for r in rows], [2])
		wrong_length = rows[0]
		self.assertEqual((wrong_length.for_mill_qty, wrong_length.for_mill_warehouse), (1.5, FM))
		self.assertTrue(wrong_length.for_mill_batch_no)
		self.assertTrue(wrong_length.reason and not wrong_length.reason.startswith("To For Mill"))

	def test_lists_a_split_row(self):
		# A row is still split when its line is fully delivered: only the order's
		# 20 % is left, the rest goes to For Mill.
		line = open_line()
		if not line:
			self.skipTest("no open order line with allowance on this site")
		frappe.db.set_value("Sales Order Item", line.name, "delivered_qty",
			frappe.db.get_value("Sales Order Item", line.name, "qty"))
		room = flt(get_so_line_allowance(line.so, line.name), 3)
		if room < 0.5:
			self.skipTest("the order's 20 % is used up")
		d = self.upload([dict(sales_order=line.so, customer=line.customer, item_code=line.item_code,
			length=line.length_size, qty=room + 2, pieces=40)])
		rows = run(stock_upload=d.name)
		self.assertEqual([r.row for r in rows], [1])
		split = rows[0]
		self.assertGreater(split.reserve_qty, 0)
		self.assertAlmostEqual(split.reserve_qty + split.for_mill_qty, room + 2, places=3)
		self.assertEqual(split.for_mill_pieces + d.items[0].reserve_pieces, 40)

	def test_cancelled_upload_and_filters(self):
		line = open_line()
		if not line:
			self.skipTest("no open order line with allowance on this site")
		d = self.upload([dict(sales_order=line.so, customer=line.customer, item_code=line.item_code,
			length=flt(line.length_size) + 0.5, qty=1.2)])
		self.assertEqual(len(run(stock_upload=d.name, item_code=line.item_code, customer=line.customer)), 1)
		self.assertEqual(run(stock_upload=d.name, sales_order="no-such-order"), [])
		d.cancel()
		self.assertEqual(run(stock_upload=d.name), [])
