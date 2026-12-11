# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Assorted lengths F/L and T/L (team feedback 11, 8 Dec 2026, point 1.3 / MAD-181).

The team: "FL means a length of 10-12 m (the ERP takes 11 m by default in the
Sales Order backend), and TL means a length of 5-7 m (6 m by default)."

* A Sales Order line marked F/L or T/L must have its length inside the range
  (checked when a draft is saved or submitted, and on Update Items).
* Nothing is reserved by itself on such a line from the Sales Order's Reserve:
  the list opens with the batches inside the range and the user picks.
* No reservation path takes a batch outside the range for such a line:
  the Reserve list, the Batch Wise Reservation Tool, Party Transfer and Stock
  Upload refuse it; the order's own production (Finish Work Order / Stock
  Transfer) skips it and reserves only bars inside the range.

The ranges live here only (``ASSORTED_LENGTH_RANGES``). Bounds are inclusive.
"""

import frappe
from frappe import _
from frappe.utils import flt

# Assorted Length -> (shortest, longest) in metres, both included.
ASSORTED_LENGTH_RANGES = {
	"F/L": (10.0, 12.0),
	"T/L": (5.0, 7.0),
}

from madhav.release_holds import HOLD_ASSORTED_RANGE

if HOLD_ASSORTED_RANGE:
	# Live release hold (MAD-181): no range; F/L and T/L lines still take
	# nothing by themselves and list every length to tick.
	ASSORTED_LENGTH_RANGES = {"F/L": (0.001, 9999.0), "T/L": (0.001, 9999.0)}


def _key(assorted_length):
	return (assorted_length or "").strip().upper()


def assorted_range(assorted_length):
	"""(shortest, longest) for F/L / T/L, else None."""
	return ASSORTED_LENGTH_RANGES.get(_key(assorted_length))


def is_assorted(assorted_length):
	return assorted_range(assorted_length) is not None


def fmt_m(value):
	"""12.0 -> "12", 3.555 -> "3.555"."""
	return ("%.3f" % flt(value)).rstrip("0").rstrip(".")


def range_text(assorted_length):
	"""'10 to 12 m' for F/L."""
	if HOLD_ASSORTED_RANGE:
		return _("any length")
	low, high = assorted_range(assorted_length)
	return _("{0} to {1} m").format(fmt_m(low), fmt_m(high))


def length_in_range(length, assorted_length):
	"""True when the length is inside the F/L / T/L range (always True on
	other lines). A missing length (0) is never inside a range."""
	bounds = assorted_range(assorted_length)
	if not bounds:
		return True
	return length_in_bounds(length, bounds)


def length_in_bounds(length, bounds):
	"""Inclusive, to the millimetre (12.001 is outside 10-12). 0 is never inside."""
	length = round(flt(length), 3)
	return length > 0 and bounds[0] <= length <= bounds[1]


def line_assorted(sales_order_item):
	"""The line's Assorted Length when it is F/L / T/L, else None."""
	if not sales_order_item or not frappe.db.has_column("Sales Order Item", "assorted_length"):
		return None
	value = frappe.db.get_value("Sales Order Item", sales_order_item, "assorted_length")
	return _key(value) if is_assorted(value) else None


def batch_length(batch_no, length=None):
	"""The batch's own length (Batch.average_length); the given length when
	the batch has none or there is no batch."""
	if batch_no:
		value = flt(frappe.db.get_value("Batch", batch_no, "average_length"))
		if value > 0:
			return value
	return flt(length)


def _line_label(sales_order_item):
	line = frappe.db.get_value("Sales Order Item", sales_order_item, ["parent", "idx"], as_dict=True) or {}
	return _("Sales Order {0} row #{1}").format(line.get("parent") or "", line.get("idx") or "")


def batch_refusal(sales_order_item, batch_no=None, length=None, subject=None, bold=True):
	"""Message when a batch can't be reserved on an F/L / T/L line because of
	its length; None when it can (or the line is not F/L / T/L).
	``subject`` replaces "Batch X" (e.g. "The row" for a Stock Upload row)."""
	if HOLD_ASSORTED_RANGE:
		return None
	assorted = line_assorted(sales_order_item)
	if not assorted:
		return None
	length = batch_length(batch_no, length)
	if length_in_range(length, assorted):
		return None
	b = frappe.bold if bold else (lambda v: v)
	what = subject or (_("Batch {0}").format(b(batch_no)) if batch_no else _("This stock"))
	if length <= 0:
		first = _("{0} has no length.").format(what)
	else:
		first = _("{0} is {1} long.").format(what, b(fmt_m(length) + " m"))
	return first + " " + _("{0} is {1}: only {2} can be reserved.").format(
		_line_label(sales_order_item), assorted, range_text(assorted)
	)


def throw_if_out_of_range(sales_order_item, batch_no=None, length=None, row_idx=None):
	"""Refuse a reservation outside the line's F/L / T/L range."""
	message = batch_refusal(sales_order_item, batch_no=batch_no, length=length)
	if message:
		if row_idx:
			message = _("Row #{0}: {1}").format(row_idx, message)
		frappe.throw(message, title=_("Length outside {0}").format(line_assorted(sales_order_item)))


def production_skip_message(sales_order_item, batch_no=None, length=None, item_code=None):
	"""Finish Work Order / Stock Transfer: the order's own production is
	reserved by itself on an F/L / T/L line only when the bars are inside the
	range (team feedback 11, sheet 9 T3). Message for a skipped bar, else None."""
	message = batch_refusal(sales_order_item, batch_no=batch_no, length=length)
	if not message:
		return None
	return _("Stock reservation skipped for {0}: {1}").format(frappe.bold(item_code or ""), message)


def line_length_error(row):
	"""Message when an order line marked F/L / T/L has a length outside its range."""
	assorted = row.get("assorted_length")
	if HOLD_ASSORTED_RANGE:
		return None
	if not is_assorted(assorted) or length_in_range(row.get("length_size"), assorted):
		return None
	return _("Row #{0}: {1} means a length of {2}, but the length is {3} m. Change the Length or the Assorted Length.").format(
		row.get("idx"), _key(assorted), range_text(assorted), fmt_m(row.get("length_size"))
	)


def validate_sales_order_lengths(doc, method=None):
	"""Sales Order before_save / before_submit: F/L and T/L lines must have a
	length inside their range. Submitted orders are not touched (Update Items
	checks the lines it changes, see madhav.api.update_child_qty_rate)."""
	if not frappe.get_meta("Sales Order Item").has_field("assorted_length"):
		return
	errors = [e for e in (line_length_error(row) for row in doc.get("items") or []) if e]
	if errors:
		frappe.throw("<br>".join(errors), title=_("Length outside F/L / T/L range"))
