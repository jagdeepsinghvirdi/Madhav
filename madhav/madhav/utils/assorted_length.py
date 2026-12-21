# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Assorted lengths F/L and T/L, and lines with Variation Allowed.

Team feedback 12 (10 Dec 2026), MAD-181: "we Do not want to restrict by the
range of 10-12 or 5-7 in any where because it all depends upon customer
approval and physical stock availability. Further if system auto reserve it
will not be aligned with customer approval and physical stock availability.
So selection should only be by selection."

* No length range anywhere: the Reserve list, the Batch Wise Reservation Tool,
  Party Transfer, Stock Upload, the order and the order's own production take
  any length on an F/L / T/L line. (Team feedback 11, 1.3 had F/L 10-12 m and
  T/L 5-7 m; that is gone.)
* Nothing is reserved by itself from the Sales Order's Reserve on such a line:
  the list opens with every free batch of the item and the user ticks them
  (madhav.madhav.monkey_patch.stock_reservation_entry, ``pick_only``).

MAD-197: a line with Variation Allowed takes any length too (no 2 m limit).
"""

import frappe
from frappe.utils import cint

ASSORTED_LENGTHS = ("F/L", "T/L")


def _key(assorted_length):
	return (assorted_length or "").strip().upper()


def is_assorted(assorted_length):
	return _key(assorted_length) in ASSORTED_LENGTHS


def assorted_range(assorted_length):
	"""No F/L / T/L length range any more (team feedback 12, MAD-181): None.
	Kept for callers that ask (production plan For Mill stock)."""
	return None


def line_assorted(sales_order_item):
	"""The line's Assorted Length when it is F/L / T/L, else None."""
	if not sales_order_item or not frappe.db.has_column("Sales Order Item", "assorted_length"):
		return None
	value = frappe.db.get_value("Sales Order Item", sales_order_item, "assorted_length")
	return _key(value) if is_assorted(value) else None


def line_variation_allowed(sales_order_item):
	"""Sales Order Item "Variation Allowed" (team feedback 12, MAD-197)."""
	if not sales_order_item or not frappe.db.has_column("Sales Order Item", "variation_allowed"):
		return False
	return bool(cint(frappe.db.get_value("Sales Order Item", sales_order_item, "variation_allowed")))


def line_takes_any_length(sales_order_item):
	"""True when any length can be reserved on the line, with no mark and no
	check: F/L / T/L lines (MAD-181) and lines with Variation Allowed
	(MAD-197: "it should allow to reserve any length as per the decision of
	production team & sale team. system should not restrict with the
	condition of 2 mtr"). Also lines of Round / Flat trading items sold by
	weight only: they have no length (team, 21 Dec 2026)."""
	from madhav.madhav.utils import weight_only

	return (
		bool(line_assorted(sales_order_item))
		or line_variation_allowed(sales_order_item)
		or weight_only.line_is_weight_only(sales_order_item)
	)


def validate_sales_order_lengths(doc, method=None):
	"""No check any more (team feedback 12, MAD-181). The hook is gone from
	hooks.py; kept so a server still running with the old cached hooks
	doesn't fail every Sales Order save until its cache is cleared."""
	return None
