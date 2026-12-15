"""PO Sheet, team feedback 13 (15 Dec 2026), MAD-201: the Show Batch Wise layout.

The team's format (MAD-201 PO Sheet Show batch wise Format.xlsx): the order's
columns, then per batch Batch No, Warehouse, New Length and the batch's Ready /
Reserved / QC figures, then Pending To Ready, Dispatch, SO Balance, RFD and SO
Warehouse. One row per batch; the line's own figures (SO Pcs / Qty, Pending To
Ready, SO Balance) on its first row only; a line without a batch is one row.
"For mill warehouse will not fetch in this; it is extra material under
unplanned": what the mill made into For Mill (EXTRA) has no batch row.
"""

from collections import defaultdict

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import PcQty
from madhav.madhav.report.po_sheet.test_po_sheet import FakeBulk, fb7_line, fb7_pwo, fb7_rows, fb7_sre

FG = "Finished Goods - T"
FOR_MILL = "For Mill (EXTRA) - T"
REJ = "Rejected - T"

TEAM_COLUMNS = [
	"customer", "party_name", "item_code", "item_name", "po_date", "sales_order", "po_no", "length",
	"assorted_length", "pcs", "total_weight", "delivery_date", "rate", "location",
	"batch_no", "warehouse", "new_length",
	"ready_pc", "ready_weight", "reserved_pc", "reserved_weight", "qc_accepted_pc", "clearence",
	"qc_rejected_pc", "after_clr_rejected", "under_inspection_pc", "pending_clr",
	"pending_ready_pc", "pending_ready_weight", "dispatch_pcs", "dispatch_weight",
	"balance_pcs", "balance_weight", "rfd_pc", "rfd", "so_warehouse",
]
FIGURES = [
	"ready_pc", "ready_weight", "reserved_pc", "reserved_weight", "qc_accepted_pc", "clearence",
	"qc_rejected_pc", "after_clr_rejected", "under_inspection_pc", "pending_clr",
	"dispatch_pcs", "dispatch_weight", "rfd_pc", "rfd",
]
LINE_FIGURES = ["pcs", "total_weight", "pending_ready_pc", "pending_ready_weight", "balance_pcs", "balance_weight"]


def sle(warehouse, qty):
	return [frappe._dict(warehouse=warehouse, qty_after_transaction=qty, posting_date=None, posting_time=None,
		creation=None)]


def sre_with_batches(line, warehouse, batches, source="Batch Wise Reservation Tool"):
	"""A reservation with its Serial and Batch Entry rows, as PoSheetBulk loads it."""
	rows = [frappe._dict(batch_no=b, qty=q, pieces=p) for b, p, q in batches]
	r = fb7_sre(line, warehouse, sum(b.qty for b in rows), source=source, pieces=sum(b.pieces for b in rows))
	r.batches = rows
	return r


def by_batch(rows):
	return {r["batch_no"]: r for r in rows}


def pq(row, pcs, qty):
	return (round(flt(row[pcs]), 6), round(flt(row[qty]), 6))


class TestColumns(FrappeTestCase):
	def test_team_column_order(self):
		fields = [c["fieldname"] for c in po_sheet.get_columns({"show_batch_wise": 1})]
		self.assertEqual(fields[:len(TEAM_COLUMNS)], TEAM_COLUMNS)
		labels = {c["fieldname"]: c["label"] for c in po_sheet.get_columns({"show_batch_wise": 1})}
		self.assertEqual((labels["batch_no"], labels["warehouse"], labels["new_length"]),
			("Batch No", "Warehouse", "New Length"))

	def test_lines_view_has_no_batch_columns(self):
		fields = [c["fieldname"] for c in po_sheet.get_columns({})]
		self.assertEqual(fields, [f for f in TEAM_COLUMNS if f not in ("batch_no", "warehouse", "new_length")])


class TestBatchRows(FrappeTestCase):
	def _two_batches(self, **kw):
		# 10 pcs / 10 t ordered; two Finish rows of 4 and 3 pcs; 1 pc of the second rejected.
		transfers = [frappe._dict(item_code=None, source="SE-P2", qty=1.0, pieces=1,
			source_warehouse=FG, target_warehouse=REJ)]
		wo = frappe._dict(name="WO-1", sales_order="SO-FB7", production_item="FG-1", sales_order_item="L1")
		return FakeBulk([fb7_line("L1", pieces=10, qty=10.0)],
			pwo=[fb7_pwo("P1", ready_qty=4.0, ready_pieces=4, work_order="WO-1"),
				fb7_pwo("P2", ready_qty=3.0, ready_pieces=3, work_order="WO-1")],
			work_orders=[wo], wo_se={"WO-1": ["SE-P1", "SE-P2"]},
			rejected_warehouses=[REJ], transfers=transfers, **kw)

	def test_line_figures_on_the_first_row_only(self):
		bulk = self._two_batches(dispatch={"L1": (2, 2.0)})
		bulk._dispatch_by_batch = {"L1": {"B-SE-P1": PcQty(2, 2.0)}}
		rows = fb7_rows(bulk, show_batch_wise=1)
		line = fb7_rows(bulk)[0]
		self.assertEqual([r["batch_no"] for r in rows], ["B-SE-P1", "B-SE-P2"])
		for f in LINE_FIGURES:
			self.assertEqual(rows[0][f], line[f], f)
			self.assertIsNone(rows[1][f], f)
		# Pending To Ready is the line's: 10 - 7 ready + 1 rejected = 4 (not worked out per batch).
		self.assertEqual(pq(rows[0], "pending_ready_pc", "pending_ready_weight"), (4, 4))
		self.assertEqual(pq(rows[0], "balance_pcs", "balance_weight"), (8, 8))
		# The batch figures are each batch's.
		self.assertEqual(pq(rows[0], "ready_pc", "ready_weight"), (4, 4))
		self.assertEqual(pq(rows[1], "qc_rejected_pc", "after_clr_rejected"), (1, 1))
		self.assertEqual(pq(rows[0], "rfd_pc", "rfd"), (2, 2))
		self.assertEqual(pq(rows[1], "rfd_pc", "rfd"), (2, 2))

	def test_reserved_batch_has_its_own_row(self):
		# The team's example: MUBT-16158 reserved 2 pcs / 0.5 t, dispatched, RFD 0.
		bulk = FakeBulk([fb7_line("L1", pieces=68, qty=4.492)],
			pwo=[fb7_pwo("P1", ready_qty=4.0, ready_pieces=60)],
			sre=[sre_with_batches("L1", FG, [("MUBT-16158", 2, 0.5)])],
			sle={"MUBT-16158": sle("Finished Goods RD - T", 0.5)}, dispatch={"L1": (2, 0.5)})
		bulk._dispatch_by_batch = {"L1": {"MUBT-16158": PcQty(2, 0.5)}}
		rows = by_batch(fb7_rows(bulk, show_batch_wise=1))
		self.assertEqual(list(rows), ["B-SE-P1", "MUBT-16158"])
		r = rows["MUBT-16158"]
		self.assertEqual(pq(r, "ready_pc", "ready_weight"), (0, 0))
		self.assertEqual(pq(r, "reserved_pc", "reserved_weight"), (2, 0.5))
		self.assertEqual(pq(r, "qc_accepted_pc", "clearence"), (2, 0.5))
		self.assertEqual(pq(r, "dispatch_pcs", "dispatch_weight"), (2, 0.5))
		self.assertEqual(pq(r, "rfd_pc", "rfd"), (0, 0))
		self.assertEqual(r["warehouse"], "Finished Goods RD - T")
		self.assertEqual(pq(rows["B-SE-P1"], "reserved_pc", "reserved_weight"), (0, 0))
		self.assertEqual(pq(rows["B-SE-P1"], "dispatch_pcs", "dispatch_weight"), (0, 0))

	def test_line_with_only_reserved_batches(self):
		bulk = FakeBulk([fb7_line("L1", pieces=9, qty=3.0)],
			sre=[sre_with_batches("L1", FG, [("R1", 4, 1.0), ("R2", 2, 0.5)])])
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["R1", "R2"])
		self.assertEqual([r["pcs"] for r in rows], [9, None])
		self.assertEqual(pq(rows[0], "pending_ready_pc", "pending_ready_weight"), (3, 1.5))
		self.assertEqual(pq(rows[1], "reserved_pc", "reserved_weight"), (2, 0.5))
		self.assertEqual(rows[0]["warehouse"], FG)  # no stock ledger: the reservation's warehouse

	def test_reservation_in_a_rejected_warehouse_has_no_row(self):
		bulk = FakeBulk([fb7_line("L1", pieces=9, qty=3.0)], rejected_warehouses=[REJ],
			sre=[sre_with_batches("L1", REJ, [("R1", 4, 1.0)])])
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], [""])

	def test_for_mill_batches_are_left_out(self):
		# MU-SO26-00442 FG000407: 73 made for the order, 3 x 2 extra bars into For Mill (EXTRA).
		pwo = [fb7_pwo("P1", ready_qty=4.935, ready_pieces=73)] + [
			fb7_pwo(name, ready_qty=0.2, ready_pieces=2, warehouse=FOR_MILL) for name in ("P2", "P3", "P4")]
		bulk = FakeBulk([fb7_line("L1", pieces=68, qty=4.492)], pwo=pwo)
		bulk.for_mill_warehouses = {FOR_MILL}
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["B-SE-P1"])
		self.assertEqual(pq(rows[0], "ready_pc", "ready_weight"), (73, 4.935))
		# The line view leaves them out too since 16 Dec (they were counted as Ready).
		self.assertEqual(pq(fb7_rows(bulk)[0], "ready_pc", "ready_weight"), (73, 4.935))

	def test_only_for_mill_rows_is_one_row_without_a_batch(self):
		bulk = FakeBulk([fb7_line("L1", pieces=6, qty=1.0)],
			pwo=[fb7_pwo("P1", ready_qty=0.2, ready_pieces=2, warehouse=FOR_MILL)])
		bulk.for_mill_warehouses = {FOR_MILL}
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual(len(rows), 1)
		self.assertEqual((rows[0]["batch_no"], rows[0]["pcs"]), ("", 6))

	def test_line_without_a_batch_is_one_row(self):
		bulk = FakeBulk([fb7_line("L1", pieces=5, qty=2.0)])
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["batch_no"], "")
		self.assertEqual(pq(rows[0], "pending_ready_pc", "pending_ready_weight"), (5, 2))

	def test_trading_line_has_a_row_per_batch(self):
		prs = [
			frappe._dict(name="PR-1", qty=3.0, pieces=6, batch_no="PB-1", warehouse=FG, average_length=6.1),
			frappe._dict(name="PR-2", qty=2.0, pieces=4, batch_no="PB-2", warehouse=FG, average_length=None),
		]
		bulk = FakeBulk([fb7_line("L1", manufacture=0, pieces=12, qty=6.0, warehouse=FG)], pr_items={"L1": prs},
			sle={"PB-1": sle(FG, 3.0), "PB-2": sle(FG, 2.0)})
		rows = by_batch(fb7_rows(bulk, type="", show_batch_wise=1))
		self.assertEqual(list(rows), ["PB-1", "PB-2"])
		self.assertEqual(pq(rows["PB-1"], "ready_pc", "ready_weight"), (6, 3))
		self.assertEqual(pq(rows["PB-2"], "qc_accepted_pc", "clearence"), (4, 2))
		self.assertEqual(rows["PB-1"]["new_length"], "6.1")
		self.assertEqual(rows["PB-1"]["pcs"], 12)
		self.assertIsNone(rows["PB-2"]["pcs"])

	def test_return_goes_on_its_batch_row(self):
		bulk = self._two_batches(dispatch={"L1": (3, 3.0)}, returned={"L1": (1, 1.0)})
		bulk._dispatch_by_batch = {"L1": {"B-SE-P1": PcQty(1, 1.0), "B-SE-P2": PcQty(2, 2.0)}}
		bulk.returned_by_batch = lambda line: {"B-SE-P2": PcQty(1, 1.0)}
		rows = by_batch(fb7_rows(bulk, show_batch_wise=1))
		self.assertEqual(pq(rows["B-SE-P1"], "qc_rejected_pc", "after_clr_rejected"), (0, 0))
		self.assertEqual(pq(rows["B-SE-P2"], "qc_rejected_pc", "after_clr_rejected"), (2, 2))

	def test_hold_rejected_goes_on_its_batch_row(self):
		hold = {"L1": [frappe._dict(batch="R2", qty=0.5, pieces=2, source_warehouse="QI - T", target_warehouse=REJ)]}
		bulk = FakeBulk([fb7_line("L1", pieces=9, qty=3.0)], rejected_warehouses=[REJ], hold_transfers=hold,
			sre=[sre_with_batches("L1", FG, [("R1", 4, 1.0), ("R2", 2, 0.5)])])
		rows = by_batch(fb7_rows(bulk, show_batch_wise=1))
		self.assertEqual(pq(rows["R1"], "qc_rejected_pc", "after_clr_rejected"), (0, 0))
		self.assertEqual(pq(rows["R2"], "qc_rejected_pc", "after_clr_rejected"), (2, 0.5))

	def test_rows_add_up_to_the_line(self):
		bulk = self._two_batches(
			dispatch={"L1": (4, 4.0)}, returned={"L1": (1, 1.0)},
			sre=[sre_with_batches("L1", FG, [("R1", 2, 2.0)]), fb7_sre("L1", FG, 0.5, pieces=1)],
			given={"L1": [frappe._dict(batch_no="B-SE-P1", transfer_qty=1.0, transfer_pieces=1)]},
		)
		bulk._dispatch_by_batch = {"L1": {"B-SE-P1": PcQty(1, 1.0), "R1": PcQty(2, 2.0), "OTHER": PcQty(1, 1.0)}}
		rows = fb7_rows(bulk, show_batch_wise=1)
		line = fb7_rows(bulk)[0]
		self.assertEqual([r["batch_no"] for r in rows], ["B-SE-P1", "B-SE-P2", "R1"])
		for f in FIGURES + LINE_FIGURES:
			self.assertAlmostEqual(sum(flt(r[f]) for r in rows), flt(line[f]), 6, f)
		# The Total row of the batch view is the line view's.
		columns = po_sheet.get_columns({"show_batch_wise": 1})
		batch_total = po_sheet.export_total_row(columns, rows)
		line_total = po_sheet.export_total_row(po_sheet.get_columns({}), [line])
		for f in FIGURES + LINE_FIGURES:
			self.assertAlmostEqual(batch_total[f], line_total[f], 6, f)

	def test_finished_order_keeps_later_rows_blank(self):
		rows = [{"so_status": "Completed", "pending_ready_pc": 3, "pending_ready_weight": 1.0, "after_mfg": 1.0},
			{"so_status": "Completed", "pending_ready_pc": None, "pending_ready_weight": None, "after_mfg": None}]
		for r in rows:
			po_sheet.clear_pending_production_of_finished_order(r)
		self.assertEqual([r["pending_ready_pc"] for r in rows], [0, None])
		self.assertEqual(po_sheet.clear_pending_production_of_finished_order({"so_status": "Closed"})["pending_ready_pc"], 0)

	def test_total_hook_adds_every_row(self):
		import os

		js = open(os.path.join(frappe.get_app_path("madhav", "madhav", "report", "po_sheet"), "po_sheet.js")).read()
		hook = js[js.index("function madhav_po_sheet_column_total"):]
		self.assertNotIn("sales_order_item", hook)  # no more counting a line once over its rows
		self.assertIn("report_column_total(values, cell)", hook)


class TestRealData(FrappeTestCase):
	"""12 Dec production copy."""

	def test_team_line_mu_so26_00442(self):
		if not frappe.db.exists("Sales Order Item", {"parent": "MU-SO26-00442", "item_code": "FG000407"}):
			self.skipTest("MU-SO26-00442 FG000407 not on this site")
		filters = frappe._dict(sales_order=["MU-SO26-00442"], item_code=["FG000407"], type="")
		line = po_sheet.get_data(filters)
		rows = po_sheet.get_data(frappe._dict(filters, show_batch_wise=1))
		self.assertEqual(len(line), 1)
		line = line[0]
		batches = [r["batch_no"] for r in rows]
		for extra in ("MUBT-16158", "MUBT-16159", "MUBT-16160"):
			self.assertNotIn(extra, batches)
		for_mill = set(frappe.get_all("Warehouse", filters={"warehouse_name": "For Mill (EXTRA)"}, pluck="name"))
		self.assertFalse(any(set(r["warehouse"].split(", ")) <= for_mill for r in rows if r["warehouse"]))
		self.assertEqual(rows[0]["pcs"], line["pcs"])
		self.assertEqual(rows[0]["pending_ready_weight"], line["pending_ready_weight"])
		self.assertTrue(all(r["pcs"] is None for r in rows[1:]))

	def test_every_line_adds_up(self):
		# Every order on the site: each line of the line view has its batch rows,
		# whose figures add up to the line's. Since 16 Dec neither view counts what
		# the mill made into For Mill (EXTRA), so Ready adds up too. QC Accepted /
		# Under Inspection can differ on a QC line whose stock was written off
		# from Quality Inspection (the batch rows take each write-off off its own
		# batch, the line view off the line's accepted).
		if not frappe.db.exists("Sales Order", "MU-SO26-00442"):
			self.skipTest("needs production data")
		lines = {r["sales_order_item"]: r for r in po_sheet.get_data(frappe._dict(type=""))}
		rows = defaultdict(list)
		for r in po_sheet.get_data(frappe._dict(type="", show_batch_wise=1)):
			rows[r["sales_order_item"]].append(r)
		self.assertEqual(set(rows), set(lines))
		self.assertTrue(any(len(v) > 1 for v in rows.values()))
		for line, l in lines.items():
			for f in LINE_FIGURES + ["reserved_pc", "reserved_weight", "qc_rejected_pc", "after_clr_rejected",
					"dispatch_pcs", "dispatch_weight", "ready_pc", "ready_weight"]:
				self.assertAlmostEqual(sum(flt(r[f]) for r in rows[line]), flt(l[f]), 3, (l["sales_order"], line, f))
			self.assertTrue(all(r[f] is None for r in rows[line][1:] for f in LINE_FIGURES), line)
			self.assertLessEqual(sum(flt(r["ready_weight"]) for r in rows[line]), flt(l["ready_weight"]) + 0.001, line)
