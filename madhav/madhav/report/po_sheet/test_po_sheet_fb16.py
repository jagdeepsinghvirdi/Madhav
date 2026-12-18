"""PO Sheet, team feedback 16 (16 Dec 2026).

1. MAD-201: "Batch number is visible although we don't have any ready qty/pcs
   and reserved qty/pcs" (Show Batch Wise, STP00264): batch rows with every
   figure 0 are left out.
2. MAD-226: "in case show batch wise selected then filter of warehouse is not
   working ... Further qty of formill also exists": the Warehouse column listed
   every warehouse the batch had passed through (the item's stock there, not
   the batch's), so "for mill" found batches sitting in Finished Goods or gone.
3. Item 10: "In Trading, extra stock is added as one manual line in the
   Purchase Receipt and it should not reflect in the PO Sheet": receipt rows
   into For Mill (EXTRA) are not the line's.
4. Item 13: bars a Finish Work Order made into Restraight, Rework or Bubbling
   showed as QC Accepted before inspection (MUBT-17558 in Restraight).
5. Item 9: a receipt that takes several lengths shows each length, with its
   pieces and batch, on its own row (Show Batch Wise), also when one receipt row
   holds several batches in its bundle.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import bulk as bulk_module
from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import PcQty
from madhav.madhav.report.po_sheet.test_po_sheet import FakeBulk, fb7_line, fb7_pwo, fb7_rows, fb7_sre

FG = "Finished Goods - T"
QI = "QI - T"
FOR_MILL = "For Mill (EXTRA) - T"
REJ = "Rejected - T"
RESTRAIGHT = "Restraight - T"
FIGURES = [
	"ready_pc", "ready_weight", "reserved_pc", "reserved_weight", "qc_accepted_pc", "clearence",
	"qc_rejected_pc", "after_clr_rejected", "under_inspection_pc", "pending_clr",
	"dispatch_pcs", "dispatch_weight", "rfd_pc", "rfd",
]
LINE_FIGURES = ["pcs", "total_weight", "pending_ready_pc", "pending_ready_weight", "balance_pcs", "balance_weight"]


def pq(row, pcs, qty):
	return (round(flt(row[pcs]), 6), round(flt(row[qty]), 6))


def sle(*pairs):
	"""Ledger rows as the bulk loader gives them: (warehouse, qty after transaction) of the item."""
	return [frappe._dict(warehouse=w, qty_after_transaction=q, posting_date=None, posting_time=None, creation=i)
		for i, (w, q) in enumerate(pairs)]


class BatchBalanceBulk(FakeBulk):
	"""FakeBulk with the batch's own balance per warehouse, as PoSheetBulk has since feedback 16."""

	def __init__(self, *args, balance=None, **kwargs):
		super().__init__(*args, **kwargs)
		self._balance = balance or {}

	def batch_warehouse_qty(self, item_code, batch_no):
		return dict(self._balance.get(batch_no, {}))


def two_batch_bulk(**kwargs):
	"""10 pcs / 10 t ordered; Finish rows of 4 and 3 pcs (batches B-SE-P1, B-SE-P2) of the line's Work Order."""
	wo = frappe._dict(name="WO-1", sales_order="SO-FB7", production_item="FG-1", sales_order_item="L1")
	cls = kwargs.pop("cls", FakeBulk)
	return cls([fb7_line("L1", pieces=10, qty=10.0)],
		pwo=[fb7_pwo("P1", ready_qty=4.0, ready_pieces=4, work_order="WO-1"),
			fb7_pwo("P2", ready_qty=3.0, ready_pieces=3, work_order="WO-1")],
		work_orders=[wo], wo_se={"WO-1": ["SE-P1", "SE-P2"]}, **kwargs)


def line_totals(rows):
	return {f: round(sum(flt(r.get(f)) for r in rows), 6) for f in FIGURES}


# ----------------------------------------------------------------------------
# 1. MAD-201: no batch row that carries nothing
# ----------------------------------------------------------------------------


class TestEmptyBatchRows(FrappeTestCase):
	def test_batch_written_off_has_no_row(self):
		# B-SE-P1 (4 pcs) issued out by a Material Issue: nothing of it left on the line.
		bulk = two_batch_bulk()
		bulk._written_off = {"B-SE-P1": 4.0}
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["B-SE-P2"])

	def test_line_figures_move_to_the_first_row_left(self):
		bulk = two_batch_bulk()
		bulk._written_off = {"B-SE-P1": 4.0}
		rows = fb7_rows(bulk, show_batch_wise=1)
		line = fb7_rows(bulk)[0]
		self.assertEqual(rows[0]["batch_no"], "B-SE-P2")
		for f in LINE_FIGURES:
			self.assertEqual(rows[0][f], line[f], f)
		# 10 ordered, 3 ready (4 issued out): 7 still to make, 10 to send.
		self.assertEqual(pq(rows[0], "pending_ready_pc", "pending_ready_weight"), (7, 7))
		self.assertEqual(pq(rows[0], "balance_pcs", "balance_weight"), (10, 10))

	def test_rows_still_add_up_to_the_line(self):
		bulk = two_batch_bulk()
		bulk._written_off = {"B-SE-P1": 4.0}
		line = fb7_rows(bulk)[0]
		totals = line_totals(fb7_rows(bulk, show_batch_wise=1))
		for f in FIGURES:
			self.assertAlmostEqual(totals[f], flt(line[f]), 6, f)

	def test_every_batch_empty_is_one_row_without_a_batch(self):
		# The team's STP00264 lines: every batch given away or issued out.
		bulk = two_batch_bulk()
		bulk._written_off = {"B-SE-P1": 4.0, "B-SE-P2": 3.0}
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual(len(rows), 1)
		self.assertEqual((rows[0]["batch_no"], rows[0]["new_length"], rows[0]["warehouse"]), ("", "", ""))
		self.assertEqual(rows[0]["pcs"], 10)
		self.assertEqual(pq(rows[0], "pending_ready_pc", "pending_ready_weight"), (10, 10))
		self.assertTrue(all(abs(flt(rows[0][f])) < 1e-9 for f in FIGURES))

	def test_batch_given_away_has_no_row(self):
		bulk = two_batch_bulk(given={"L1": [frappe._dict(batch_no="B-SE-P2", transfer_qty=3.0, transfer_pieces=3)]})
		self.assertEqual([r["batch_no"] for r in fb7_rows(bulk, show_batch_wise=1)], ["B-SE-P1"])

	def test_dispatched_batch_keeps_its_row(self):
		# Nothing ready to dispatch, but it was dispatched: the row shows that.
		bulk = two_batch_bulk(dispatch={"L1": (3, 3.0)})
		bulk._dispatch_by_batch = {"L1": {"B-SE-P2": PcQty(3, 3.0)}}
		rows = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		self.assertEqual(list(rows), ["B-SE-P1", "B-SE-P2"])
		self.assertEqual(pq(rows["B-SE-P2"], "dispatch_pcs", "dispatch_weight"), (3, 3))
		self.assertEqual(pq(rows["B-SE-P2"], "rfd_pc", "rfd"), (0, 0))

	def test_only_rejected_batch_keeps_its_row(self):
		transfers = [frappe._dict(item_code=None, source="SE-P2", qty=3.0, pieces=3, source_warehouse=FG,
			target_warehouse=REJ)]
		bulk = two_batch_bulk(rejected_warehouses=[REJ], transfers=transfers)
		rows = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		self.assertEqual(pq(rows["B-SE-P2"], "qc_rejected_pc", "after_clr_rejected"), (3, 3))

	def test_lines_view_is_unchanged(self):
		bulk = two_batch_bulk()
		bulk._written_off = {"B-SE-P1": 4.0, "B-SE-P2": 3.0}
		rows = fb7_rows(bulk)
		self.assertEqual(len(rows), 1)
		self.assertEqual(pq(rows[0], "ready_pc", "ready_weight"), (0, 0))

	def test_closed_order_line(self):
		# clear_pending_production_of_finished_order runs on the row left.
		bulk = two_batch_bulk()
		bulk._written_off = {"B-SE-P1": 4.0}
		rows = fb7_rows(bulk, show_batch_wise=1)
		for r in rows:
			r["so_status"] = "Closed"
			po_sheet.clear_pending_production_of_finished_order(r)
		self.assertEqual(rows[0]["pending_ready_pc"], 0)


# ----------------------------------------------------------------------------
# 2. MAD-226: the Warehouse column is where the batch is now
# ----------------------------------------------------------------------------


class TestBatchWarehouse(FrappeTestCase):
	def test_warehouse_is_where_the_batch_is_now(self):
		# The item's ledger shows stock in Finished Goods and For Mill (other
		# batches); the batch itself is only in Finished Goods.
		bulk = two_batch_bulk(cls=BatchBalanceBulk,
			sle={"B-SE-P1": sle((FOR_MILL, 40.0), (FG, 100.0)), "B-SE-P2": sle((FG, 100.0))},
			balance={"B-SE-P1": {FG: 4.0}, "B-SE-P2": {FG: 3.0}})
		rows = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		self.assertEqual(rows["B-SE-P1"]["warehouse"], FG)

	def test_column_filter_for_mill_finds_only_batches_there(self):
		bulk = two_batch_bulk(cls=BatchBalanceBulk,
			sle={"B-SE-P1": sle((FOR_MILL, 40.0), (FG, 100.0)), "B-SE-P2": sle((FOR_MILL, 40.0), (FG, 100.0))},
			balance={"B-SE-P1": {FG: 4.0}, "B-SE-P2": {FOR_MILL: 3.0}})
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows if "for mill" in r["warehouse"].lower()], ["B-SE-P2"])

	def test_batch_gone_shows_the_warehouse_it_was_made_into(self):
		# Moved to For Mill when its order closed, then sold: nothing left anywhere.
		bulk = two_batch_bulk(cls=BatchBalanceBulk, sle={"B-SE-P1": sle((FOR_MILL, 40.0), (FG, 100.0))},
			balance={})
		rows = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		self.assertEqual(rows["B-SE-P1"]["warehouse"], FG)

	def test_reserved_batch_warehouse(self):
		sre = fb7_sre("L1", FG, 0.5, pieces=2)
		sre.batches = [frappe._dict(batch_no="R1", qty=0.5, pieces=2)]
		bulk = BatchBalanceBulk([fb7_line("L1", pieces=9, qty=3.0)], sre=[sre],
			sle={"R1": sle((FOR_MILL, 7.0), ("Finished Goods RD - T", 0.5))}, balance={"R1": {"Finished Goods RD - T": 0.5}})
		self.assertEqual(fb7_rows(bulk, show_batch_wise=1)[0]["warehouse"], "Finished Goods RD - T")

	def test_trading_batch_out_of_quality_inspection_is_accepted(self):
		# The item still has other batches in Quality Inspection; this one was moved to Finished Goods.
		pr = frappe._dict(name="PR-1", qty=3.0, pieces=6, batch_no="PB-1", warehouse=QI, average_length=6.1)
		bulk = BatchBalanceBulk([fb7_line("L1", manufacture=0, pieces=6, qty=3.0, quality_required=1)],
			pr_items={"L1": [pr]}, sle={"PB-1": sle((QI, 25.0), (FG, 60.0))}, balance={"PB-1": {FG: 3.0}})
		for filters in ({}, {"show_batch_wise": 1}):
			row = fb7_rows(bulk, type="", **filters)[0]
			self.assertEqual(pq(row, "under_inspection_pc", "pending_clr"), (0, 0), filters)
			self.assertEqual(pq(row, "qc_accepted_pc", "clearence"), (6, 3), filters)

	def test_trading_batch_in_rejected_counts_only_its_own_qty(self):
		pr = frappe._dict(name="PR-1", qty=3.0, pieces=6, batch_no="PB-1", warehouse=QI, average_length=None)
		bulk = BatchBalanceBulk([fb7_line("L1", manufacture=0, pieces=6, qty=3.0)], rejected_warehouses=[REJ],
			pr_items={"L1": [pr]}, sle={"PB-1": sle((REJ, 9.0), (FG, 60.0))}, balance={"PB-1": {REJ: 1.0, FG: 2.0}})
		row = fb7_rows(bulk, type="")[0]
		self.assertEqual(pq(row, "qc_rejected_pc", "after_clr_rejected"), (2, 1))


class TestBatchBalanceOnRealData(FrappeTestCase):
	"""The bulk loader's batch balance is ERPNext's own batch qty per warehouse."""

	BATCHES = ("MUBT-12648", "MUBT-13234", "MUBT-15371", "MUBT-14238", "MUBT-16946")

	def test_matches_erpnext_batch_qty(self):
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		batches = [b for b in self.BATCHES if frappe.db.exists("Batch", b)]
		if not batches:
			self.skipTest("batches of the 16 Dec production copy not on this site")
		balances = bulk_module.batch_warehouse_balances(batches)
		for b in batches:
			item = frappe.db.get_value("Batch", b, "item")
			want = {r.warehouse: flt(r.qty, 6) for r in get_batch_qty(batch_no=b) if flt(r.qty, 6) > 0}
			self.assertEqual(balances.get((item, b), {}), want, b)

	def test_closed_order_batches_moved_to_for_mill_and_sold(self):
		# MU-SO26-00388 (the team's screenshot, Tonk): its batches were moved to For
		# Mill (EXTRA) when it closed and then sold; they showed "Finished Goods -
		# MUPL, For Mill (EXTRA) - MUPL" or "For Mill (EXTRA) - MUPL".
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		if not frappe.db.exists("Sales Order", "MU-SO26-00388"):
			self.skipTest("MU-SO26-00388 not on this site")
		rows = po_sheet.get_data(frappe._dict(sales_order="MU-SO26-00388", type="Manufacturing", show_batch_wise=1))
		for r in rows:
			self.assertNotIn("For Mill", r.get("warehouse") or "", r.get("batch_no"))
			if not r.get("batch_no"):
				continue
			now = sorted(x.warehouse for x in get_batch_qty(batch_no=r["batch_no"]) if flt(x.qty, 6) > 0)
			if now:
				self.assertEqual(r["warehouse"], ", ".join(now), r["batch_no"])
		# Since team feedback 17 the bars moved into For Mill when the order
		# closed are off its lines (test_po_sheet_fb17), so few or no batch rows are left.


# ----------------------------------------------------------------------------
# 3. Item 10: trading extra stock received into For Mill (EXTRA)
# ----------------------------------------------------------------------------


class TestTradingForMill(FrappeTestCase):
	def _bulk(self):
		prs = [
			frappe._dict(name="PR-1", qty=6.0, pieces=12, batch_no="PB-1", warehouse=FG, average_length=6.0),
			# The extra bars: one manual row of the same receipt, into For Mill (EXTRA).
			frappe._dict(name="PR-2", qty=1.0, pieces=2, batch_no="PB-2", warehouse=FOR_MILL, average_length=6.0),
		]
		bulk = FakeBulk([fb7_line("L1", manufacture=0, pieces=12, qty=6.0, warehouse=FG)], pr_items={"L1": prs},
			sle={"PB-1": sle((FG, 6.0)), "PB-2": sle((FOR_MILL, 1.0))})
		bulk.for_mill_warehouses = {FOR_MILL}
		return bulk

	def test_lines_view_leaves_it_out(self):
		row = fb7_rows(self._bulk(), type="Trading")[0]
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (12, 6))
		self.assertEqual(pq(row, "rfd_pc", "rfd"), (12, 6))
		self.assertEqual(row["warehouse"], FG)

	def test_batch_wise_has_no_row_for_it(self):
		rows = fb7_rows(self._bulk(), type="Trading", show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["PB-1"])

	def test_reserved_from_for_mill_still_counts(self):
		# Reserving For Mill stock to the line (tool / Party Transfer) makes it the line's: Reserved, as before.
		bulk = self._bulk()
		bulk._sre = [fb7_sre("L1", FOR_MILL, 0.5, pieces=1)]
		row = fb7_rows(bulk, type="Trading")[0]
		self.assertEqual(pq(row, "reserved_pc", "reserved_weight"), (1, 0.5))


# ----------------------------------------------------------------------------
# 4. Item 13: Restraight / Rework / Bubbling wait for QC
# ----------------------------------------------------------------------------


class TestRestraightAwaitsQc(FrappeTestCase):
	def _bulk(self, transfers=(), qc=1, warehouse=RESTRAIGHT):
		# The team's example: 2 bars (MUBT-17558) made into Restraight, 3 into Quality Inspection.
		wo = frappe._dict(name="WO-1", sales_order="SO-FB7", production_item="FG-1", sales_order_item="L1")
		bulk = FakeBulk([fb7_line("L1", pieces=5, qty=5.0, quality_required=qc)],
			pwo=[fb7_pwo("P1", ready_qty=2.0, ready_pieces=2, work_order="WO-1", warehouse=warehouse),
				fb7_pwo("P2", ready_qty=3.0, ready_pieces=3, work_order="WO-1", warehouse=QI)],
			work_orders=[wo], wo_se={"WO-1": ["SE-P1", "SE-P2"]}, rejected_warehouses=[REJ],
			transfers=list(transfers))
		bulk.awaiting_qc_warehouses = {RESTRAIGHT, "Rework - T", "Bubbling - T"}
		return bulk

	def _views(self, bulk):
		line = fb7_rows(bulk)[0]
		batch = {r["batch_no"]: r for r in fb7_rows(bulk, show_batch_wise=1)}
		return line, batch["B-SE-P1"]

	def test_made_into_restraight_is_under_inspection(self):
		for row in self._views(self._bulk()):
			self.assertEqual(pq(row, "qc_accepted_pc", "clearence"), (0, 0))
			self.assertEqual(pq(row, "rfd_pc", "rfd"), (0, 0))
		line, batch = self._views(self._bulk())
		self.assertEqual(pq(line, "under_inspection_pc", "pending_clr"), (5, 5))
		self.assertEqual(pq(batch, "under_inspection_pc", "pending_clr"), (2, 2))
		self.assertEqual(pq(batch, "ready_pc", "ready_weight"), (2, 2))

	def test_rework_and_bubbling_too(self):
		for warehouse in ("Rework - T", "Bubbling - T"):
			line, batch = self._views(self._bulk(warehouse=warehouse))
			self.assertEqual(pq(batch, "qc_accepted_pc", "clearence"), (0, 0), warehouse)
			self.assertEqual(pq(batch, "under_inspection_pc", "pending_clr"), (2, 2), warehouse)

	def test_accepted_once_moved_on(self):
		moved = frappe._dict(item_code=None, source="SE-P1", qty=2.0, pieces=2, source_warehouse=RESTRAIGHT,
			target_warehouse=FG)
		line, batch = self._views(self._bulk([moved]))
		self.assertEqual(pq(batch, "qc_accepted_pc", "clearence"), (2, 2))
		self.assertEqual(pq(batch, "under_inspection_pc", "pending_clr"), (0, 0))
		self.assertEqual(pq(line, "qc_accepted_pc", "clearence"), (2, 2))
		self.assertEqual(pq(line, "rfd_pc", "rfd"), (2, 2))

	def test_rejected_from_restraight(self):
		rejected = frappe._dict(item_code=None, source="SE-P1", qty=2.0, pieces=2, source_warehouse=RESTRAIGHT,
			target_warehouse=REJ)
		line, batch = self._views(self._bulk([rejected]))
		self.assertEqual(pq(batch, "qc_rejected_pc", "after_clr_rejected"), (2, 2))
		self.assertEqual(pq(batch, "qc_accepted_pc", "clearence"), (0, 0))
		self.assertEqual(pq(batch, "under_inspection_pc", "pending_clr"), (0, 0))
		# Rejected bars are made again.
		self.assertEqual(pq(line, "pending_ready_pc", "pending_ready_weight"), (2, 2))

	def test_line_without_qc_unchanged(self):
		# A line without QC accepts what is made, wherever it waits (Quality Inspection too).
		line, batch = self._views(self._bulk(qc=0))
		self.assertEqual(pq(line, "qc_accepted_pc", "clearence"), (5, 5))
		self.assertEqual(pq(batch, "qc_accepted_pc", "clearence"), (2, 2))

	def test_finished_goods_still_accepted_at_once(self):
		line, batch = self._views(self._bulk(warehouse=FG))
		self.assertEqual(pq(batch, "qc_accepted_pc", "clearence"), (2, 2))

	def test_bulk_loader_knows_the_warehouses(self):
		names = {"Restraight - MUPL", "Rework - MUPL", "Bubbling - MUPL"}
		if not all(frappe.db.exists("Warehouse", w) for w in names):
			self.skipTest("Madhav warehouses not on this site")
		bulk = bulk_module.PoSheetBulk([])
		self.assertTrue(names <= bulk.awaiting_qc_warehouses)
		self.assertFalse(bulk.awaiting_qc_warehouses & bulk.qc_warehouses)

	def test_real_line_mu_so26_00706(self):
		# Production copy of 16 Dec: MUBT-16946, 2 bars FG000864 made into Restraight on 15 Dec, still there.
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		if not frappe.db.exists("Batch", "MUBT-16946"):
			self.skipTest("MUBT-16946 not on this site")
		if not any(r.warehouse == "Restraight - MUPL" and flt(r.qty) > 0 for r in get_batch_qty(batch_no="MUBT-16946")):
			self.skipTest("MUBT-16946 has left Restraight")
		rows = po_sheet.get_data(frappe._dict(sales_order="MU-SO26-00706", type="Manufacturing", show_batch_wise=1))
		row = next(r for r in rows if r["batch_no"] == "MUBT-16946")
		self.assertEqual(row["warehouse"], "Restraight - MUPL")
		self.assertEqual(pq(row, "qc_accepted_pc", "clearence"), (0, 0))
		self.assertEqual(pq(row, "under_inspection_pc", "pending_clr"), (2, 0.455))
		self.assertEqual(pq(row, "rfd_pc", "rfd"), (0, 0))


# ----------------------------------------------------------------------------
# 5. Item 9: each length of a receipt on its own row
# ----------------------------------------------------------------------------


def receipt_row(name, qty, pieces, batch_no="", bundle=None, length=None, warehouse=QI):
	return frappe._dict(name=name, qty=qty, received_qty=qty, pieces=pieces, batch_no=batch_no, warehouse=warehouse,
		average_length=length, length_size_inch=0, sales_order="SO-FB7", sales_order_item="L1",
		serial_and_batch_bundle=bundle)


class TestMultiLengthReceipt(FrappeTestCase):
	def test_receipt_rows_of_each_length(self):
		# Demo RDPROS26-00496 (16 Dec): FS000209 line, 40 pcs of 12.174 m (MUBT-17010) and 30 of 12.0 m (MUBT-17011).
		prs = [receipt_row("PR-2", 3.434, 40, "MUBT-17010", length=12.174),
			receipt_row("PR-3", 3.434, 30, "MUBT-17011", length=12.0)]
		bulk = FakeBulk([fb7_line("L1", manufacture=0, pieces=70, qty=6.868, warehouse=FG, quality_required=1)],
			pr_items={"L1": prs}, sle={"MUBT-17010": sle((QI, 3.434)), "MUBT-17011": sle((QI, 6.868))})
		rows = fb7_rows(bulk, type="Trading", show_batch_wise=1)
		self.assertEqual([(r["batch_no"], r["new_length"]) for r in rows], [("MUBT-17010", "12.174"), ("MUBT-17011", "12.0")])
		self.assertEqual([pq(r, "ready_pc", "ready_weight") for r in rows], [(40, 3.434), (30, 3.434)])
		self.assertEqual([pq(r, "under_inspection_pc", "pending_clr") for r in rows], [(40, 3.434), (30, 3.434)])
		# The Lines view keeps one row per order line.
		self.assertEqual(len(fb7_rows(bulk, type="Trading")), 1)

	def _split(self, rows, entries):
		def fake_get_all(doctype, in_field, values, filters=None, fields=None, order_by=None, or_in_fields=None):
			self.assertEqual(doctype, "Serial and Batch Entry")
			return [frappe._dict(e) for e in entries if e["parent"] in set(values)]

		with patch.object(bulk_module, "_get_all", fake_get_all):
			return bulk_module.split_by_bundle_batches(rows)

	def test_row_with_several_batches_in_its_bundle_is_split(self):
		# ERPNext fills Batch No only for a bundle of one batch.
		rows = self._split([receipt_row("PR-1", 6.0, 50, bundle="SABB-1")], [
			dict(parent="SABB-1", batch_no="PB-A", qty=4.0, pieces=30),
			dict(parent="SABB-1", batch_no="PB-B", qty=2.0, pieces=20),
		])
		self.assertEqual([(r.batch_no, r.qty, r.pieces) for r in rows], [("PB-A", 4.0, 30), ("PB-B", 2.0, 20)])
		self.assertEqual(len({r.name for r in rows}), 2)
		self.assertTrue(all(r.sales_order_item == "L1" and r.average_length is None for r in rows))

	def test_pieces_shared_by_weight_when_the_bundle_has_none(self):
		rows = self._split([receipt_row("PR-1", 6.0, 50, bundle="SABB-1")], [
			dict(parent="SABB-1", batch_no="PB-A", qty=4.0, pieces=0),
			dict(parent="SABB-1", batch_no="PB-B", qty=2.0, pieces=0),
		])
		self.assertEqual([r.pieces for r in rows], [33, 17])

	def test_row_with_its_batch_is_left_as_it_is(self):
		row = receipt_row("PR-1", 6.0, 50, batch_no="PB-A", bundle="SABB-1")
		rows = self._split([row], [dict(parent="SABB-1", batch_no="PB-A", qty=6.0, pieces=50)])
		self.assertEqual(rows, [row])

	def test_split_rows_show_one_row_per_length(self):
		rows = self._split([receipt_row("PR-1", 6.0, 50, bundle="SABB-1")], [
			dict(parent="SABB-1", batch_no="PB-A", qty=4.0, pieces=30),
			dict(parent="SABB-1", batch_no="PB-B", qty=2.0, pieces=20),
		])
		bulk = BatchBalanceBulk([fb7_line("L1", manufacture=0, pieces=50, qty=6.0, quality_required=1)],
			pr_items={"L1": rows}, balance={"PB-A": {QI: 4.0}, "PB-B": {FG: 2.0}})
		bulk.batch_length = {"PB-A": 6.0, "PB-B": 5.5}.get
		out = fb7_rows(bulk, type="Trading", show_batch_wise=1)
		self.assertEqual([(r["batch_no"], r["new_length"]) for r in out], [("PB-A", "6.0"), ("PB-B", "5.5")])
		self.assertEqual([pq(r, "ready_pc", "ready_weight") for r in out], [(30, 4), (20, 2)])
		# PB-A waits in Quality Inspection, PB-B is out of it.
		self.assertEqual([pq(r, "qc_accepted_pc", "clearence") for r in out], [(0, 0), (20, 2)])
		line = fb7_rows(bulk, type="Trading")[0]
		self.assertEqual(pq(line, "under_inspection_pc", "pending_clr"), (30, 4))
