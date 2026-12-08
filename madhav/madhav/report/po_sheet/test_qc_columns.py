# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet QC columns (team feedback 7: PO 3, PO 4, PO 5; answer Q5, 3 Dec 2026).

Reserved, QC Accepted, QC Rejected, Under Inspection and RFD in pieces and
qty; Pending To Ready = SO - Ready - Reserved + Rejected.
"""

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import (
	ZERO,
	PcQty,
	qc_figures,
	reservation_split,
	transfer_split,
)
from madhav.madhav.report.po_sheet.test_po_sheet import FakeBulk, fb7_line, fb7_pwo, fb7_rows, fb7_sre

QI, FG, REJ, MILL = "QI - T", "Finished Goods - T", "Rejected - T", "For Mill (EXTRA) - T"


def st(source, qty, pieces, frm, to, item="FG-1"):
	return frappe._dict(item_code=item, source=source, qty=qty, pieces=pieces, source_warehouse=frm,
		target_warehouse=to)


class TestQcFigures(FrappeTestCase):
	def test_line_without_qc_accepts_what_is_made_and_reserved(self):
		f = qc_figures(False, PcQty(20, 10), PcQty(4, 2), ready=PcQty(10, 5), reserved=PcQty(4, 2))
		self.assertEqual((f["qc_accepted_pc"], f["clearence"]), (14, 7))
		self.assertEqual((f["under_inspection_pc"], f["pending_clr"]), (0, 0))
		self.assertEqual((f["reserved_pc"], f["reserved_weight"]), (4, 2))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (6, 3))  # 10 - 5 - 2
		self.assertEqual((f["rfd_pc"], f["rfd"]), (10, 5))  # accepted - dispatched

	def test_qc_line_waits_until_a_transfer_decides(self):
		# 10 pcs / 5 t made into QI, 6 / 3 accepted, 2 / 1 rejected, the rest waits.
		f = qc_figures(True, PcQty(20, 10), ZERO, ready=PcQty(10, 5), rejected=PcQty(2, 1),
			accepted_production=PcQty(6, 3))
		self.assertEqual((f["qc_accepted_pc"], f["clearence"]), (6, 3))
		self.assertEqual((f["qc_rejected_pc"], f["after_clr_rejected"]), (2, 1))
		self.assertEqual((f["under_inspection_pc"], f["pending_clr"]), (2, 1))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (12, 6))  # 10 - 5 + 1

	def test_qc_line_reservation_in_qc_waits_and_rejection_stays_reserved(self):
		# Tool reserved 4 t: 1 t still in QC, 2 t accepted (now in FG), 1 t rejected (released).
		f = qc_figures(True, PcQty(0, 10), ZERO, reserved=PcQty(0, 3), reserved_in_qc=PcQty(0, 1),
			hold_rejected=PcQty(0, 1))
		self.assertEqual(f["reserved_weight"], 4)
		self.assertEqual(f["clearence"], 2)
		self.assertEqual(f["after_clr_rejected"], 1)
		self.assertEqual(f["pending_clr"], 1)
		self.assertEqual(f["pending_ready_weight"], 7)  # 10 - 4 + 1: the rejected tonne is needed again

	def test_production_given_away_leaves_ready_and_accepted(self):
		f = qc_figures(False, PcQty(10, 10), ZERO, ready=PcQty(10, 10), given=PcQty(3, 3))
		self.assertEqual((f["ready_pc"], f["clearence"], f["pending_ready_weight"]), (7, 7, 3))
		f = qc_figures(True, PcQty(10, 10), ZERO, ready=PcQty(10, 10), given=PcQty(3, 3),
			accepted_production=PcQty(10, 10))
		self.assertEqual((f["clearence"], f["pending_clr"]), (7, 0))

	def test_accepted_never_exceeds_ready_and_reserved(self):
		# MU-SO26-00509: Stock Transfer moved 18.965 of 18.93 made.
		f = qc_figures(True, PcQty(20, 20), ZERO, ready=PcQty(20, 18.93), accepted_production=PcQty(20, 18.965))
		self.assertEqual((f["qc_accepted_pc"], f["clearence"], f["pending_clr"]), (20, 18.93, 0))

	def test_over_made_line_with_rejections(self):
		# 10 ordered, 12 made, 3 rejected: 1 still to make.
		f = qc_figures(False, PcQty(0, 10), ZERO, ready=PcQty(0, 12), rejected=PcQty(0, 3))
		self.assertEqual(f["pending_ready_weight"], 1)

	def test_transfer_split(self):
		rows = [
			{"qty": 3, "pieces": "6", "source_warehouse": QI, "target_warehouse": FG},
			{"qty": 1, "pieces": 2, "source_warehouse": QI, "target_warehouse": REJ},
			{"qty": 0.5, "pieces": 1, "source_warehouse": FG, "target_warehouse": REJ},  # after acceptance
			{"qty": 9, "pieces": 9, "source_warehouse": FG, "target_warehouse": MILL},  # not a QC decision
			{"qty": 9, "pieces": 9, "source_warehouse": QI, "target_warehouse": "QI 2 - T"},
			{"qty": 1, "pieces": 2, "source_warehouse": FG, "target_warehouse": QI},  # back to QC
			{"qty": 1, "pieces": 2, "source_warehouse": REJ, "target_warehouse": QI},  # not accepted before
		]
		accepted, rejected, late = transfer_split(rows, {QI, "QI 2 - T"}, {REJ})
		self.assertEqual(accepted, PcQty(4, 2))
		self.assertEqual(rejected, PcQty(3, 1.5))
		self.assertEqual(late, PcQty(1, 0.5))

	def test_reservation_split_counts_free_stock_sources_only(self):
		rows = [
			{"reserved_qty": 2, "pieces": 4, "warehouse": MILL, "from_voucher_type": "Batch Wise Reservation Tool"},
			{"reserved_qty": 1, "pieces": 2, "warehouse": QI, "from_voucher_type": "Party Transfer"},
			{"reserved_qty": 3, "pieces": 3, "warehouse": FG, "from_voucher_type": "Stock Upload"},
			{"reserved_qty": 50, "pieces": 9, "warehouse": FG, "from_voucher_type": "Finish Work Order"},
			{"reserved_qty": 40, "pieces": 9, "warehouse": FG, "from_voucher_type": "Stock Transfer"},
			{"reserved_qty": 30, "pieces": 9, "warehouse": FG, "from_voucher_type": None},
			{"reserved_qty": 7, "pieces": 9, "warehouse": REJ, "from_voucher_type": "Party Transfer"},
		]
		reserved, in_qc = reservation_split(rows, {QI}, {REJ})
		self.assertEqual(reserved, PcQty(9, 6))
		self.assertEqual(in_qc, PcQty(2, 1))


class TestQcColumnsOnRows(FrappeTestCase):
	"""The figures as _build_rows gives them."""

	def _qc_line_bulk(self, qc=1, **extra):
		line = fb7_line("L1", pieces=20, qty=10, quality_required=qc)
		wo = frappe._dict(name="WO-1", sales_order="SO-FB7", production_item="FG-1", sales_order_item="L1")
		kw = dict(
			work_orders=[wo],
			pwo=[fb7_pwo("P1", ready_qty=5, ready_pieces=10, work_order="WO-1", warehouse=QI)],
			wo_se={"WO-1": ["SE-P1"]},
			transfers=[st("SE-P1", 3, "6", QI, FG), st("SE-P1", 1, "2", QI, REJ)],
			rejected_warehouses=[REJ],
			sre=[fb7_sre("L1", FG, 3, source="Stock Transfer", pieces=6),
				fb7_sre("L1", QI, 2, pieces=4), fb7_sre("L1", FG, 1.5, pieces=3)],
			hold_transfers={"L1": [st("HOLD-1", 0.5, 1, QI, REJ)]},
			dispatch={"L1": (4, 2)},
		)
		kw.update(extra)
		return FakeBulk([line], **kw)

	def test_qc_line_partial_accept_and_reject(self):
		row = fb7_rows(self._qc_line_bulk())[0]
		# Made 10 / 5 into QI: 6 / 3 accepted, 2 / 1 rejected, 2 / 1 waiting.
		# Tool: 2 t held in QI, 1.5 t accepted (in FG), 0.5 t rejected.
		self.assertEqual((row["ready_pc"], row["ready_weight"]), (10, 5))
		self.assertEqual((row["reserved_pc"], row["reserved_weight"]), (8, 4))
		self.assertEqual((row["qc_accepted_pc"], row["clearence"]), (9, 4.5))
		self.assertEqual((row["qc_rejected_pc"], row["after_clr_rejected"]), (3, 1.5))
		self.assertEqual((row["under_inspection_pc"], row["pending_clr"]), (6, 3))
		self.assertEqual((row["pending_ready_pc"], row["pending_ready_weight"]), (5, 2.5))  # 10 - 5 - 4 + 1.5
		self.assertEqual((row["rfd_pc"], row["rfd"]), (5, 2.5))

	def test_same_line_without_qc_accepts_everything(self):
		row = fb7_rows(self._qc_line_bulk(qc=0))[0]
		# 5 made + 4 reserved - 1.5 rejected; nothing under inspection.
		self.assertEqual(row["clearence"], 7.5)
		self.assertEqual(row["pending_clr"], 0)

	def test_made_straight_into_finished_goods_counts_as_accepted(self):
		bulk = self._qc_line_bulk(pwo=[fb7_pwo("P1", ready_qty=5, ready_pieces=10, work_order="WO-1", warehouse=FG)],
			transfers=[], sre=[], hold_transfers={})
		row = fb7_rows(bulk)[0]
		self.assertEqual(row["clearence"], 5)
		self.assertEqual(row["pending_clr"], 0)

	def test_made_into_finished_goods_moved_to_qc_and_back(self):
		# MU-SO26-00434 line 1f0capk15d: 0.99 made into Finished Goods RD,
		# STE-26-0465 to QC, STE-26-0467 back: accepted once, not twice.
		bulk = self._qc_line_bulk(pwo=[fb7_pwo("P1", ready_qty=0.99, ready_pieces=3, work_order="WO-1", warehouse=FG)],
			transfers=[st("SE-P1", 0.99, "3", FG, QI), st("SE-P1", 0.99, "3", QI, FG)], sre=[], hold_transfers={})
		row = fb7_rows(bulk)[0]
		self.assertEqual((row["qc_accepted_pc"], row["clearence"], row["pending_clr"]), (3, 0.99, 0))
		bulk = self._qc_line_bulk(pwo=[fb7_pwo("P1", ready_qty=0.99, ready_pieces=3, work_order="WO-1", warehouse=FG)],
			transfers=[st("SE-P1", 0.99, "3", FG, QI)], sre=[], hold_transfers={})
		row = fb7_rows(bulk)[0]
		self.assertEqual((row["clearence"], row["pending_clr"]), (0, 0.99))

	def test_batch_rows_carry_the_line_reservations_once(self):
		bulk = self._qc_line_bulk(pwo=[
			fb7_pwo("P1", ready_qty=5, ready_pieces=10, work_order="WO-1", warehouse=QI),
			fb7_pwo("P2", ready_qty=2, ready_pieces=4, work_order="WO-1", warehouse=QI)])
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual(len(rows), 2)
		self.assertEqual([r["reserved_weight"] for r in rows], [4, 0])
		self.assertEqual([r["clearence"] for r in rows], [4.5, 0])  # P2 not inspected yet
		self.assertEqual([r["pending_clr"] for r in rows], [3, 2])
		self.assertEqual([r["after_clr_rejected"] for r in rows], [1.5, 0])
		line = fb7_rows(bulk)[0]
		for f in ("reserved_weight", "clearence", "pending_clr", "after_clr_rejected", "qc_accepted_pc"):
			self.assertAlmostEqual(sum(r[f] for r in rows), line[f], 6, f)

	def test_production_given_to_another_order(self):
		given = {"L1": [frappe._dict(batch_no="B-SE-P1", transfer_qty=1, transfer_pieces=2)]}
		bulk = self._qc_line_bulk(qc=0, given=given, transfers=[], sre=[], hold_transfers={})
		row = fb7_rows(bulk)[0]
		self.assertEqual((row["ready_pc"], row["ready_weight"]), (8, 4))
		self.assertEqual(row["clearence"], 4)
		batch = fb7_rows(bulk, show_batch_wise=1)[0]
		self.assertEqual(batch["ready_weight"], 4)

	def test_trading_qc_line_waits_while_in_quality_inspection(self):
		pr = frappe._dict(name="PR-1", qty=10, pieces=20, batch_no="PB-1", warehouse=QI, average_length=None)
		sle = {"PB-1": [
			frappe._dict(warehouse=QI, qty_after_transaction=4, posting_date=None, posting_time=None, creation=2),
			frappe._dict(warehouse=FG, qty_after_transaction=6, posting_date=None, posting_time=None, creation=1),
		]}
		bulk = FakeBulk([fb7_line("L1", manufacture=0, pieces=20, qty=10, warehouse=FG, quality_required=1)],
			pr_items={"L1": [pr]}, sle=sle)
		row = fb7_rows(bulk, type="")[0]
		self.assertEqual((row["qc_accepted_pc"], row["clearence"]), (12, 6))
		self.assertEqual((row["under_inspection_pc"], row["pending_clr"]), (8, 4))


class TestQcColumnsRealData(FrappeTestCase):
	"""2 Dec production copy: the column identities hold on every line of the QC orders."""

	def test_identities_on_real_qc_orders(self):
		orders = frappe.get_all("Sales Order", filters={"docstatus": 1, "quality_required": 1},
			order_by="name desc", limit=15, pluck="name")
		if not orders:
			self.skipTest("no order with QC on this site")
		for so in orders:
			for r in po_sheet.get_data(frappe._dict(sales_order=so, type="")):
				for pc, qty in (("qc_accepted_pc", "clearence"), ("under_inspection_pc", "pending_clr")):
					self.assertGreaterEqual(r[qty], -1e-9, (so, r["sales_order_item"], qty))
				# RFD Qty = Accepted − Dispatch, except no pieces ready to dispatch → 0
				# (the PO 9 pieces rule, applied to RFD after the 3 Dec browser check).
				if r["pcs"] > 0 and r["rfd_pc"] <= 0:
					self.assertEqual(r["rfd"], 0, (so, r["sales_order_item"]))
				else:
					self.assertAlmostEqual(r["rfd"], r["clearence"] - r["dispatch_weight"], 6)
				self.assertAlmostEqual(r["rfd_pc"], r["qc_accepted_pc"] - r["dispatch_pcs"], 6)
				if r["pending_clr"] > 1e-9:
					# Something waits only when the accepted and rejected don't cover all of it.
					# The mill's own rejects are not in Ready (team feedback 10, 3.1).
					self.assertAlmostEqual(
						r["ready_weight"] + r["reserved_weight"] - r["clearence"]
						- (r["after_clr_rejected"] - r.get("mill_rejected_weight", 0)),
						r["pending_clr"], 6)
