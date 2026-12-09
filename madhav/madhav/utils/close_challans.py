# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Challans that are not invoiced are Closed on Submit (team answer A2, sheet 8;
team feedback 11, page 10, tracker MAD-159).

The team: TRF, DCO, DC and DCI challans are never invoiced "except in very
exceptional situations. The ERP should close them by default, but an option
to reopen them must be available for such exceptions."

* A Delivery Note of one of these series is Closed right after Submit (status
  Closed, the same as ERPNext's Status > Close). Returns are left alone.
* Status > Reopen (ERPNext's own button, for anyone who may submit a Delivery
  Note) puts it back to To Bill, so an invoice can be made from it.
* Notes submitted before this are not touched.

Series are told by the part of the name before the first "/": TRF1 to TRF5
and TRFRM (every TRF series), DCO, DC and DCI. DCA and JWD are invoiced and
are not in the list.
"""

import frappe
from frappe import _
from frappe.utils import cint

NOT_INVOICED_PREFIXES = ("DCO", "DC", "DCI")
NOT_INVOICED_PREFIX_START = "TRF"


def series_code(name):
	return (name or "").split("/", 1)[0].strip().upper()


def is_not_invoiced_challan(name):
	code = series_code(name)
	return code in NOT_INVOICED_PREFIXES or code.startswith(NOT_INVOICED_PREFIX_START)


def close_on_submit(doc, method=None):
	"""Delivery Note on_submit: close a TRF / DCO / DC / DCI challan."""
	if cint(doc.get("is_return")) or doc.docstatus != 1:
		return
	if not is_not_invoiced_challan(doc.name or doc.get("naming_series")):
		return
	if doc.get("status") == "Closed":
		return
	doc.update_status("Closed")
	frappe.msgprint(
		_("{0} is Closed: {1} challans are not invoiced. Use Status > Reopen if this one must be invoiced.").format(
			doc.name, series_code(doc.name)
		),
		indicator="blue",
		alert=True,
	)
