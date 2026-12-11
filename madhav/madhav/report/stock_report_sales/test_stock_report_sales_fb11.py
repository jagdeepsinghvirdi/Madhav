# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 11, 1.6 (8 Dec 2026, tracker MAD-184): for MU-SO26-00011 the
Stock Report-Sales showed 99 pcs while the PO Sheet and batch MUBT-12665 show
100. The report took the reservation's own count (worked out from weight when
Finish Work Order PEN-WO-00291 reserved it: 99) instead of the batch's bars."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint

from madhav.madhav.report.stock_report_sales import stock_report_sales as srs

FG = "Finished Goods - MUPL"


def res(line, left, pcs, so="SO-1"):
	return frappe._dict(sales_order=so, so_detail=line, warehouse=FG, batch_no="B1", left_qty=left, left_pieces=pcs)


class TestBatchBarsInReservedRows(FrappeTestCase):
	def test_reservation_of_the_whole_batch_shows_its_bars(self):
		slices, free = srs.split_batch(14.65, 100, [res("L1", 14.65, 99)])
		self.assertEqual([(s[1], s[2]) for s in slices], [(14.65, 100)])
		self.assertEqual(free, (0, 0))

	def test_reservation_counting_one_bar_too_many(self):
		slices, free = srs.split_batch(1.66, 17, [res("L1", 1.66, 18)])
		self.assertEqual([s[2] for s in slices], [17])

	def test_part_reserved_keeps_the_reservation_count(self):
		slices, free = srs.split_batch(10.0, 40, [res("L1", 4.0, 16)])
		self.assertEqual([(s[1], s[2]) for s in slices], [(4.0, 16)])
		self.assertEqual(free, (6.0, 24))

	def test_two_reservations_the_last_takes_the_rest(self):
		slices, free = srs.split_batch(10.0, 40, [res("L1", 4.0, 15), res("L2", 6.0, 24)])
		self.assertEqual([s[2] for s in slices], [15, 25])
		self.assertEqual(sum(s[2] for s in slices), 40)
		self.assertEqual(free, (0, 0))


class TestTeamOrderOnLocalData(FrappeTestCase):
	def test_mu_so26_00011_matches_the_batch(self):
		batch = "MUBT-12665"
		if not frappe.db.exists("Batch", batch) or not frappe.db.exists("Sales Order", "MU-SO26-00011"):
			self.skipTest("MUBT-12665 / MU-SO26-00011 not on this site")
		rows = [r for r in srs.get_data(frappe._dict(sales_order="MU-SO26-00011", show_batch_no=1)) if r.batch_no == batch]
		if not rows:
			self.skipTest("MUBT-12665 is not in stock for MU-SO26-00011 here")
		self.assertEqual(sum(cint(r.pcs) for r in rows), cint(frappe.db.get_value("Batch", batch, "pieces")))
