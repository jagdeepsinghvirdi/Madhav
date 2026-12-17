# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet: team feedback 10 (bug report of 7 Dec 2026, demo).

Point 1: FG Pending To Roll was 35.819 t below the PO Sheet's Pending To
Ready, on 10 lines that were fully dispatched from stock not made under them.
Pending To Ready is now never more than the line has left to dispatch.
Point 3.1: Finish Work Order rows made straight into Rejected - MUPL counted
as Ready and QC Accepted (PEN-WO-00660); they are QC Rejected now.
Point 3.2: with Show Batch Wise every batch row took the line's whole
dispatch, so RFD went negative; each row now takes its own batch's dispatch.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import ZERO, PcQty, qc_figures
from madhav.madhav.report.po_sheet.test_po_sheet import FakeBulk, fb7_line, fb7_pwo, fb7_rows

FG, REJ, QI = "Finished Goods - T", "Rejected - T", "QI - T"


def _pq(row, pc, qty):
	return (row[pc], round(row[qty], 6))


# ---------------------------------------------------------------------------
# Point 1: Pending To Ready never more than what is left to dispatch
# ---------------------------------------------------------------------------
class TestPendingCappedByDispatch(FrappeTestCase):
	def test_fully_dispatched_from_other_stock(self):
		# MU-SO26-00401 A 180X180X19: 32 / 18.559 ordered, 7.265 ready, 35 / 20.5 dispatched.
		f = qc_figures(False, PcQty(32, 18.559), PcQty(35, 20.5), ready=PcQty(13, 7.265))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (0, 0))

	def test_partly_dispatched_line(self):
		# MU-SO26-00401 A 160X160X16: 12 / 4.418 ordered, nothing ready, 11 / 4.115 dispatched.
		f = qc_figures(False, PcQty(12, 4.418), PcQty(11, 4.115))
		self.assertEqual(f["pending_ready_pc"], 1)
		self.assertAlmostEqual(f["pending_ready_weight"], 4.418 / 12, 6)  # one bar, not 0.303

	def test_bars_sent_heavier_still_leave_a_bar_to_roll(self):
		# MU-SO26-00401 A 160X160X17: 17 / 6.121 ordered, 16 / 6.16 sent.
		f = qc_figures(False, PcQty(17, 6.121), PcQty(16, 6.16))
		self.assertEqual(f["pending_ready_pc"], 1)
		self.assertAlmostEqual(f["pending_ready_weight"], 6.121 / 17, 6)

	def test_dispatch_of_own_production_changes_nothing(self):
		# 10 ordered, 6 made and 4 of those sent: 4 still to roll, as before.
		f = qc_figures(False, PcQty(10, 5), PcQty(4, 2), ready=PcQty(6, 3))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (4, 2))

	def test_return_makes_it_pending_again(self):
		# 10 sent from other stock, 3 returned: dispatch is 7 net, 3 to roll again.
		f = qc_figures(False, PcQty(10, 5), PcQty(7, 3.5), returned=PcQty(3, 1.5))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (3, 1.5))

	def test_line_without_pieces(self):
		f = qc_figures(False, PcQty(0, 5), PcQty(0, 5))
		self.assertEqual(f["pending_ready_weight"], 0)

	def test_report_line(self):
		bulk = FakeBulk([fb7_line("L1", pieces=15, qty=4.79)], dispatch={"L1": (15, 4.82)})
		row = fb7_rows(bulk)[0]
		self.assertEqual(_pq(row, "pending_ready_pc", "pending_ready_weight"), (0, 0))
		self.assertEqual(_pq(row, "balance_pcs", "balance_weight"), (0, 0))


# ---------------------------------------------------------------------------
# Point 3.1: rows made straight into a rejected warehouse
# ---------------------------------------------------------------------------
def _pwo660():
	"""PEN-WO-00660, line FG001785 (5 pcs / 5.25 t, 9.5 m, Quality Required off):
	row 3 made 3 pcs / 3.448 t into Finished Goods, row 4 1 pc / 1.15 t into Rejected."""
	good = fb7_pwo("P3", ready_qty=3.448, ready_pieces=3, warehouse=FG)
	bad = fb7_pwo("P4", ready_qty=1.15, ready_pieces=1, warehouse=REJ)
	return good, bad


class TestMadeIntoRejected(FrappeTestCase):
	def test_figures(self):
		f = qc_figures(False, PcQty(5, 5.25), ZERO, ready=PcQty(3, 3.448), made_rejected=PcQty(1, 1.15))
		self.assertEqual(_pq(f, "ready_pc", "ready_weight"), (3, 3.448))
		self.assertEqual(_pq(f, "qc_accepted_pc", "clearence"), (3, 3.448))
		self.assertEqual(_pq(f, "qc_rejected_pc", "after_clr_rejected"), (1, 1.15))
		self.assertEqual(_pq(f, "under_inspection_pc", "pending_clr"), (0, 0))
		# 5.25 - 3.448: the rejected bar has to be rolled again.
		self.assertEqual(_pq(f, "pending_ready_pc", "pending_ready_weight"), (2, 1.802))

	def test_line_view(self):
		good, bad = _pwo660()
		bulk = FakeBulk([fb7_line("L1", pieces=5, qty=5.25)], pwo=[good, bad], rejected_warehouses=[REJ])
		row = fb7_rows(bulk)[0]
		self.assertEqual(_pq(row, "ready_pc", "ready_weight"), (3, 3.448))
		self.assertEqual(_pq(row, "qc_accepted_pc", "clearence"), (3, 3.448))
		self.assertEqual(_pq(row, "qc_rejected_pc", "after_clr_rejected"), (1, 1.15))
		self.assertEqual(_pq(row, "pending_ready_pc", "pending_ready_weight"), (2, 1.802))
		self.assertEqual(round(row["after_mfg"], 6), 1.802)

	def test_batch_view(self):
		good, bad = _pwo660()
		bulk = FakeBulk([fb7_line("L1", pieces=5, qty=5.25)], pwo=[good, bad], rejected_warehouses=[REJ])
		rows = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		self.assertEqual(_pq(rows["B-SE-P3"], "qc_accepted_pc", "clearence"), (3, 3.448))
		self.assertEqual(_pq(rows["B-SE-P4"], "ready_pc", "ready_weight"), (0, 0))
		self.assertEqual(_pq(rows["B-SE-P4"], "qc_accepted_pc", "clearence"), (0, 0))
		self.assertEqual(_pq(rows["B-SE-P4"], "qc_rejected_pc", "after_clr_rejected"), (1, 1.15))
		self.assertEqual(sum(r["ready_weight"] for r in rows.values()), 3.448)

	def test_qc_line_rejected_at_the_mill_is_not_waiting(self):
		made = fb7_pwo("P1", ready_qty=4, ready_pieces=4, warehouse=QI)
		bad = fb7_pwo("P2", ready_qty=1, ready_pieces=1, warehouse=REJ)
		bulk = FakeBulk([fb7_line("L1", pieces=5, qty=5, quality_required=1)], pwo=[made, bad],
			rejected_warehouses=[REJ])
		row = fb7_rows(bulk)[0]
		self.assertEqual(_pq(row, "qc_accepted_pc", "clearence"), (0, 0))
		self.assertEqual(_pq(row, "under_inspection_pc", "pending_clr"), (4, 4))
		self.assertEqual(_pq(row, "qc_rejected_pc", "after_clr_rejected"), (1, 1))
		self.assertEqual(_pq(row, "pending_ready_pc", "pending_ready_weight"), (1, 1))


# ---------------------------------------------------------------------------
# Point 3.2: Show Batch Wise, dispatch per batch
# ---------------------------------------------------------------------------
class TestBatchWiseDispatch(FrappeTestCase):
	def _bulk(self, by_batch, line_dispatch):
		# MU-SO26-00669 FG001785: 3 batch rows of 1, 2 and 3 pcs; 2 pcs dispatched.
		pwo = [
			fb7_pwo("P1", ready_qty=1.15, ready_pieces=1),
			fb7_pwo("P2", ready_qty=2.3, ready_pieces=2),
			fb7_pwo("P3", ready_qty=3.45, ready_pieces=3),
		]
		bulk = FakeBulk([fb7_line("L1", pieces=6, qty=6.9)], pwo=pwo, dispatch={"L1": line_dispatch})
		bulk._dispatch_by_batch = {"L1": by_batch}
		return bulk

	def test_each_row_takes_its_own_batch(self):
		bulk = self._bulk({"B-SE-P2": PcQty(2, 2.3)}, (2, 2.3))
		rows = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		self.assertEqual(_pq(rows["B-SE-P2"], "dispatch_pcs", "dispatch_weight"), (2, 2.3))
		self.assertEqual(_pq(rows["B-SE-P2"], "rfd_pc", "rfd"), (0, 0))
		for b in ("B-SE-P1", "B-SE-P3"):
			self.assertEqual(_pq(rows[b], "dispatch_pcs", "dispatch_weight"), (0, 0))
			self.assertGreater(rows[b]["rfd_pc"], 0)
		self.assertTrue(all(r["rfd_pc"] >= 0 for r in rows.values()))
		# The order's balance stays the line's, on its first row only (team feedback 13, MAD-201).
		first = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["balance_pcs"] for r in first], [4, None, None])

	def test_dispatch_of_other_batches_goes_on_the_first_row(self):
		bulk = self._bulk({"B-SE-P3": PcQty(1, 1.15), "OTHER": PcQty(1, 1.2)}, (2, 2.35))
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual(sum(r["dispatch_pcs"] for r in rows), 2)
		self.assertAlmostEqual(sum(r["dispatch_weight"] for r in rows), 2.35, 6)
		by_batch = {r["batch_no"]: r for r in rows}
		self.assertEqual(by_batch["B-SE-P3"]["dispatch_pcs"], 1)
		self.assertEqual(rows[0]["dispatch_pcs"] - (1 if rows[0]["batch_no"] == "B-SE-P3" else 0), 1)

	def test_export_total_counts_each_row(self):
		bulk = self._bulk({"B-SE-P2": PcQty(2, 2.3)}, (2, 2.3))
		rows = fb7_rows(bulk, show_batch_wise=1)
		total = po_sheet.export_total_row(po_sheet.get_columns({"show_batch_wise": 1}), rows)
		self.assertEqual((total["dispatch_pcs"], round(total["dispatch_weight"], 6)), (2, 2.3))
		self.assertEqual((total["pcs"], total["balance_pcs"]), (6, 4))


# ---------------------------------------------------------------------------
# Real data (4 Dec production copy): the team's 10 lines, and dispatch per batch
# ---------------------------------------------------------------------------
TEAM_ORDERS = ("MU-SO26-00401", "MU-SO26-00560", "MU-SO26-00530", "MU-SO26-00584")


class TestRealData(FrappeTestCase):
	def setUp(self):
		if not all(frappe.db.exists("Sales Order", so) for so in TEAM_ORDERS):
			self.skipTest("needs production data")

	def test_fully_dispatched_lines_have_nothing_pending(self):
		for so in TEAM_ORDERS:
			for r in po_sheet.get_data(frappe._dict(sales_order=so, type="Manufacturing")):
				if po_sheet.line_is_complete(r):
					self.assertEqual(flt(r["pending_ready_weight"]), 0, (so, r["sales_order_item"]))
				left = max(0, flt(r["total_weight"]) - flt(r["dispatch_weight"]))
				left_pcs = flt(r["pcs"]) - flt(r["dispatch_pcs"])
				if flt(r["pcs"]) > 0 and left_pcs > 0:
					left = max(left, flt(r["total_weight"]) * left_pcs / flt(r["pcs"]))
				self.assertLessEqual(flt(r["pending_ready_weight"]), left + 1e-9, (so, r["sales_order_item"]))

	def test_fg_pending_matches_po_sheet(self):
		from madhav.madhav.report.fg_pending_to_roll import fg_pending_to_roll
		from madhav.madhav.report.po_sheet import sales_status

		for so in TEAM_ORDERS:
			sheet = po_sheet.get_data(frappe._dict(sales_order=so, type="Manufacturing", order_status="Incomplete"))
			lines = sales_status.po_sheet_lines({"sales_order": so, "type": "Manufacturing"}, open_orders_only=True)
			pending = fg_pending_to_roll.pending_lines(lines)
			self.assertAlmostEqual(
				sum(flt(r["pending_ready_weight"]) for r in sheet),
				sum(flt(r["pending_ready_weight"]) for r in pending), 6, so)

	def test_batch_rows_add_up_to_the_line(self):
		for so in TEAM_ORDERS:
			lines = {r["sales_order_item"]: r for r in po_sheet.get_data(frappe._dict(sales_order=so))}
			batch_rows = po_sheet.get_data(frappe._dict(sales_order=so, show_batch_wise=1))
			for line, r in lines.items():
				rows = [b for b in batch_rows if b["sales_order_item"] == line]
				self.assertAlmostEqual(sum(flt(b["dispatch_weight"]) for b in rows), flt(r["dispatch_weight"]), 6,
					(so, line))
				self.assertAlmostEqual(sum(flt(b["dispatch_pcs"]) for b in rows), flt(r["dispatch_pcs"]), 6,
					(so, line))

	def test_dispatch_by_batch_is_the_line_dispatch(self):
		from madhav.madhav.report.po_sheet.bulk import LineDispatch

		lines = frappe.db.sql_list(
			"""select dni.so_detail from `tabDelivery Note Item` dni
			where dni.docstatus = 1 and ifnull(dni.serial_and_batch_bundle, '') != ''
				and ifnull(dni.so_detail, '') != ''
			order by dni.creation desc limit 40"""
		)
		d = LineDispatch(lines)
		checked = 0
		for line in set(lines):
			if any(not (r.serial_and_batch_bundle or r.batch_no) for r in d._dispatch_rows.get(line, [])
					+ d._invoice_rows.get(line, [])):
				continue
			pcs, qty = d.dispatch(line)
			by_batch = d.dispatch_by_batch(line)
			self.assertAlmostEqual(sum(v.qty for v in by_batch.values()), qty, 6, line)
			self.assertAlmostEqual(sum(v.pcs for v in by_batch.values()), pcs, 6, line)
			checked += 1
		self.assertTrue(checked)
