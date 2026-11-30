# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet corrections, team feedback 5 (30 Nov 2026).

- Dispatch was matched by order + item code: an order with the same item on two
  lines (two lengths) showed both lines' dispatch on each, and draft or
  cancelled invoices counted.
- Clearance counted cancelled reservations (docstatus 1 and 2).
- "Show Batch Wise" showed a diagnostic pop-up for every line.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet

INVOICED = [
	# Two lines of one order, same item FG000938, 10.8 m and 12 m.
	frappe._dict(so_detail="LINE-10.8", docstatus=1, qty=2.0, pieces=8),
	frappe._dict(so_detail="LINE-12", docstatus=1, qty=3.0, pieces=10),
	frappe._dict(so_detail="LINE-10.8", docstatus=2, qty=1.0, pieces=4),  # cancelled invoice
	frappe._dict(so_detail="LINE-10.8", docstatus=0, qty=1.0, pieces=4),  # draft invoice
	frappe._dict(so_detail="LINE-10.8", docstatus=1, qty=-0.5, pieces=-2),  # return
]


def _fake_get_all(rows):
	real = frappe.get_all

	def side_effect(doctype, *a, filters=None, **k):
		if doctype not in ("Sales Invoice Item", "Stock Reservation Entry"):
			return real(doctype, *a, filters=filters, **k)
		out = []
		for r in rows:
			keep = True
			for f, v in (filters or {}).items():
				if isinstance(v, list) and v[0] == "in":
					keep &= r.get(f) in v[1]
				elif f in r:
					keep &= r.get(f) == v
			if keep:
				out.append(r)
		return out

	return side_effect


class TestDispatchPerLine(FrappeTestCase):
	def _dispatch(self, line):
		with patch.object(po_sheet.frappe, "get_all", side_effect=_fake_get_all(INVOICED)):
			return po_sheet.get_line_dispatch(line)

	def test_each_line_gets_only_its_own_invoices(self):
		self.assertEqual(self._dispatch("LINE-10.8"), (6, 1.5))
		self.assertEqual(self._dispatch("LINE-12"), (10, 3.0))

	def test_line_with_no_invoice_shows_nothing(self):
		self.assertEqual(self._dispatch("LINE-OTHER"), (0, 0))


class TestClearanceIgnoresCancelledReservations(FrappeTestCase):
	def test_only_submitted_reservations(self):
		rows = [
			frappe._dict(voucher_type="Sales Order", voucher_no="SO-1", voucher_detail_no="L1", docstatus=1,
				name="SRE-A", reserved_qty=2.0),
			frappe._dict(voucher_type="Sales Order", voucher_no="SO-1", voucher_detail_no="L1", docstatus=2,
				name="SRE-B", reserved_qty=2.0),
		]
		with patch.object(po_sheet.frappe, "get_all", side_effect=_fake_get_all(rows)):
			out = po_sheet.get_line_reservations("SO-1", "L1", ["name", "reserved_qty"])
		self.assertEqual([r.name for r in out], ["SRE-A"])


class TestNoDiagnosticPopUp(FrappeTestCase):
	def test_report_code_has_no_msgprint(self):
		import inspect

		self.assertNotIn("msgprint", inspect.getsource(po_sheet))
