"""Normal events wrote rows to the Error Log (demo, 2 Dec 2026, since September):
"Quality Inspection Required - Skipping Stock Reservation" 96, "custom purchase is
workig ------------" 83, "Stock Reserved" 56, plus a query dump on every Work Order
search by raw material. They buried the real errors. They now go to the log file
(madhav.reservation) or are dropped."""

import inspect
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase


class TestInfoMessagesStayOutOfErrorLog(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _skip_for_quality(self, cls):
		with patch("madhav.madhav.utils.close_sales_order.skip_reservation_for_closed_order", return_value=False), \
			patch.object(frappe, "log_error") as log_error:
			result = cls.create_fg_stock_reservation(
				frappe._dict(), "FG000001", "Finished Goods RD - MUPL", 1, 1, "row-1", "Tonne",
				"MFG-WO-TEST", sales_order="MU-SO-TEST", sales_order_item="soi-1", quality_required=True,
			)
		self.assertIsNone(result)
		log_error.assert_not_called()

	def test_finish_work_order_quality_skip(self):
		from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder

		self._skip_for_quality(FinishWorkOrder)

	def test_stock_transfer_quality_skip(self):
		from madhav.madhav.doctype.stock_transfer.stock_transfer import StockTransfer

		self._skip_for_quality(StockTransfer)

	def test_finish_work_order_reservation_is_not_an_error(self):
		from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder

		source = inspect.getsource(FinishWorkOrder.create_fg_stock_reservation)
		self.assertNotIn('title="Stock Reserved"', source)

	def test_purchase_invoice_from_receipt(self):
		from madhav.madhav.override.purchase_invoice import custom_make_purchase_invoice

		pr = frappe.db.get_value("Purchase Receipt", {"docstatus": 1}, "name")
		if not pr:
			self.skipTest("no submitted Purchase Receipt")
		with patch.object(frappe, "log_error") as log_error:
			try:
				custom_make_purchase_invoice(pr)
			except frappe.ValidationError:
				pass  # a fully billed receipt is refused; the old row was written before that
		log_error.assert_not_called()

	def test_work_order_search_by_raw_material(self):
		from madhav.api import get_work_orders_by_rm

		with patch.object(frappe, "log_error") as log_error:
			get_work_orders_by_rm("RM000111")
		log_error.assert_not_called()
