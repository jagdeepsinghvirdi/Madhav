"""Stock Report-Sales: the order filters every sales report has (team feedback 6, 2 Dec 2026)."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from madhav.madhav.report.stock_report_sales import stock_report_sales as report


class TestOrderFilters(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.all_rows = report.get_data(frappe._dict())
		cls.reserved = [r for r in cls.all_rows if r.sales_order]
		if not cls.reserved:
			raise cls.skipTest(cls, "no reserved stock")

	def test_sales_order(self):
		so = self.reserved[0].sales_order
		rows = report.get_data(frappe._dict(sales_order=so))
		self.assertTrue(rows)
		self.assertEqual({r.sales_order for r in rows}, {so})
		self.assertAlmostEqual(sum(r.qty for r in rows), sum(r.qty for r in self.reserved if r.sales_order == so), 3)

	def test_customer_po(self):
		po = next(r.po_no for r in self.reserved if r.po_no)
		rows = report.get_data(frappe._dict(po_no=po))
		self.assertTrue(rows)
		self.assertTrue(all(po.lower() in (r.po_no or "").lower() for r in rows))

	def test_delivery_date_range_leaves_out_free_stock(self):
		dated = sorted(getdate(r.delivery_date) for r in self.reserved if r.delivery_date)
		mid = dated[len(dated) // 2]
		rows = report.get_data(frappe._dict(from_date=mid, to_date=mid))
		self.assertTrue(rows)
		self.assertTrue(all(r.sales_order and getdate(r.delivery_date) == mid for r in rows))

	def test_no_order_filter_keeps_free_stock(self):
		self.assertTrue(any(not r.sales_order for r in self.all_rows))
