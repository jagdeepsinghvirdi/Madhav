"""Team feedback 11, 3.1: Madhav's patches must be in place in every request
and job, not only in a worker that happened to import hooks.py."""
import frappe
from frappe.tests.utils import FrappeTestCase


def _targets():
	from erpnext.buying.doctype.purchase_order.purchase_order import PurchaseOrder
	from erpnext.controllers import item_variant
	from erpnext.controllers.selling_controller import SellingController
	from erpnext.selling.doctype.sales_order.sales_order import SalesOrder
	from erpnext.stock.doctype.delivery_note.delivery_note import DeliveryNote
	import erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry as sre
	from erpnext.stock.serial_batch_bundle import SerialBatchCreation

	return [
		(SalesOrder, "validate_no_reserved_stock", "madhav.madhav.utils.close_sales_order"),
		(DeliveryNote, "validate_against_stock_reservation_entries", "madhav.madhav.monkey_patch.delivery_note"),
		(SellingController, "update_stock_reservation_entries", "madhav.madhav.monkey_patch.selling_controller"),
		(sre.StockReservationEntry, "auto_reserve_serial_and_batch", "madhav.madhav.monkey_patch.stock_reservation_entry"),
		(sre, "create_stock_reservation_entries_for_so_items", "madhav.madhav.monkey_patch.stock_reservation_entry"),
		(sre, "get_sre_reserved_qty_for_items_and_warehouses", "madhav.madhav.monkey_patch.stock_reservation_entry"),
		(SerialBatchCreation, "create_batch", "madhav.madhav.monkey_patch.serial_batch_bundle"),
		(item_variant, "make_variant_item_code", "madhav.api"),
		(PurchaseOrder, "_validate_links", "madhav.madhav.monkey_patch.purchase_order"),
	]


class TestPatchesInEveryWorker(FrappeTestCase):
	def test_request_and_job_hooks_apply_the_patches(self):
		hooks = frappe.get_hooks()
		self.assertIn("madhav.monkey_patches.apply", hooks.get("before_request") or [])
		self.assertIn("madhav.monkey_patches.apply", hooks.get("before_job") or [])

	def test_a_worker_without_the_patches_gets_them_on_the_next_request(self):
		from madhav import monkey_patches

		saved = [(obj, attr, getattr(obj, attr)) for obj, attr, _ in _targets()]
		try:
			# A worker that never imported hooks.py: ERPNext's own functions.
			for obj, attr, _ in _targets():
				setattr(obj, attr, lambda *a, **k: "erpnext")
			monkey_patches._applied = False
			# What Frappe does at the start of a request (and of a job).
			for method in frappe.get_hooks("before_request"):
				if method.startswith("madhav."):
					frappe.call(method)
			for obj, attr, module in _targets():
				self.assertEqual(getattr(obj, attr).__module__, module, f"{obj}.{attr}")
		finally:
			for obj, attr, fn in saved:
				setattr(obj, attr, fn)
			monkey_patches._applied = True

	def test_job_hook_accepts_frappe_job_arguments(self):
		from madhav import monkey_patches

		monkey_patches.apply(method="x", kwargs={}, transaction_type="job")  # no TypeError
