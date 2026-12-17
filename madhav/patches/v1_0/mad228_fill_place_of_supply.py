# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-228 (team feedback 17): Place of Supply on submitted Material Transfers.

An own-place Material Transfer saved while India Compliance's GST API was off
got Bill From / Bill To (``own_transfer.set_transfer_addresses``) but no Place
of Supply, so its e-Waybill failed with "'NoneType' object has no attribute
'split'" (demo MUST26-11490, 17 Dec). New entries get it on save; this fills
it on the submitted ones, the way India Compliance works it out for a Stock
Entry (state of Bill To's GSTIN, e.g. "03-Punjab").

Place of Supply is not "allow on submit", so the value is written straight to
the database (no ledger or stock effect; only the e-Waybill and GST reports
read it). Only submitted Material Transfers (not returns) with a Bill To /
Bill From GSTIN, no Place of Supply and no e-Waybill are touched. On the
16 Dec live copy there are none; on demo, MUST26-11490.
"""

import frappe


def execute():
	from india_compliance.gst_india.utils import get_place_of_supply

	if not frappe.get_meta("Stock Entry").has_field("place_of_supply"):
		return
	rows = frappe.db.sql(
		"""select name, bill_to_gstin, bill_from_gstin
		from `tabStock Entry`
		where docstatus = 1 and purpose = 'Material Transfer' and ifnull(is_return, 0) = 0
			and ifnull(place_of_supply, '') = '' and ifnull(ewaybill, '') = ''
			and (ifnull(bill_to_gstin, '') != '' or ifnull(bill_from_gstin, '') != '')""",
		as_dict=True,
	)
	for row in rows:
		place = get_place_of_supply(row, "Stock Entry")
		if place:
			frappe.db.set_value("Stock Entry", row.name, "place_of_supply", place, update_modified=False)
