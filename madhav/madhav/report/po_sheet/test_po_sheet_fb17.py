"""PO Sheet, team feedback 17 (17 Dec 2026), MAD-226 / 239.

"In current entries it is working properly but in old entries problem still
exists": Show Batch Wise, Warehouse filter "for", still listed For Mill (EXTRA)
batches (MU-SO26-00344, 00381, 00407, 00416, 00420, 00422, 00432, 00433,
00435). On the 16 Dec copy they were of two kinds:

1. Bars of the line's own production moved into For Mill (EXTRA) by a Material
   Transfer, mostly when the order was closed (8 Dec: MU-SO26-00416 MUBT-14477,
   MU-SO26-00422 MUBT-14481), still counted as Ready and RFD on the line. They
   now come off the line like bars written off.
2. Batches reserved to the line from For Mill and delivered long ago
   (MU-SO26-00381 MUBT-12413 ...), Reserved = Dispatch, RFD 0: no batch row of
   their own any more; their Reserved and Dispatch stay on the line.

For Mill stock still reserved to a line (not delivered in full) keeps its row,
as Reserved (team feedback 16).
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import bulk as bulk_module
from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import PcQty
from madhav.madhav.report.po_sheet.test_po_sheet import FakeBulk, fb7_line, fb7_pwo, fb7_rows, fb7_sre

FG = "Finished Goods - T"
FOR_MILL = "For Mill (EXTRA) - T"


def pq(row, pcs, qty):
	return (round(flt(row[pcs]), 6), round(flt(row[qty]), 6))


class ForMillBulk(FakeBulk):
	"""FakeBulk with For Mill (EXTRA), batch balances and what was moved there."""

	def __init__(self, *args, moved=None, balance=None, written_off=None, by_batch=None, **kwargs):
		super().__init__(*args, **kwargs)
		self.for_mill_warehouses = {FOR_MILL}
		self._moved = moved or {}
		self._balance = balance or {}
		self._written_off = written_off or {}
		self._dispatch_by_batch = by_batch or {}

	def moved_to_for_mill(self, batch_no):
		return self._moved.get(batch_no, 0)

	def batch_warehouse_qty(self, item_code, batch_no):
		return dict(self._balance.get(batch_no, {}))


def made_bulk(status="Closed", **kwargs):
	"""10 pcs / 10 t ordered; the line's Finish rows made 4 pcs / 4 t (B-SE-P1) and 3 pcs / 3 t (B-SE-P2)."""
	wo = frappe._dict(name="WO-1", sales_order="SO-FB7", production_item="FG-1", sales_order_item="L1")
	return ForMillBulk([fb7_line("L1", pieces=10, qty=10.0)],
		pwo=[fb7_pwo("P1", ready_qty=4.0, ready_pieces=4, work_order="WO-1"),
			fb7_pwo("P2", ready_qty=3.0, ready_pieces=3, work_order="WO-1")],
		work_orders=[wo], wo_se={"WO-1": ["SE-P1", "SE-P2"]}, **kwargs)


def rows_of(bulk, status="Closed", **filters):
	from madhav.madhav.report.po_sheet import test_po_sheet

	keep = test_po_sheet.SO.status
	test_po_sheet.SO.status = status
	try:
		rows = fb7_rows(bulk, **filters)
	finally:
		test_po_sheet.SO.status = keep
	for r in rows:
		po_sheet.clear_pending_production_of_finished_order(r)
	return rows


# ----------------------------------------------------------------------------
# 1. Own production moved into For Mill (EXTRA)
# ----------------------------------------------------------------------------


class TestMovedIntoForMill(FrappeTestCase):
	def test_closed_line_no_longer_counts_them_ready(self):
		bulk = made_bulk(moved={"B-SE-P1": 4.0}, balance={"B-SE-P1": {FOR_MILL: 4.0}, "B-SE-P2": {FG: 3.0}})
		row = rows_of(bulk)[0]
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (3, 3))
		self.assertEqual(pq(row, "rfd_pc", "rfd"), (3, 3))
		self.assertEqual(row["warehouse"], FG)  # For Mill is not the line's

	def test_batch_wise_has_no_for_mill_row(self):
		bulk = made_bulk(moved={"B-SE-P1": 4.0}, balance={"B-SE-P1": {FOR_MILL: 4.0}, "B-SE-P2": {FG: 3.0}})
		rows = rows_of(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["B-SE-P2"])
		self.assertFalse([r for r in rows if "for mill" in (r["warehouse"] or "").lower()])
		self.assertEqual(pq(rows[0], "ready_pc", "ready_weight"), (3, 3))

	def test_moved_and_sold_since(self):
		# MU-SO26-00376 MUBT-12512: moved on 8 Dec, delivered from For Mill without an order on 16 Dec.
		bulk = made_bulk(moved={"B-SE-P1": 4.0}, balance={"B-SE-P2": {FG: 3.0}})
		rows = rows_of(bulk, show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["B-SE-P2"])

	def test_part_of_a_batch(self):
		bulk = made_bulk(moved={"B-SE-P1": 2.0}, balance={"B-SE-P1": {FG: 2.0, FOR_MILL: 2.0}, "B-SE-P2": {FG: 3.0}})
		row = rows_of(bulk)[0]
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (5, 5))
		rows = {r["batch_no"]: r for r in rows_of(bulk, show_batch_wise=1)}
		self.assertEqual(pq(rows["B-SE-P1"], "ready_pc", "ready_weight"), (2, 2))
		self.assertEqual(rows["B-SE-P1"]["warehouse"], FG)

	def test_open_line_asks_for_them_again(self):
		# MU-SO26-00464: 9.863 t moved to For Mill on 19 Oct and delivered to MU-SO26-00459.
		before = rows_of(made_bulk(), status="To Deliver and Bill")[0]
		after = rows_of(made_bulk(moved={"B-SE-P1": 4.0}), status="To Deliver and Bill")[0]
		self.assertEqual(pq(before, "pending_ready_pc", "pending_ready_weight"), (3, 3))
		self.assertEqual(pq(after, "pending_ready_pc", "pending_ready_weight"), (7, 7))

	def test_written_off_first_never_twice(self):
		# Issued out of For Mill after the move: written off already, not taken off again.
		bulk = made_bulk(moved={"B-SE-P1": 4.0}, written_off={"B-SE-P1": 4.0})
		self.assertEqual(pq(rows_of(bulk)[0], "ready_pc", "ready_weight"), (3, 3))

	def test_reserved_back_to_the_line(self):
		# Moved to For Mill, then reserved to the same line again: Reserved, not Ready.
		sre = fb7_sre("L1", FOR_MILL, 4.0, pieces=4)
		sre.batches = [frappe._dict(batch_no="B-SE-P1", qty=4.0, pieces=4)]
		sre.delivered_qty = 0
		bulk = made_bulk(moved={"B-SE-P1": 4.0}, balance={"B-SE-P1": {FOR_MILL: 4.0}, "B-SE-P2": {FG: 3.0}}, sre=[sre])
		row = rows_of(bulk, status="To Deliver and Bill")[0]
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (3, 3))
		self.assertEqual(pq(row, "reserved_pc", "reserved_weight"), (4, 4))
		self.assertEqual(pq(row, "pending_ready_pc", "pending_ready_weight"), (3, 3))

	def test_without_a_move_nothing_changes(self):
		bulk = made_bulk(balance={"B-SE-P1": {FG: 4.0}, "B-SE-P2": {FG: 3.0}})
		self.assertEqual(pq(rows_of(bulk)[0], "ready_pc", "ready_weight"), (7, 7))
		self.assertEqual(len(rows_of(bulk, show_batch_wise=1)), 2)

	def test_rows_add_up_to_the_line(self):
		bulk = made_bulk(moved={"B-SE-P1": 2.0}, balance={"B-SE-P1": {FG: 2.0, FOR_MILL: 2.0}, "B-SE-P2": {FG: 3.0}})
		line = rows_of(bulk)[0]
		rows = rows_of(bulk, show_batch_wise=1)
		for f in ("ready_pc", "ready_weight", "rfd_pc", "rfd", "reserved_weight", "dispatch_weight"):
			self.assertAlmostEqual(sum(flt(r.get(f)) for r in rows), flt(line[f]), 6, f)


# ----------------------------------------------------------------------------
# 2. Reservations of For Mill stock delivered in full
# ----------------------------------------------------------------------------


def reserved_line_bulk(warehouse=FOR_MILL, delivered=0.5, dispatched=0.5):
	sre = fb7_sre("L1", warehouse, 0.5, pieces=2)
	sre.batches = [frappe._dict(batch_no="R1", qty=0.5, pieces=2)]
	sre.delivered_qty = delivered
	return ForMillBulk([fb7_line("L1", pieces=9, qty=3.0)], sre=[sre],
		dispatch={"L1": (2 if dispatched else 0, dispatched)},
		by_batch={"L1": {"R1": PcQty(2, dispatched)}} if dispatched else {},
		balance={})


class TestDeliveredForMillReservation(FrappeTestCase):
	def test_no_batch_row_figures_stay_on_the_line(self):
		# MU-SO26-00381 MUBT-12413: reserved from For Mill, delivered on 29 Sep.
		rows = rows_of(reserved_line_bulk(), show_batch_wise=1)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["batch_no"], "")
		self.assertNotIn("For Mill", rows[0]["warehouse"] or "")
		self.assertEqual(pq(rows[0], "reserved_pc", "reserved_weight"), (2, 0.5))
		self.assertEqual(pq(rows[0], "dispatch_pcs", "dispatch_weight"), (2, 0.5))

	def test_lines_view_is_unchanged(self):
		row = rows_of(reserved_line_bulk())[0]
		self.assertEqual(pq(row, "reserved_pc", "reserved_weight"), (2, 0.5))
		self.assertEqual(pq(row, "dispatch_pcs", "dispatch_weight"), (2, 0.5))

	def test_still_to_deliver_keeps_its_row(self):
		rows = rows_of(reserved_line_bulk(delivered=0.2, dispatched=0.2), status="To Deliver and Bill", show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["R1"])
		self.assertEqual(rows[0]["warehouse"], FOR_MILL)
		self.assertEqual(pq(rows[0], "reserved_pc", "reserved_weight"), (2, 0.5))

	def test_not_delivered_keeps_its_row(self):
		rows = rows_of(reserved_line_bulk(delivered=0, dispatched=0), status="To Deliver and Bill", show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["R1"])

	def test_delivered_from_another_warehouse_keeps_its_row(self):
		rows = rows_of(reserved_line_bulk(warehouse=FG), show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["R1"])

	def test_delivered_from_another_warehouse_now_in_for_mill_has_no_row(self):
		# Local browser check, 18 Dec: MU-SO26-00557 MUBT-15522, reserved from Finished Goods, delivered in
		# full; the rest of the batch moved into For Mill when the order was closed.
		bulk = reserved_line_bulk(warehouse=FG)
		bulk._balance = {"R1": {FOR_MILL: 4.3, FG: 0.049}}
		rows = rows_of(bulk, show_batch_wise=1)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["batch_no"], "")
		self.assertNotIn("For Mill", rows[0]["warehouse"] or "")
		self.assertEqual(pq(rows[0], "reserved_pc", "reserved_weight"), (2, 0.5))
		self.assertEqual(pq(rows[0], "dispatch_pcs", "dispatch_weight"), (2, 0.5))

	def test_still_to_deliver_now_in_for_mill_keeps_its_row(self):
		bulk = reserved_line_bulk(warehouse=FG, delivered=0.2, dispatched=0.2)
		bulk._balance = {"R1": {FOR_MILL: 0.3}}
		rows = rows_of(bulk, status="To Deliver and Bill", show_batch_wise=1)
		self.assertEqual([r["batch_no"] for r in rows], ["R1"])


# ----------------------------------------------------------------------------
# 3. Real data (16 Dec copy): the team's rows
# ----------------------------------------------------------------------------

TEAM_ROWS = {
	"MU-SO26-00344": ["MUBT-15744"], "MU-SO26-00381": ["MUBT-12416", "MUBT-12413", "MUBT-12434"],
	"MU-SO26-00407": ["MUBT-11767", "MUBT-11766"], "MU-SO26-00416": ["MUBT-14477"], "MU-SO26-00420": ["MUBT-11800"],
	"MU-SO26-00422": ["MUBT-14481"], "MU-SO26-00432": ["MUBT-12370"], "MU-SO26-00433": ["MUBT-12379", "MUBT-12377"],
	"MU-SO26-00435": ["MUBT-12048"],
}


class TestTeamRowsOnRealData(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Stock Entry", {"name": "MUST26-10992", "docstatus": 1}):
			self.skipTest("the 8 Dec close moves are not on this site")

	def test_moved_qty_of_the_closed_orders_bars(self):
		got = bulk_module.moved_to_for_mill_qty(
			["MUBT-14477", "MUBT-14481", "MUBT-12512", "MUBT-12413"], {"For Mill (EXTRA) - MUPL"})
		self.assertAlmostEqual(got.get("MUBT-14477"), 0.438, 3)
		self.assertAlmostEqual(got.get("MUBT-14481"), 1.325, 3)
		self.assertAlmostEqual(got.get("MUBT-12512"), 4.133, 3)
		self.assertAlmostEqual(got.get("MUBT-12413"), 29.89, 3)

	def test_no_for_mill_rows_left_for_the_team(self):
		rows = po_sheet.get_data(frappe._dict(sales_order=list(TEAM_ROWS), type="Manufacturing", show_batch_wise=1))
		team = {(so, b) for so, batches in TEAM_ROWS.items() for b in batches}
		shown = [(r["sales_order"], r["batch_no"]) for r in rows if (r["sales_order"], r.get("batch_no")) in team]
		self.assertEqual(shown, [])
		self.assertFalse([r for r in rows if "for mill" in (r.get("warehouse") or "").lower()])

	def test_closed_line_ready_without_the_moved_bars(self):
		from unittest.mock import patch

		item = frappe.db.get_value("Batch", "MUBT-14477", "item")
		filters = frappe._dict(sales_order="MU-SO26-00416", type="Manufacturing")

		def ready(rows):
			return sum((PcQty(r["ready_pc"], r["ready_weight"]) for r in rows if r["item_code"] == item), PcQty(0, 0))

		after = ready(po_sheet.get_data(filters))
		with patch.object(bulk_module, "moved_to_for_mill_qty", return_value={}):
			before = ready(po_sheet.get_data(filters))
		# The whole order closed on 8 Dec: MUBT-14477's 2 bars (0.438 t) and the others moved with it.
		self.assertGreaterEqual(before.pcs - after.pcs, 2)
		self.assertGreaterEqual(before.qty - after.qty, 0.438 - 0.0005)
		self.assertGreaterEqual(after.qty, 0)
