# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 11, 2.1 (8 Dec 2026, tracker MAD-195): Pending To Ready was
negative on MU-SO26-00566 A 110X110X12 (601 pcs ordered, 618 ready, 543 sent:
-17 pcs). More ready than ordered is nothing to make: never below 0, in pieces
or qty, and the Total row adds the rows as shown."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import PcQty, qc_figures
from madhav.madhav.report.po_sheet.test_po_sheet import FakeBulk, fb7_line, fb7_pwo, fb7_rows


class TestPendingNeverNegative(FrappeTestCase):
	def test_team_line_more_pieces_ready_than_ordered(self):
		f = qc_figures(False, PcQty(601, 133.0), PcQty(543, 117.6), ready=PcQty(618, 133.828))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (0, 0))

	def test_more_weight_ready_fewer_pieces(self):
		# 10 bars ordered, 9 heavier bars ready: 1 bar to make, no weight.
		f = qc_figures(False, PcQty(10, 5), PcQty(0, 0), ready=PcQty(9, 5.2))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (1, 0))

	def test_reserved_above_the_order(self):
		# MU-SO26-00307 on the 4 Dec copy: 53 pcs ordered, 96 reserved (-43 before).
		f = qc_figures(False, PcQty(53, 10), PcQty(0, 0), reserved=PcQty(96, 18))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (0, 0))

	def test_rejected_still_asks_again_after_over_making(self):
		# 10 ordered, 12 ready, 3 rejected: 1 still to make, in pieces too.
		f = qc_figures(False, PcQty(10, 10), PcQty(0, 0), ready=PcQty(12, 12), rejected=PcQty(3, 3))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (1, 1))

	def test_report_rows_and_total(self):
		bulk = FakeBulk(
			[fb7_line("L1", pieces=601, qty=133.0), fb7_line("L2", item="FG-2", pieces=23, qty=5.4)],
			pwo=[fb7_pwo("P1", ready_qty=133.828, ready_pieces=618)],
		)
		rows = fb7_rows(bulk)
		by_line = {r["sales_order_item"]: r for r in rows}
		self.assertEqual(by_line["L1"]["pending_ready_pc"], 0)
		self.assertEqual(by_line["L2"]["pending_ready_pc"], 23)
		total = po_sheet.export_total_row(
			[{"fieldname": "location", "fieldtype": "Data"}, {"fieldname": "pending_ready_pc", "fieldtype": "Float"}, {"fieldname": "pending_ready_weight", "fieldtype": "Float"}],
			rows,
		)
		self.assertEqual(total["pending_ready_pc"], 23)


class TestPendingOnLocalData(FrappeTestCase):
	"""The team's order and the orders that showed negatives on the 4 Dec copy."""

	def test_no_negative_pending(self):
		orders = [so for so in ("MU-SO26-00566", "MU-SO26-00307", "MU-SO26-00376") if frappe.db.exists("Sales Order", so)]
		if not orders:
			self.skipTest("orders not on this site")
		for so in orders:
			for batch_wise in (0, 1):
				rows = po_sheet.get_data(frappe._dict(sales_order=so, type="", show_batch_wise=batch_wise))
				for r in rows:
					self.assertGreaterEqual(flt(r["pending_ready_pc"]), 0, (so, r["item_name"], batch_wise))
					self.assertGreaterEqual(flt(r["pending_ready_weight"]), 0, (so, r["item_name"], batch_wise))
		team = [r for r in po_sheet.get_data(frappe._dict(sales_order="MU-SO26-00566", type=""))
			if r["item_name"].startswith("A 110X110X12")]
		if team:
			self.assertEqual(team[0]["pending_ready_pc"], 0)
