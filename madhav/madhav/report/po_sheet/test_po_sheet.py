# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet corrections, team feedback 5 (30 Nov 2026).

- Dispatch was matched by order + item code: an order with the same item on two
  lines (two lengths) showed both lines' dispatch on each, and draft or
  cancelled invoices counted. It now comes from the line's Delivery Notes,
  since almost no invoice carries its order line.
- Trading lines counted each reservation twice in Clearance.
- Clearance counted cancelled reservations (docstatus 1 and 2).
- "Show Batch Wise" showed a diagnostic pop-up for every line.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet

DELIVERED = [
	# Two lines of one order, same item FG000938, 10.8 m and 12 m.
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=1, qty=2.0, pieces=8),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-12", docstatus=1, qty=3.0, pieces=10),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=2, qty=1.0, pieces=4),  # cancelled
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=0, qty=1.0, pieces=4),  # draft
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=1, qty=-0.5, pieces=-2),  # return
	# Invoice made from the first note: already counted through the note.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-10.8", docstatus=1, qty=2.0, pieces=8,
		parent="SINV-FROM-DN", dn_detail="DNI-1", delivery_note="DN-1"),
	# Invoice that moved the stock itself (Update Stock) for the 12 m line.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-12", docstatus=1, qty=1.0, pieces=3,
		parent="SINV-STOCK", dn_detail=None, delivery_note=None),
	# Invoice without Update Stock and no note: no stock left with it.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-12", docstatus=1, qty=4.0, pieces=12,
		parent="SINV-BILL-ONLY", dn_detail=None, delivery_note=None),
	frappe._dict(doctype="Sales Invoice", name="SINV-FROM-DN", update_stock=0),
	frappe._dict(doctype="Sales Invoice", name="SINV-STOCK", update_stock=1),
	frappe._dict(doctype="Sales Invoice", name="SINV-BILL-ONLY", update_stock=0),
]


def _fake_get_all(rows):
	real = frappe.get_all

	def side_effect(doctype, *a, filters=None, pluck=None, **k):
		if doctype not in ("Delivery Note Item", "Sales Invoice Item", "Sales Invoice", "Stock Reservation Entry"):
			return real(doctype, *a, filters=filters, pluck=pluck, **k)
		out = []
		for r in rows:
			if r.get("doctype", doctype) != doctype:
				continue
			keep = True
			for f, v in (filters or {}).items():
				if isinstance(v, list) and v[0] == "in":
					keep &= r.get(f) in v[1]
				else:
					keep &= r.get(f) == v
			if keep:
				out.append(r)
		return [r[pluck] for r in out] if pluck else out

	return side_effect


class TestDispatchPerLine(FrappeTestCase):
	def _dispatch(self, line):
		with patch.object(po_sheet.frappe, "get_all", side_effect=_fake_get_all(DELIVERED)):
			return po_sheet.get_line_dispatch(line)

	def test_dispatch_comes_from_the_lines_delivery_notes(self):
		# Most invoices carry no order line (Nov 2026: 7 of 1,321), so notes are the source.
		self.assertEqual(self._dispatch("LINE-10.8"), (6, 1.5))

	def test_invoice_that_moved_stock_counts_once(self):
		# 3 t / 10 pcs by note, 1 t / 3 pcs by an Update Stock invoice; the bill-only invoice does not count.
		self.assertEqual(self._dispatch("LINE-12"), (13, 4.0))

	def test_line_with_nothing_dispatched_shows_nothing(self):
		self.assertEqual(self._dispatch("LINE-OTHER"), (0, 0))


class TestReservedQtyCountedOnce(FrappeTestCase):
	def test_each_reservation_counted_once_per_warehouse(self):
		rows = [
			frappe._dict(name="SRE-A", warehouse="FG", reserved_qty=2.0),
			frappe._dict(name="SRE-B", warehouse="FG", reserved_qty=1.5),
			frappe._dict(name="SRE-C", warehouse="Trading", reserved_qty=4.0),
		]
		self.assertEqual(po_sheet.reserved_qty_by_warehouse(rows), {"FG": 3.5, "Trading": 4.0})

	def test_trading_branch_uses_the_single_count(self):
		import inspect

		src = inspect.getsource(po_sheet.get_data)
		self.assertNotIn("sb_entries", src)
		self.assertEqual(src.count("reserved_qty_by_warehouse(sre_rows)"), 2)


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


class TestCancelledOrdersLeftOut(FrappeTestCase):
	"""2 Dec 2026: the PO Sheet listed cancelled Sales Orders (79 on the
	production copy); the newer reports already leave them out."""

	def test_cancelled_order_has_no_rows(self):
		name = frappe.db.get_value("Sales Order", {"docstatus": 2}, "name")
		if not name:
			self.skipTest("no cancelled Sales Order on this site")
		rows = po_sheet.get_data(frappe._dict(sales_order=name)) or []
		self.assertEqual([r for r in rows if (r.get("sales_order") or r.get("so_no")) == name], [])
		self.assertEqual(rows, [], name)

	def test_submitted_order_still_listed(self):
		name = frappe.db.get_value(
			"Sales Order", {"docstatus": 1, "status": ["not in", ["Closed", "Completed"]]}, "name")
		rows = po_sheet.get_data(frappe._dict(sales_order=name)) or []
		self.assertTrue(rows, name)

	def test_drafts_kept_unless_submitted_only(self):
		seen = []
		real = frappe.get_all

		def spy(doctype, *args, **kwargs):
			if doctype == "Sales Order":
				seen.append(kwargs.get("filters"))
				return []
			return real(doctype, *args, **kwargs)

		with patch.object(po_sheet.frappe, "get_all", side_effect=spy):
			po_sheet.get_data(frappe._dict())
			po_sheet.get_data(frappe._dict(submitted_only=1))
		self.assertEqual(seen[0]["docstatus"], ["!=", 2])
		self.assertEqual(seen[1]["docstatus"], 1)
