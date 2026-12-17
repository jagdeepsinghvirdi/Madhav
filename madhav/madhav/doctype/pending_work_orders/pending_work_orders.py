# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class PendingWorkOrders(Document):
	@property
	def rolled_back_by(self):
		"""The Disassemble entry that rolled this row back (MAD-208, Roll back
		rows); read from the entry itself, so cancelling it clears the row."""
		if self.docstatus != 1 or not self.get("stock_entry_reference"):
			return None
		from madhav.madhav.doctype.finish_work_order.roll_back import roll_back_entry_of

		return roll_back_entry_of(self.stock_entry_reference)
