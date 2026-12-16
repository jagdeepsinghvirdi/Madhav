"""Madhav's patches to ERPNext classes and functions.

Applied in every web request and background job (hooks before_request and
before_job), not only when hooks.py is imported. Frappe imports hooks.py only
while it builds the hooks cache, so a worker that started after the cache was
filled never ran the patches (team feedback 11, 3.1: Sales Order Close on live
fell back to ERPNext's "has reserved stock" check). Safe to call many times.
"""

_applied = False

def apply(*args, **kwargs):
	global _applied
	if _applied:
		return
	from erpnext.stock.serial_batch_bundle import SerialBatchCreation
	from madhav.madhav.monkey_patch.serial_batch_bundle import create_batch
	SerialBatchCreation.create_batch = create_batch

	# Backdated issues must pick up a batch's posted inward rate. Import applies the patch.
	import madhav.madhav.monkey_patch.batch_valuation  # noqa: F401

	import madhav.madhav.monkey_patch.finbyz_trends  # noqa: F401

	from erpnext.stock.doctype.stock_reservation_entry import stock_reservation_entry as sre_module
	from madhav.madhav.monkey_patch.stock_reservation_entry import (
		auto_reserve_serial_and_batch,
		create_stock_reservation_entries_for_so_items as custom_create_stock_reservation_entries_for_so_items,
	)
	sre_module.StockReservationEntry.auto_reserve_serial_and_batch = auto_reserve_serial_and_batch
	sre_module.create_stock_reservation_entries_for_so_items = (
		custom_create_stock_reservation_entries_for_so_items
	)

	import erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry as sre
	from madhav.madhav.monkey_patch.stock_reservation_entry import (
		get_sre_reserved_qty_for_items_and_warehouses as custom_func,
	)

	sre.get_sre_reserved_qty_for_items_and_warehouses = custom_func

	from erpnext.controllers.selling_controller import SellingController
	from madhav.madhav.monkey_patch.selling_controller import (
		update_stock_reservation_entries as madhav_update_stock_reservation_entries,
	)

	SellingController.update_stock_reservation_entries = madhav_update_stock_reservation_entries

	# Close a Sales Order with reserved stock: unreserve it and move it to
	# For Mill (EXTRA) instead of refusing (team feedback 3, 21 Nov 2026).
	from erpnext.selling.doctype.sales_order.sales_order import SalesOrder
	from madhav.madhav.utils.close_sales_order import (
		validate_no_reserved_stock as madhav_validate_no_reserved_stock,
	)

	SalesOrder.validate_no_reserved_stock = madhav_validate_no_reserved_stock

	from erpnext.stock.doctype.delivery_note.delivery_note import DeliveryNote
	from madhav.madhav.monkey_patch.delivery_note import (
		validate_against_stock_reservation_entries as madhav_validate_against_stock_reservation_entries,
	)

	DeliveryNote.validate_against_stock_reservation_entries = (
		madhav_validate_against_stock_reservation_entries
	)

	from erpnext.controllers import item_variant
	from madhav.api import custom_make_variant_item_code
	item_variant.make_variant_item_code = custom_make_variant_item_code

	import erpnext.manufacturing.doctype.blanket_order.blanket_order as bo
	from madhav.madhav.override.blanket_order import validate_against_blanket_order

	bo.validate_against_blanket_order = validate_against_blanket_order

	# Team item 11 (16 Dec 2026): the hidden header MR follows the rows, so a removed
	# row of a cancelled Material Request no longer blocks the save.
	from erpnext.buying.doctype.purchase_order.purchase_order import PurchaseOrder
	from madhav.madhav.monkey_patch.purchase_order import _validate_links as po_validate_links

	PurchaseOrder._validate_links = po_validate_links

	_applied = True
