"""MAD-256: Purchase Receipt straight from a trading Material Request (team, 21 Dec 2026).

Runs on the local copy of production: real open trading order lines (one without QC, one with),
a Material Request made from each by Sales Order > Material Request, then the receipt. Every test
rolls back.
"""

import json
import unittest

import frappe
from frappe.utils import cint, flt, nowdate

from madhav.madhav.utils import mr_receipt

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
QI = "Quality Inspection - MUPL"  # trading; Quality Inspection RD is for items Madhav makes (feedback 23)
FOR_MILL = "For Mill (EXTRA) - MUPL"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1  # hooks from this code, not the server's cache
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def open_trading_lines(qc):
	return frappe.db.sql(
		"""select so.name as sales_order, soi.name as line, soi.item_code, soi.stock_qty, soi.pieces, soi.warehouse
		from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent
		join `tabItem` i on i.name = soi.item_code
		join `tabWarehouse` w on w.name = soi.warehouse
		where so.docstatus = 1 and so.company = %(company)s
			and so.status not in ('Closed', 'Completed', 'On Hold')
			and soi.is_manufacture = 0 and soi.quality_required = %(qc)s
			and soi.delivered_qty = 0 and ifnull(soi.stock_reserved_qty, 0) = 0
			and i.has_batch_no = 1 and i.is_stock_item = 1 and w.is_group = 0
			and not exists (select 1 from `tabMaterial Request Item` mri where mri.sales_order_item = soi.name
				and mri.docstatus = 1)
		order by so.creation desc limit 5""",
		{"company": COMPANY, "qc": cint(qc)},
		as_dict=True,
	)


def receipt_header():
	"""Supplier, series, branch and cost centre of the latest trading receipt."""
	last = frappe.get_all(
		"Purchase Receipt",
		filters={"docstatus": 1, "company": COMPANY, "naming_series": ["like", "RDPROS%"]},
		fields=["supplier", "naming_series", "branch", "cost_center"],
		order_by="creation desc",
		limit=1,
	)
	return last[0] if last else None


def make_mr(line):
	from madhav.doc_events.material_request import make_material_request

	mr = make_material_request(line.sales_order, None, json.dumps({"filtered_children": [line.line]}))
	if not mr.get("items"):
		return None
	mr.material_request_type = "Purchase"
	mr.transaction_date = mr.schedule_date = nowdate()
	for d in mr.items:
		d.schedule_date = nowdate()
	mr.insert()
	mr.submit()
	return mr


class MrReceiptCase(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		_reset_hooks()
		cls.header = receipt_header()
		cls.plain = (open_trading_lines(0) or [None])[0]
		cls.qc = (open_trading_lines(1) or [None])[0]

	def setUp(self):
		_reset_hooks()
		frappe.set_user("Administrator")
		if not (self.header and self.plain and self.qc):
			self.skipTest("no open trading lines with and without QC, or no trading receipt, on this copy")
		self.mr_plain = make_mr(self.plain)
		self.mr_qc = make_mr(self.qc)
		if not (self.mr_plain and self.mr_qc):
			self.skipTest("the order lines have nothing left to request")

	def tearDown(self):
		frappe.db.rollback()

	def new_receipt(self, mr_rows):
		pr = frappe.new_doc("Purchase Receipt")
		pr.company = COMPANY
		pr.supplier = self.header.supplier
		pr.naming_series = self.header.naming_series
		pr.branch = self.header.branch
		pr.cost_center = self.header.cost_center
		pr.posting_date = nowdate()
		pr.supplier_delivery_note = "MAD256-" + frappe.generate_hash(length=8)
		pr = mr_receipt.make_purchase_receipt(json.dumps(mr_rows), pr.as_dict())
		for d in pr.items:
			d.rate = d.rate or 50000
		return pr

	def receipt_sres(self, pr):
		return frappe.get_all(
			"Stock Reservation Entry",
			filters={"from_voucher_type": "Purchase Receipt", "from_voucher_no": pr.name, "docstatus": 1},
			fields=["name", "voucher_no", "voucher_detail_no", "warehouse", "reserved_qty", "from_voucher_detail_no"],
		)


class TestDialogAndMapping(MrReceiptCase):
	def test_pending_rows_have_the_dialog_columns(self):
		rows = mr_receipt.pending_rows({"company": COMPANY, "sales_order": self.plain.sales_order})
		row = next(r for r in rows if r.name == self.mr_plain.items[0].name)
		so = frappe.db.get_value("Sales Order", self.plain.sales_order, ["customer_name", "po_no"], as_dict=True)
		self.assertEqual(row.customer_name, so.customer_name)
		self.assertEqual((row.po_no or "").strip(), (self.mr_plain.items[0].po_no or so.po_no or "").strip())
		self.assertEqual(row.sales_order, self.plain.sales_order)
		self.assertEqual(row.item_name, self.mr_plain.items[0].item_name)
		self.assertAlmostEqual(flt(row.length_size), flt(self.mr_plain.items[0].length_size))
		self.assertEqual(row.pending_pieces, cint(self.mr_plain.items[0].pieces))
		self.assertAlmostEqual(row.pending_qty, flt(self.mr_plain.items[0].stock_qty), 3)
		# rows already in the receipt are not offered again
		rows = mr_receipt.pending_rows(
			{"company": COMPANY, "sales_order": self.plain.sales_order}, exclude_rows=[row.name]
		)
		self.assertNotIn(row.name, [r.name for r in rows])

	def test_rows_of_several_requests_keep_their_links_and_earlier_rows(self):
		plain, qc = self.mr_plain.items[0], self.mr_qc.items[0]
		pr = self.new_receipt([plain.name])
		# a second Get Items adds to the rows already there, without doubling one
		pr = mr_receipt.make_purchase_receipt(json.dumps([plain.name, qc.name]), pr.as_dict())
		self.assertEqual([d.material_request_item for d in pr.items], [plain.name, qc.name])
		first, second = pr.items
		self.assertEqual((first.material_request, first.sales_order, first.sales_order_item),
			(self.mr_plain.name, self.plain.sales_order, self.plain.line))
		self.assertEqual((second.material_request, second.sales_order, second.sales_order_item),
			(self.mr_qc.name, self.qc.sales_order, self.qc.line))
		self.assertAlmostEqual(flt(first.stock_qty), flt(plain.stock_qty), 3)
		self.assertEqual(cint(first.pieces), cint(plain.pieces))
		self.assertEqual(first.warehouse, self.plain.warehouse)
		self.assertEqual(second.warehouse, QI)
		self.assertEqual(cint(second.quality_required), 1)
		for row in pr.items:  # shown before Save (team feedback 23)
			self.assertAlmostEqual(flt(row.section_weight), flt(frappe.db.get_value("Item", row.item_code, "weight_per_meter")), 3)

	def test_the_blank_row_of_a_new_receipt_is_dropped(self):
		plain = self.mr_plain.items[0]
		pr = frappe.new_doc("Purchase Receipt")
		pr.company = COMPANY
		pr.append("items", {})  # the form opens a new receipt with one blank row
		pr = mr_receipt.make_purchase_receipt(json.dumps([plain.name]), pr.as_dict())
		self.assertEqual([d.material_request_item for d in pr.items], [plain.name])
		self.assertEqual(pr.items[0].idx, 1)

	def test_a_draft_receipt_holds_its_qty(self):
		plain = self.mr_plain.items[0]
		pr = self.new_receipt([plain.name])
		pr.items[0].qty = flt(plain.stock_qty) / 2
		pr.items[0].received_qty = pr.items[0].qty
		pr.items[0].pieces = cint(plain.pieces) // 2
		pr.insert()
		rows = mr_receipt.pending_rows({"company": COMPANY, "material_request": self.mr_plain.name})
		self.assertAlmostEqual(rows[0].pending_qty, flt(plain.stock_qty) - flt(pr.items[0].stock_qty), 3)
		self.assertEqual(rows[0].pending_pieces, cint(plain.pieces) - cint(plain.pieces) // 2)
		# the draft's own rows are not taken off its own Get Items
		rows = mr_receipt.pending_rows(
			{"company": COMPANY, "material_request": self.mr_plain.name}, exclude_receipt=pr.name
		)
		self.assertAlmostEqual(rows[0].pending_qty, flt(plain.stock_qty), 3)


class TestRoutingOnSave(MrReceiptCase):
	def test_qc_line_to_quality_inspection_and_extra_row_to_for_mill(self):
		pr = self.new_receipt([self.mr_plain.items[0].name, self.mr_qc.items[0].name])
		# the user puts the QC row in Finished Goods and adds extra material by hand
		pr.items[1].warehouse = self.plain.warehouse
		pr.append("items", {
			"item_code": self.plain.item_code, "qty": 0.2, "received_qty": 0.2, "rate": 50000,
			"pieces": 2, "warehouse": self.plain.warehouse, "branch": pr.branch, "cost_center": pr.cost_center,
		})
		pr.insert()
		self.assertEqual([d.warehouse for d in pr.items], [self.plain.warehouse, QI, FOR_MILL])

	def test_a_draft_saved_before_goes_to_the_right_warehouse_on_its_next_save(self):
		pr = self.new_receipt([self.mr_qc.items[0].name])
		pr.insert()
		frappe.db.set_value("Purchase Receipt Item", pr.items[0].name, "warehouse", "Quality Inspection RD - MUPL")
		pr.reload()
		pr.save()
		self.assertEqual(pr.items[0].warehouse, QI)

	def test_a_receipt_without_request_rows_is_left_alone(self):
		pr = frappe.new_doc("Purchase Receipt")
		pr.company = COMPANY
		pr.supplier = self.header.supplier
		pr.append("items", {"item_code": self.plain.item_code, "qty": 1, "warehouse": self.plain.warehouse})
		mr_receipt.route_rows(pr)
		self.assertEqual(pr.items[0].warehouse, self.plain.warehouse)


class TestSubmit(MrReceiptCase):
	def test_line_without_qc_reserves_the_whole_received_batch_past_the_request_and_line(self):
		plain = self.mr_plain.items[0]
		pr = self.new_receipt([plain.name, self.mr_qc.items[0].name])
		row = pr.items[0]
		# more came than was asked for: past the request and the line's 20 %
		row.qty = flt(flt(self.plain.stock_qty) * 1.3 + 0.5, 3)
		row.received_qty = row.qty
		row.pieces = cint(plain.pieces) + 7
		pr.insert()
		pr.submit()
		pr.reload()
		row, qc_row = pr.items
		sres = self.receipt_sres(pr)
		self.assertEqual(len(sres), 1, "only the line without QC is reserved on Submit")
		sre = sres[0]
		self.assertEqual((sre.voucher_no, sre.voucher_detail_no, sre.warehouse, sre.from_voucher_detail_no),
			(self.plain.sales_order, self.plain.line, self.plain.warehouse, row.name))
		self.assertAlmostEqual(flt(sre.reserved_qty), flt(row.stock_qty), 3)
		entries = frappe.get_all("Serial and Batch Entry", {"parent": sre.name}, ["batch_no", "qty", "pieces"])
		batch = frappe.db.get_value("Serial and Batch Entry", {"parent": row.serial_and_batch_bundle}, "batch_no")
		self.assertEqual([(e.batch_no, cint(e.pieces)) for e in entries], [(batch, cint(row.pieces))])
		# the QC line waits in Quality Inspection, unreserved
		self.assertEqual(qc_row.warehouse, QI)
		# the request counts what came, over-receipt allowed
		mr = frappe.get_doc("Material Request", self.mr_plain.name)
		self.assertAlmostEqual(flt(mr.items[0].received_qty), flt(row.stock_qty), 3)
		self.assertEqual((flt(mr.per_received), mr.status), (100, "Received"))

	def test_less_than_requested_leaves_the_rest_pending(self):
		plain = self.mr_plain.items[0]
		pr = self.new_receipt([plain.name])
		pr.items[0].qty = flt(flt(plain.stock_qty) / 2, 3)
		pr.items[0].received_qty = pr.items[0].qty
		pr.insert()
		pr.submit()
		mr = frappe.get_doc("Material Request", self.mr_plain.name)
		self.assertEqual(mr.status, "Partially Received")
		rows = mr_receipt.pending_rows({"company": COMPANY, "material_request": mr.name})
		self.assertAlmostEqual(rows[0].pending_qty, flt(plain.stock_qty) - flt(pr.items[0].stock_qty), 3)
		self.assertAlmostEqual(flt(self.receipt_sres(pr)[0].reserved_qty), flt(pr.items[0].stock_qty), 3)

	def test_cancel_takes_back_the_reservation_and_the_receipt(self):
		pr = self.new_receipt([self.mr_plain.items[0].name])
		pr.insert()
		pr.submit()
		self.assertTrue(self.receipt_sres(pr))
		pr.reload()
		pr.cancel()
		self.assertEqual(self.receipt_sres(pr), [])
		mr = frappe.get_doc("Material Request", self.mr_plain.name)
		self.assertEqual(flt(mr.items[0].received_qty), 0)
