# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet: team feedback 9 (4 Dec 2026).

Point 3: a bar made for the order and then written off by a Material Issue
(the 20 Sep write-off) counts like stock given away.
Point 4: the SO Len / New Length filters work (lengths sent as text).
Point 5: Ready Qty shows the weight posted to stock: the section weight when
Deliver as Qty is off, not the scale weight.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.bulk import posted_ready_qty, written_off_qty


def _line(rows, line):
	return [r for r in rows if r.get("sales_order_item") == line]


# ---------------------------------------------------------------------------
# Point 4: SO Len filter
# ---------------------------------------------------------------------------
class TestLengthsAreText(FrappeTestCase):
	def test_length_text(self):
		self.assertEqual(po_sheet.length_text(5.62), "5.62")
		self.assertEqual(po_sheet.length_text(6.0), "6")
		self.assertEqual(po_sheet.length_text(10.125), "10.125")
		self.assertEqual(po_sheet.length_text(0), "0")
		self.assertIsNone(po_sheet.length_text(None))
		self.assertEqual(po_sheet.length_text("5.62, 6.5"), "5.62, 6.5")

	def test_rows_get_text_lengths(self):
		rows = [{"length": 5.62, "new_length": "5.6", "pcs": 3}, {"length": None}, None]
		po_sheet.lengths_as_text(rows)
		self.assertEqual(rows[0], {"length": "5.62", "new_length": "5.6", "pcs": 3})
		self.assertEqual(rows[1], {"length": None})

	def test_report_sends_text(self):
		# The datatable filter strips HTML from the cell value: a number breaks it.
		if not frappe.db.exists("Sales Order", "MU-SO26-00498"):
			self.skipTest("needs production data")
		_cols, data = po_sheet.execute({"sales_order": "MU-SO26-00498", "show_batch_wise": 1})[:2]
		self.assertTrue(data)
		for row in data:
			self.assertIsInstance(row["length"], str)
			if row.get("new_length") is not None:
				self.assertIsInstance(row["new_length"], str)

	def test_other_reports_keep_numbers(self):
		# FG Pending To Roll and the sales status reports read get_data, not execute.
		if not frappe.db.exists("Sales Order", "MU-SO26-00498"):
			self.skipTest("needs production data")
		data = po_sheet.get_data({"sales_order": "MU-SO26-00498"})
		self.assertTrue(all(not isinstance(r["length"], str) for r in data))


# ---------------------------------------------------------------------------
# Point 5: Ready Qty at the posted weight
# ---------------------------------------------------------------------------
class TestReadyQtyAsPosted(FrappeTestCase):
	def _pwo(self, **kw):
		base = {"sales_order": "SO-1", "deliver_as_qty": 0, "make_it_unplanned": 0,
			"ready_qty": 14.22, "calculated_qty": 14.1504}
		base.update(kw)
		return frappe._dict(base)

	def test_deliver_as_qty_off_is_actual_weight(self):
		# Team feedback 12, MAD-187: "Ready Qty should always be on the actual
		# weight" (team feedback 9 had shown the section weight 14.1504).
		self.assertEqual(posted_ready_qty(self._pwo()), 14.22)

	def test_deliver_as_qty_is_scale_weight(self):
		self.assertEqual(posted_ready_qty(self._pwo(deliver_as_qty=1)), 14.22)

	def test_unplanned_and_no_order_are_scale_weight(self):
		self.assertEqual(posted_ready_qty(self._pwo(make_it_unplanned=1)), 14.22)
		self.assertEqual(posted_ready_qty(self._pwo(sales_order="")), 14.22)

	def test_missing_calculated_falls_back(self):
		self.assertEqual(posted_ready_qty(self._pwo(calculated_qty=0)), 14.22)

	def test_mu_so26_00498_fg000521(self):
		# PEN-WO-00482: 88 pcs, 14.220 on the scale, 14.150 posted (before team
		# feedback 12) and accepted. Ready shows the actual weight (MAD-187);
		# QC Accepted stays what is in stock.
		if not frappe.db.exists("Sales Order Item", "4396nfv7d8"):
			self.skipTest("needs production data")
		# The order closed on 8 Dec and MUBT-14841 moved into For Mill (EXTRA):
		# since team feedback 17 it is off the line. Without that move, as here:
		from unittest.mock import patch

		from madhav.madhav.report.po_sheet import bulk as bulk_module

		with patch.object(bulk_module, "moved_to_for_mill_qty", return_value={}):
			rows = _line(po_sheet.get_data({"sales_order": "MU-SO26-00498"}), "4396nfv7d8")
		self.assertEqual(len(rows), 1)
		self.assertAlmostEqual(flt(rows[0]["ready_weight"]), 14.220, places=3)
		self.assertAlmostEqual(flt(rows[0]["clearence"]), 14.150, places=2)
		self.assertEqual(rows[0]["ready_pc"], 88)


# ---------------------------------------------------------------------------
# Point 3: written off by Material Issue = given away
# ---------------------------------------------------------------------------
class _Bulk:
	def __init__(self, issued):
		self.issued = issued

	def written_off(self, batch):
		return self.issued.get(batch, 0)


def _pwo_row(name, pcs, qty):
	return frappe._dict(name=name, ready_pieces=pcs, ready_qty=qty)


class TestWrittenOffRows(FrappeTestCase):
	def test_whole_batch_written_off(self):
		rows = po_sheet.written_off_rows([_pwo_row("P1", 10, 7.0)], {"P1": "B1"}, _Bulk({"B1": 7.0}))
		self.assertEqual([(r.batch_no, r.transfer_pieces, r.transfer_qty) for r in rows], [("B1", 10, 7.0)])

	def test_part_of_a_batch(self):
		rows = po_sheet.written_off_rows([_pwo_row("P1", 10, 7.0)], {"P1": "B1"}, _Bulk({"B1": 2.1}))
		self.assertEqual((rows[0].transfer_pieces, rows[0].transfer_qty), (3, 2.1))

	def test_never_more_than_made(self):
		rows = po_sheet.written_off_rows([_pwo_row("P1", 10, 7.0)], {"P1": "B1"}, _Bulk({"B1": 9.0}))
		self.assertEqual((rows[0].transfer_pieces, rows[0].transfer_qty), (10, 7.0))

	def test_not_twice_with_a_party_transfer(self):
		party = [frappe._dict(batch_no="B1", transfer_qty=3.0, transfer_pieces=4)]
		rows = po_sheet.written_off_rows([_pwo_row("P1", 10, 7.0)], {"P1": "B1"}, _Bulk({"B1": 7.0}), party)
		self.assertEqual(rows[0].transfer_qty, 4.0)

	def test_nothing_issued(self):
		self.assertEqual(po_sheet.written_off_rows([_pwo_row("P1", 10, 7.0)], {"P1": "B1"}, _Bulk({})), [])
		self.assertEqual(po_sheet.written_off_rows([_pwo_row("P1", 10, 7.0)], {}, _Bulk({"B1": 7.0})), [])

	def test_team_batch_was_written_off(self):
		# MUBT-08536, one of the For Mill batches the team listed: issued out on 20 Sep.
		if not frappe.db.exists("Batch", "MUBT-08536"):
			self.skipTest("needs production data")
		self.assertGreater(written_off_qty({"MUBT-08536"}).get("MUBT-08536", 0), 0)

	def test_mu_so26_00379_line_written_off(self):
		# FG001386, 29.777 t: all of it made and then written off on 20 Sep.
		# Before: Ready 29.78 t; now nothing ready and all of it pending again.
		if not frappe.db.exists("Sales Order Item", "320h8qr8d9"):
			self.skipTest("needs production data")
		# The team closed the order on 8 Dec 2026, and a Closed order has nothing
		# pending (Observation 7). Looked at as when it was open (rolled back).
		self.addCleanup(frappe.db.rollback)
		frappe.db.set_value("Sales Order", "MU-SO26-00379", "status", "To Deliver and Bill", update_modified=False)
		rows = _line(po_sheet.get_data({"sales_order": "MU-SO26-00379"}), "320h8qr8d9")
		self.assertEqual(len(rows), 1)
		self.assertAlmostEqual(flt(rows[0]["ready_weight"]), 0, places=3)
		self.assertEqual(rows[0]["rfd"], 0)
		self.assertAlmostEqual(flt(rows[0]["pending_ready_weight"]), 29.777, places=2)
