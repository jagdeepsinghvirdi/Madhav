# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Pending Material Request (MAD-256). Material Requests, Purchase Orders and Purchase Receipts are
written straight to the tables (the report only reads them) and rolled back after each test."""

import frappe
from frappe.desk.query_report import add_total_row
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from madhav.madhav.report.pending_material_request import pending_material_request as pmr

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
TAG = "_T256"


def insert(doctype, name, docstatus=1, children=None, **fields):
	doc = frappe.get_doc(dict(doctype=doctype, name=name, docstatus=docstatus, **fields))
	doc.db_insert()
	rows = []
	for table, values in (children or {}).items():
		for idx, v in enumerate(values, 1):
			child = frappe.get_doc(
				dict(v, doctype=doctype + " Item", parent=name, parenttype=doctype, parentfield=table,
					idx=idx, docstatus=docstatus)
			)
			child.db_insert()
			rows.append(child)
	return rows


class PendingMRBase(FrappeTestCase):
	def setUp(self):
		frappe.db.rollback()
		so = frappe.db.get_value("Sales Order", {"docstatus": 1, "company": COMPANY},
			["name", "customer", "customer_name", "po_no"], as_dict=True)
		self.so = so
		suppliers = frappe.get_all("Supplier", {"disabled": 0}, pluck="name", limit=2, order_by="name")
		self.supplier, self.supplier2 = suppliers[0], suppliers[1]
		self.item = frappe.db.get_value("Item", {"stock_uom": "Tonne", "disabled": 0}, "name")
		self.n = 0

	def tearDown(self):
		frappe.db.rollback()

	def name(self, prefix):
		self.n += 1
		return "{0}-{1}-{2}".format(TAG, prefix, self.n)

	def mr(self, lines, status="Pending", date=None, mr_type="Purchase"):
		"""lines: dicts with qty and any of length_size, pieces, sales_order (default: self.so)."""
		name = self.name("MR")
		rows = insert(
			"Material Request", name, company=COMPANY, transaction_date=date or nowdate(), status=status,
			material_request_type=mr_type, schedule_date=nowdate(),
			children={"items": [
				dict(item_code=self.item, item_name="Test item", qty=l["qty"], stock_qty=l["qty"], conversion_factor=1,
					uom="Tonne", stock_uom="Tonne", schedule_date=nowdate(), sales_order=l.get("sales_order", self.so.name),
					customer=self.so.customer_name, po_no=l.get("po_no"), length_size=l.get("length_size", 0),
					pieces=l.get("pieces", 0), assorted_length=l.get("assorted_length"))
				for l in lines
			]},
		)
		return name, rows

	def po(self, mr_rows_qty, supplier=None, docstatus=1):
		"""mr_rows_qty: [(material request row, qty)]."""
		name = self.name("PO")
		rows = insert(
			"Purchase Order", name, docstatus=docstatus, company=COMPANY, supplier=supplier or self.supplier,
			transaction_date=nowdate(), schedule_date=nowdate(),
			children={"items": [
				dict(item_code=self.item, qty=q, stock_qty=q, conversion_factor=1, uom="Tonne", stock_uom="Tonne",
					schedule_date=nowdate(), material_request=r.parent, material_request_item=r.name)
				for r, q in mr_rows_qty
			]},
		)
		return name, rows

	def pr(self, lines, supplier=None, docstatus=1, is_return=0, date=None):
		"""lines: dicts with qty and any of mr_row, po_row, pieces, length, keep_mr_link (default True)."""
		name = self.name("PR")
		items = []
		for l in lines:
			mr_row, po_row = l.get("mr_row"), l.get("po_row")
			items.append(dict(
				item_code=self.item, qty=l["qty"], received_qty=l["qty"], stock_qty=l["qty"], conversion_factor=1,
				uom="Tonne", stock_uom="Tonne", pieces=l.get("pieces", 0), average_length=l.get("length", 0),
				material_request=mr_row.parent if mr_row else None, material_request_item=mr_row.name if mr_row else None,
				purchase_order=po_row.parent if po_row else None, purchase_order_item=po_row.name if po_row else None,
			))
		insert("Purchase Receipt", name, docstatus=docstatus, company=COMPANY, supplier=supplier or self.supplier,
			posting_date=date or nowdate(), is_return=is_return, children={"items": items})
		return name

	def run_report(self, mr_name, **filters):
		_columns, data = pmr.execute(dict(company=COMPANY, material_request=mr_name, **filters))
		return {d.mr_item: d for d in data}


class TestReceiptPaths(PendingMRBase):
	def test_mr_po_pr_with_link_copied_counts_once(self):
		"""ERPNext copies the Material Request line onto a receipt made from the order: count it once."""
		mr, (line,) = self.mr([dict(qty=10, length_size=12, pieces=100)])
		po, (po_row,) = self.po([(line, 10)])
		pr = self.pr([dict(qty=4, mr_row=line, po_row=po_row, pieces=40, length=12)])
		row = self.run_report(mr, status="All")[line.name]
		self.assertEqual(row.received_qty, 4)
		self.assertEqual(row.received_pieces, 40)
		self.assertEqual(row.pending_qty, 6)
		self.assertEqual(row.excess_qty, 0)
		self.assertEqual(row.status, pmr.PARTLY)
		self.assertEqual(row.ordered_qty, 10)
		self.assertEqual(row.purchase_orders, po)
		self.assertEqual(row.purchase_receipts, pr)
		self.assertEqual(row.requested_length, "12")
		self.assertEqual(row.received_lengths, "12")

	def test_receipt_linked_only_through_the_order(self):
		mr, (line,) = self.mr([dict(qty=10)])
		_po, (po_row,) = self.po([(line, 10)])
		pr = self.pr([dict(qty=3, po_row=po_row, pieces=30, length=11.5)])
		row = self.run_report(mr)[line.name]
		self.assertEqual((row.received_qty, row.received_pieces, row.pending_qty), (3, 30, 7))
		self.assertEqual(row.purchase_receipts, pr)
		self.assertEqual(row.received_lengths, "11.5")

	def test_receipt_straight_from_the_material_request(self):
		mr, (line,) = self.mr([dict(qty=5, length_size=6, pieces=50)])
		pr = self.pr([dict(qty=2.5, mr_row=line, pieces=25, length=6)])
		row = self.run_report(mr)[line.name]
		self.assertEqual((row.received_qty, row.received_pieces, row.pending_qty), (2.5, 25, 2.5))
		self.assertEqual(row.ordered_qty, 0)
		self.assertEqual(row.purchase_orders, "")
		self.assertEqual(row.purchase_receipts, pr)

	def test_both_paths_on_one_line_add_up(self):
		mr, (line,) = self.mr([dict(qty=10)])
		_po, (po_row,) = self.po([(line, 6)])
		pr1 = self.pr([dict(qty=6, po_row=po_row, length=12)])
		pr2 = self.pr([dict(qty=4, mr_row=line, length=11.9)])
		row = self.run_report(mr, status="All")[line.name]
		self.assertEqual(row.received_qty, 10)
		self.assertEqual(row.status, pmr.FULFILLED)
		self.assertEqual(set(row.purchase_receipts.split(", ")), {pr1, pr2})
		self.assertEqual(row.received_lengths, "11.9, 12")

	def test_receipt_rows_split_over_two_lines_of_one_material_request(self):
		mr, (l1, l2) = self.mr([dict(qty=4), dict(qty=6)])
		_po, (p1, p2) = self.po([(l1, 4), (l2, 6)])
		self.pr([dict(qty=4, po_row=p1), dict(qty=2, mr_row=l2, po_row=p2)])
		rows = self.run_report(mr, status="All")
		self.assertEqual((rows[l1.name].received_qty, rows[l1.name].status), (4, pmr.FULFILLED))
		self.assertEqual((rows[l2.name].received_qty, rows[l2.name].pending_qty), (2, 4))

	def test_draft_and_cancelled_documents_do_not_count(self):
		mr, (line,) = self.mr([dict(qty=10)])
		_po, (po_row,) = self.po([(line, 10)], docstatus=2)
		self.pr([dict(qty=3, mr_row=line)], docstatus=0)
		self.pr([dict(qty=3, po_row=po_row)], docstatus=2)
		row = self.run_report(mr)[line.name]
		self.assertEqual((row.ordered_qty, row.received_qty, row.pending_qty, row.status), (0, 0, 10, pmr.PENDING))
		self.assertEqual((row.purchase_orders, row.purchase_receipts), ("", ""))

	def test_cancelled_material_request_is_left_out(self):
		mr, (line,) = self.mr([dict(qty=10)])
		frappe.db.set_value("Material Request", mr, "docstatus", 2)
		self.assertEqual(self.run_report(mr, status="All"), {})


class TestQuantities(PendingMRBase):
	def test_excess_received(self):
		mr, (line,) = self.mr([dict(qty=10, pieces=100)])
		self.pr([dict(qty=10.4, mr_row=line, pieces=104)])
		row = self.run_report(mr, status="All")[line.name]
		self.assertEqual((row.excess_qty, row.pending_qty, row.status), (0.4, 0, pmr.FULFILLED))
		self.assertEqual(row.received_pieces, 104)
		# Excess lines are fulfilled, not pending.
		self.assertEqual(self.run_report(mr), {})

	def test_partial_then_fulfilled(self):
		mr, (line,) = self.mr([dict(qty=10)])
		self.pr([dict(qty=4, mr_row=line)])
		row = self.run_report(mr)[line.name]
		self.assertEqual((row.status, row.pending_qty), (pmr.PARTLY, 6))
		self.pr([dict(qty=6, mr_row=line)])
		self.assertEqual(self.run_report(mr), {})
		row = self.run_report(mr, status="Fulfilled")[line.name]
		self.assertEqual((row.status, row.pending_qty, row.excess_qty), (pmr.FULFILLED, 0, 0))

	def test_return_takes_off_qty_and_pieces(self):
		mr, (line,) = self.mr([dict(qty=10)])
		_po, (po_row,) = self.po([(line, 10)])
		self.pr([dict(qty=10, mr_row=line, po_row=po_row, pieces=100, length=12)])
		# ERPNext return rows carry negative qty; pieces are taken off whatever their sign.
		self.pr([dict(qty=-2, mr_row=line, po_row=po_row, pieces=20, length=12)], is_return=1)
		row = self.run_report(mr)[line.name]
		self.assertEqual((row.received_qty, row.received_pieces, row.pending_qty), (8, 80, 2))
		self.assertEqual(row.status, pmr.PARTLY)

	def test_stopped_material_request_is_not_pending(self):
		mr, (line,) = self.mr([dict(qty=10)], status="Stopped")
		self.pr([dict(qty=4, mr_row=line)])
		self.assertEqual(self.run_report(mr), {})
		row = self.run_report(mr, status="All")[line.name]
		self.assertEqual((row.status, row.pending_qty), ("Stopped", 6))

	def test_totals_row_adds_quantities_and_pieces_not_lengths(self):
		mr, (l1, l2) = self.mr([dict(qty=4, length_size=12, pieces=40), dict(qty=6, length_size=11, pieces=60)])
		self.pr([dict(qty=5, mr_row=l1, pieces=50, length=12), dict(qty=1, mr_row=l2, pieces=10, length=11)])
		columns, data = pmr.execute(dict(company=COMPANY, material_request=mr, status="All"))
		total = dict(zip([c["fieldname"] for c in columns], add_total_row(list(data), columns)[-1]))
		self.assertEqual(total["requested_qty"], 10)
		self.assertEqual(total["received_qty"], 6)
		self.assertEqual(total["requested_pieces"], 100)
		self.assertEqual(total["received_pieces"], 60)
		self.assertEqual(total["excess_qty"], 1)
		self.assertEqual(total["pending_qty"], 5)
		self.assertFalse(total["requested_length"])
		self.assertFalse(total["received_lengths"])


class TestFilters(PendingMRBase):
	def test_customer_po_and_order_come_from_the_line(self):
		mr, (line,) = self.mr([dict(qty=1, po_no="CUST-PO-1")])
		row = self.run_report(mr)[line.name]
		self.assertEqual((row.customer, row.po_no, row.sales_order), (self.so.customer_name, "CUST-PO-1", self.so.name))
		mr2, (line2,) = self.mr([dict(qty=1)])
		self.assertEqual(self.run_report(mr2)[line2.name].po_no, self.so.po_no)

	def test_customer_sales_order_item_and_date_filters(self):
		mr, (line,) = self.mr([dict(qty=1)], date=add_days(nowdate(), -10))
		self.assertIn(line.name, self.run_report(mr, customer=self.so.customer))
		self.assertIn(line.name, self.run_report(mr, sales_order=self.so.name))
		self.assertIn(line.name, self.run_report(mr, item_code=self.item))
		self.assertIn(line.name, self.run_report(mr, from_date=add_days(nowdate(), -11), to_date=add_days(nowdate(), -9)))
		other = frappe.db.get_value("Customer", {"name": ["!=", self.so.customer]}, "name")
		self.assertEqual(self.run_report(mr, customer=other), {})
		self.assertEqual(self.run_report(mr, from_date=add_days(nowdate(), -9)), {})

	def test_only_purchase_requests(self):
		"""Issues and transfers are met by Stock Entries, not receipts."""
		mr, _rows = self.mr([dict(qty=1)], mr_type="Material Issue")
		self.assertEqual(self.run_report(mr, status="All"), {})

	def test_sales_order_lines_only(self):
		mr, (with_so, without_so) = self.mr([dict(qty=1), dict(qty=2, sales_order=None)])
		self.assertEqual(set(self.run_report(mr)), {with_so.name, without_so.name})
		self.assertEqual(set(self.run_report(mr, against_sales_order=1)), {with_so.name})

	def test_supplier_filter_through_order_or_receipt(self):
		mr, (l1, l2, l3) = self.mr([dict(qty=5), dict(qty=5), dict(qty=5)])
		self.po([(l1, 5)], supplier=self.supplier)
		self.pr([dict(qty=1, mr_row=l2)], supplier=self.supplier)
		self.pr([dict(qty=1, mr_row=l3)], supplier=self.supplier2)
		self.assertEqual(set(self.run_report(mr, supplier=self.supplier)), {l1.name, l2.name})
		self.assertEqual(set(self.run_report(mr, supplier=self.supplier2)), {l3.name})
		self.assertEqual(self.run_report(mr)[l1.name].supplier, self.supplier)

	def test_from_date_after_to_date_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			pmr.execute(dict(from_date="2026-12-10", to_date="2026-12-01"))


class TestWholeNumberUom(PendingMRBase):
	def test_received_total_rounds_once_like_erpnext(self):
		"""Kg bought for an item kept in Nos: ERPNext adds qty x factor and rounds the total once."""
		mr, (line,) = self.mr([dict(qty=12)])
		frappe.db.set_value("Material Request Item", line.name, "stock_uom", "Nos")
		self.pr([dict(qty=5.997, mr_row=line), dict(qty=5.997, mr_row=line)])
		row = self.run_report(mr, status="All")[line.name]
		self.assertEqual((row.received_qty, row.status, row.pending_qty), (12, pmr.FULFILLED, 0))


class TestLengths(FrappeTestCase):
	def test_show_lengths(self):
		self.assertEqual(pmr.show_lengths([]), "")
		self.assertEqual(pmr.show_lengths([12, 12.0, 12]), "12")
		self.assertEqual(pmr.show_lengths([12, 11.5, 6]), "6, 11.5, 12")
		self.assertEqual(pmr.show_lengths([12, 11.5, 6, 9.75]), "6 – 12")
		self.assertEqual(pmr.show_length(9.75), "9.75")
		self.assertEqual(pmr.show_length(0), "")
