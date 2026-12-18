"""Lasting record of reserved weight the ERP releases (answer 4.8, option 4c-i; built 5 Dec 2026).

A Delivery Note that delivers every reserved bar of a batch releases the
weight left on the reservation, and closing an order releases what is still
reserved. Until now only the note's comment recorded the release, and SO Close
recorded nothing. Each release is now one Reservation Release Log row per
batch; cancelling the note marks its rows Restored (the rows stay).

The note's comment is still written: cancelling the note reads it to restore
the reservation exactly. This log is the audit record only.
"""

import frappe
from frappe.utils import flt, now_datetime

DOCTYPE = "Reservation Release Log"

ALL_BARS_DELIVERED = "All bars delivered"
ORDER_CLOSED = "Order closed"
LINE_CLOSED = "Line closed"  # MAD-246
PLANNED_AFTER = "Planned after the note"
CLEANUP = "Cleanup"


def log_releases(records, source_doctype, source_name, reason):
	"""``records`` as ``_release_leftover_on_sre`` returns them:
	[{"sre", "entries": [{"name", "qty" (before), "batch_no", "released"}]}]."""
	if not records or not frappe.db.table_exists(DOCTYPE):
		return []
	names = []
	at = now_datetime()
	for rec in records:
		if not rec:
			continue
		sre = frappe.db.get_value(
			"Stock Reservation Entry", rec.get("sre"),
			["item_code", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no"], as_dict=True,
		)
		if not sre:
			continue
		for e in rec.get("entries") or []:
			released = flt(e.get("released"), 6)
			if released <= 1e-9:
				continue
			delivered = flt(frappe.db.get_value("Serial and Batch Entry", e.get("name"), "delivered_qty"))
			log = frappe.get_doc({
				"doctype": DOCTYPE,
				"release_date": at,
				"reason": reason,
				"status": "Released",
				"source_doctype": source_doctype,
				"source_name": source_name,
				"sales_order": sre.voucher_no if sre.voucher_type == "Sales Order" else None,
				"so_detail": rec.get("so_detail") or sre.voucher_detail_no,
				"stock_reservation_entry": rec.get("sre"),
				"serial_and_batch_entry": e.get("name"),
				"item_code": sre.item_code,
				"batch_no": e.get("batch_no"),
				"warehouse": sre.warehouse,
				"reserved_before": flt(e.get("qty"), 6),
				"delivered": delivered,
				"released": released,
			})
			log.flags.ignore_permissions = True
			# Names come from the reservation itself; an audit row never blocks the release.
			log.flags.ignore_links = True
			log.insert(ignore_permissions=True)
			names.append(log.name)
	return names


def mark_restored(source_doctype, source_name, reasons=(ALL_BARS_DELIVERED,)):
	"""The note was cancelled and its release put back."""
	if not frappe.db.table_exists(DOCTYPE):
		return 0
	names = frappe.get_all(
		DOCTYPE,
		filters={
			"source_doctype": source_doctype, "source_name": source_name,
			"status": "Released", "reason": ["in", list(reasons)],
		},
		pluck="name",
	)
	at = now_datetime()
	for name in names:
		frappe.db.set_value(
			DOCTYPE, name,
			{"status": "Restored", "restored_by": frappe.session.user, "restored_on": at},
			update_modified=False,
		)
	return len(names)


def cancelled_reservation_record(sre_name):
	"""A reservation cancelled whole (nothing delivered) as a release record."""
	entries = frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
		fields=["name", "qty", "delivered_qty", "batch_no"],
	)
	return {
		"sre": sre_name,
		"entries": [
			{"name": e.name, "qty": flt(e.qty), "batch_no": e.batch_no,
			 "released": flt(e.qty) - flt(e.delivered_qty)}
			for e in entries
		],
	}
