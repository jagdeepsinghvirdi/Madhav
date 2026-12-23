# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

"""Processing charge per tonne of a trading supplier, by grade, section and size (MAD-247). Added to
the Blanket Order's ingot rate on the Purchase Receipt. How Sizes and item names are read:
madhav/madhav/utils/trading_charge.py."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from madhav.madhav.utils.trading_charge import read_sizes


class TradingProcessingCharge(Document):
	def validate(self):
		self.sizes = " ".join((self.sizes or "").upper().split())
		try:
			parts = read_sizes(self.sizes)
		except ValueError as e:
			frappe.throw(
				_(
					"Sizes: '{0}' does not read. Write sizes with commas between: 40 TO 90 (a range), 100 "
					"(one size), 40X4 (size and thickness), 45X30 (unequal angle)."
				).format(e)
			)
		if flt(self.charge) <= 0:
			frappe.throw(_("Charge per Tonne must be more than 0."))
		if not self.disabled:
			self.refuse_same_rule(parts)

	def refuse_same_rule(self, parts):
		for other in frappe.get_all(
			self.doctype,
			filters={
				"supplier": self.supplier, "grade": self.grade, "section": self.section,
				"disabled": 0, "name": ["!=", self.name or ""],
			},
			fields=["name", "sizes", "valid_from"],
		):
			if getdate(other.valid_from or "1900-01-01") != getdate(self.valid_from or "1900-01-01"):
				continue
			same = [p for p in parts if p in read_sizes(other.sizes)]
			if same:
				frappe.throw(
					_(
						"{0} already has {1} for this supplier, grade and section from the same date. Change it, "
						"or give this one a later Valid From."
					).format(frappe.bold(other.name), other.sizes)
				)


@frappe.whitelist()
def change_charge(name, charge, valid_from, charge_details=None):
	"""A new row like ``name`` with another charge from a later date. The old row stays for the Blanket
	Orders made before that date. Permission: create on this master (insert checks it)."""
	old = frappe.get_doc("Trading Processing Charge", name)
	if old.valid_from and getdate(valid_from) <= getdate(old.valid_from):
		frappe.throw(
			_("The new charge must start after {0}, when the present one started.").format(
				frappe.format(old.valid_from, "Date")
			)
		)
	new = frappe.copy_doc(old)
	new.charge, new.valid_from, new.charge_details = flt(charge), getdate(valid_from), charge_details
	return new.insert().name
