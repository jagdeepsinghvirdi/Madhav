"""PO Sheet Ready (16 Dec 2026): two findings of our own checks on 15 Dec.

1. The line view counted bars the mill made into For Mill (EXTRA) as Ready
   (and so QC Accepted and RFD): 132 open lines, 267.7 t on the 12 Dec copy.
   They are extra stock, not the line's; Show Batch Wise already left them out
   (MAD-201).
2. A Finish Work Order row made unplanned (Variation ticked, Old Sales Order =
   the order) counted on every line of its item: MU-SO26-00695 showed one
   unplanned FG001624 bar as Ready on all four FG001624 lines and two FG001681
   bars rejected on all six FG001681 lines. It belongs to the line of its Old
   Work Order (the order's own Work Order it was taken from).
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.test_po_sheet import SO, FakeBulk, fb7_line, fb7_pwo, fb7_rows, fb7_sre

FG = "Finished Goods - T"
FOR_MILL = "For Mill (EXTRA) - T"
REJ = "Rejected - T"


def pq(row, pcs, qty):
	return (flt(row[pcs]), round(flt(row[qty]), 3))


def by_line(rows):
	return {r["sales_order_item"]: r for r in rows}


def unplanned_pwo(name, old_work_order, ready_qty, ready_pieces, warehouse=FG, item="FG-1"):
	"""A Finish row made unplanned: its own new Work Order has no order; the order's is the Old Work Order."""
	row = fb7_pwo(name, item=item, ready_qty=ready_qty, ready_pieces=ready_pieces, work_order="WO-UNPLANNED-" + name,
		warehouse=warehouse)
	row.update(sales_order="", old_sales_order=SO.name, variation=1, make_it_unplanned=1, old_work_order=old_work_order)
	return row


def two_line_bulk(extra_pwo=(), **kwargs):
	"""Two lines of the same item, each with its own Work Order and Finish row."""
	lines = [fb7_line("L1", pieces=10, qty=10.0), fb7_line("L2", pieces=10, qty=10.0)]
	wos = [frappe._dict(name=f"WO-{i}", sales_order=SO.name, production_item="FG-1", sales_order_item=f"L{i}")
		for i in (1, 2)]
	pwo = [fb7_pwo("P1", ready_qty=3.0, ready_pieces=3, work_order="WO-1"),
		fb7_pwo("P2", ready_qty=5.0, ready_pieces=5, work_order="WO-2"), *extra_pwo]
	bulk = FakeBulk(lines, work_orders=wos, pwo=pwo, **kwargs)
	bulk.for_mill_warehouses = {FOR_MILL}
	return bulk


class TestForMillIsNotReady(FrappeTestCase):
	def _bulk(self, sre=()):
		# MU-SO26-00442 FG000407: 73 made for the order, 3 x 2 extra bars into For Mill (EXTRA).
		pwo = [fb7_pwo("P1", ready_qty=4.935, ready_pieces=73)] + [
			fb7_pwo(name, ready_qty=0.2, ready_pieces=2, warehouse=FOR_MILL) for name in ("P2", "P3", "P4")]
		bulk = FakeBulk([fb7_line("L1", pieces=80, qty=5.4)], pwo=pwo, sre=sre)
		bulk.for_mill_warehouses = {FOR_MILL}
		return bulk

	def test_line_view_leaves_for_mill_bars_out_of_ready(self):
		row = fb7_rows(self._bulk())[0]
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (73, 4.935))
		self.assertEqual(pq(row, "rfd_pc", "rfd"), (73, 4.935))

	def test_pending_to_ready_asks_for_what_is_still_short(self):
		# 80 ordered, 73 made for the line: 7 still to make (was 1 with the 6 extra bars counted).
		row = fb7_rows(self._bulk())[0]
		self.assertEqual(pq(row, "pending_ready_pc", "pending_ready_weight"), (7, 0.465))

	def test_line_view_and_batch_view_give_the_same_ready(self):
		bulk = self._bulk()
		line = fb7_rows(bulk)[0]
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual(pq(line, "ready_pc", "ready_weight"),
			(sum(flt(r["ready_pc"]) for r in rows), round(sum(flt(r["ready_weight"]) for r in rows), 3)))

	def test_a_line_made_only_into_for_mill_has_nothing_ready(self):
		bulk = FakeBulk([fb7_line("L1", pieces=6, qty=1.0)],
			pwo=[fb7_pwo("P1", ready_qty=0.2, ready_pieces=2, warehouse=FOR_MILL)])
		bulk.for_mill_warehouses = {FOR_MILL}
		row = fb7_rows(bulk)[0]
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (0, 0))
		self.assertEqual(pq(row, "pending_ready_pc", "pending_ready_weight"), (6, 1.0))

	def test_stock_reserved_to_the_line_from_for_mill_still_counts(self):
		# Reserving For Mill stock to the line (Batch Wise Reservation Tool) is the line's: Reserved.
		row = fb7_rows(self._bulk(sre=[fb7_sre("L1", FOR_MILL, 0.4, pieces=4)]))[0]
		self.assertEqual(pq(row, "reserved_pc", "reserved_weight"), (4, 0.4))
		self.assertEqual(pq(row, "ready_pc", "ready_weight"), (73, 4.935))

	def test_unplanned_row_into_for_mill_is_on_no_line(self):
		bulk = two_line_bulk([unplanned_pwo("P3", "WO-1", 1.105, 1, warehouse=FOR_MILL)])
		rows = by_line(fb7_rows(bulk))
		self.assertEqual(pq(rows["L1"], "ready_pc", "ready_weight"), (3, 3.0))
		self.assertEqual(pq(rows["L2"], "ready_pc", "ready_weight"), (5, 5.0))


class TestUnplannedRowOnItsOwnLine(FrappeTestCase):
	def test_unplanned_row_counts_only_on_the_line_of_its_old_work_order(self):
		bulk = two_line_bulk([unplanned_pwo("P3", "WO-2", 2.0, 2)])
		rows = by_line(fb7_rows(bulk))
		self.assertEqual(pq(rows["L1"], "ready_pc", "ready_weight"), (3, 3.0))
		self.assertEqual(pq(rows["L2"], "ready_pc", "ready_weight"), (7, 7.0))

	def test_unplanned_row_into_rejected_is_rejected_only_on_its_own_line(self):
		# MU-SO26-00695 FG001681: 2 bars (1.89 t) made unplanned into Rejected - MUPL.
		bulk = two_line_bulk([unplanned_pwo("P3", "WO-1", 1.89, 2, warehouse=REJ)], rejected_warehouses=[REJ])
		rows = by_line(fb7_rows(bulk))
		self.assertEqual(pq(rows["L1"], "qc_rejected_pc", "after_clr_rejected"), (2, 1.89))
		self.assertEqual(pq(rows["L2"], "qc_rejected_pc", "after_clr_rejected"), (0, 0))
		self.assertEqual(pq(rows["L2"], "ready_pc", "ready_weight"), (5, 5.0))

	def test_batch_view_puts_the_unplanned_batch_only_under_its_own_line(self):
		bulk = two_line_bulk([unplanned_pwo("P3", "WO-2", 2.0, 2)])
		batches = {}
		for r in fb7_rows(bulk, show_batch_wise=1):
			batches.setdefault(r["sales_order_item"], []).append(r["batch_no"])
		self.assertEqual(batches, {"L1": ["B-SE-P1"], "L2": ["B-SE-P2", "B-SE-P3"]})

	def test_unplanned_row_without_an_old_work_order_keeps_the_old_match(self):
		# Nothing names its line: it still shows on each line of the item, as before.
		row = unplanned_pwo("P3", None, 2.0, 2)
		rows = by_line(fb7_rows(two_line_bulk([row])))
		self.assertEqual(pq(rows["L1"], "ready_pc", "ready_weight"), (5, 5.0))
		self.assertEqual(pq(rows["L2"], "ready_pc", "ready_weight"), (7, 7.0))

	def test_variation_allowed_row_stays_on_its_work_orders_line(self):
		# A row with Variation from its Work Order (not unplanned) keeps its order and Work Order.
		row = fb7_pwo("P3", ready_qty=2.0, ready_pieces=2, work_order="WO-1")
		row.update(variation=1, length_size=11.5)
		rows = by_line(fb7_rows(two_line_bulk([row])))
		self.assertEqual(pq(rows["L1"], "ready_pc", "ready_weight"), (5, 5.0))
		self.assertEqual(pq(rows["L2"], "ready_pc", "ready_weight"), (5, 5.0))


class TestRealData(FrappeTestCase):
	"""The 12 Dec live copy on the local site."""

	def _lines(self, so, **filters):
		return {r["sales_order_item"]: r for r in po_sheet.get_data(frappe._dict(sales_order=[so], type="", **filters))}

	def test_mu_so26_00695(self):
		lines = self._lines("MU-SO26-00695")
		if "2bgq8pbhng" not in lines:
			self.skipTest("MU-SO26-00695 not on this site")
		# FG001624: the unplanned 10.75 m bar went to For Mill (EXTRA): on no line.
		for line, made in (("2bgq8pbhng", (1, 1.105)), ("2bgqbiphk7", (1, 1.105)), ("2bgq3fmnfd", (1, 1.105)),
				("7c5arelehs", (2, 1.26))):
			self.assertEqual(pq(lines[line], "ready_pc", "ready_weight"), made, line)
		# FG001681: the 2 unplanned bars into Rejected belong to line 6 (its Old Work Order MFG-WO-2026-05814).
		self.assertEqual(pq(lines["2bgqagpuc9"], "qc_rejected_pc", "after_clr_rejected"), (2, 1.89))
		for line in ("2bgqs4fa1h", "2bgqj8skos", "foagkehkr5", "eokbd9ivoq", "eoquco755i"):
			self.assertEqual(pq(lines[line], "qc_rejected_pc", "after_clr_rejected"), (0, 0), line)

	def test_mu_so26_00442_line_view_equals_its_batches(self):
		lines = self._lines("MU-SO26-00442", item_code=["FG000407"])
		if not lines:
			self.skipTest("MU-SO26-00442 FG000407 not on this site")
		rows = po_sheet.get_data(frappe._dict(sales_order=["MU-SO26-00442"], item_code=["FG000407"], type="",
			show_batch_wise=1))
		for line, l in lines.items():
			mine = [r for r in rows if r["sales_order_item"] == line]
			self.assertAlmostEqual(sum(flt(r["ready_weight"]) for r in mine), flt(l["ready_weight"]), 3)
			self.assertEqual(sum(flt(r["ready_pc"]) for r in mine), flt(l["ready_pc"]))

	def test_no_line_counts_a_for_mill_finish_row(self):
		# Every unplanned / For Mill row of the site: a line's Ready never holds a row made into For Mill.
		for_mill = set(frappe.get_all("Warehouse", filters={"warehouse_name": "For Mill (EXTRA)"}, pluck="name"))
		row = frappe.db.sql("""select p.old_sales_order so, p.item from `tabPending Work Orders` p
			where p.docstatus = 1 and p.make_it_unplanned = 1 and p.target_warehouse in %s
				and p.old_sales_order is not null and p.ready_pieces > 0
			order by p.modified desc limit 1""", (tuple(for_mill) or ("",),), as_dict=True)
		if not row:
			self.skipTest("no unplanned For Mill rows on this site")
		so, item = row[0].so, row[0].item
		made = frappe.db.sql("""select coalesce(sum(p.ready_pieces), 0) from `tabPending Work Orders` p
			where p.docstatus = 1 and p.item = %s and p.target_warehouse not in %s
				and (p.sales_order = %s or p.old_sales_order = %s)""", (item, tuple(for_mill), so, so))[0][0]
		lines = po_sheet.get_data(frappe._dict(sales_order=[so], item_code=[item], type=""))
		self.assertLessEqual(sum(flt(l["ready_pc"]) for l in lines), flt(made))
