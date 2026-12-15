# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 11, 2.2 (8 Dec 2026): a Delivery Note of 316 pcs from two
batches (FG002776, MUBT-14991 12.438 t and MUBT-16390 27.247 t, Deliver as Qty)
left MUBT-14991 at -1 piece.

On Submit, a billed weight (Invoice Qty) that differs from Qty shared the row's
316 pieces out again by weight: 316 x 12.438 / 39.685 = 99.04, so 99 of the
98 bars of MUBT-14991. Now each batch keeps its own bars, and a share that is
worked out again never goes above a batch's bars.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.doc_events import delivery_note as dn_events

ITEM = "FG002776"
WAREHOUSE = "Finished Goods RD - MUPL"
OLD, NEW = "MUBT-14991", "MUBT-16390"
TEAM_SO, TEAM_LINE = "MU-SO26-00550", "aohjkovdgf"


class FakeBundle:
	"""Enough of a draft Serial and Batch Bundle for update_bundle_to_invoice_qty."""

	def __init__(self, entries):
		self.name = "SABB-TEST"
		self.entries = [frappe._dict(e) for e in entries]
		self.flags = frappe._dict()
		self.total_qty = -sum(abs(flt(e["qty"])) for e in entries)
		self.saved = False

	def reload(self):
		return self

	def save(self, **kwargs):
		self.saved = True


def team_bundle(old_pieces=98, new_pieces=218):
	return FakeBundle([
		{"batch_no": OLD, "qty": -12.438, "pieces": old_pieces, "length": 5.62, "section_weight": 22.5,
			"warehouse": WAREHOUSE},
		{"batch_no": NEW, "qty": -27.247, "pieces": new_pieces, "length": 5.62, "section_weight": 22.26,
			"warehouse": WAREHOUSE},
	])


def team_row(pieces=316):
	return frappe._dict(
		item_code=ITEM, warehouse=WAREHOUSE, serial_and_batch_bundle="SABB-TEST", pieces=pieces,
		so_detail=None, qty=39.685, invoice_qty=39.68, custom_deliver_as_qty=1, conversion_factor=1,
	)


def bars_left(batch_no):
	return {OLD: 98, NEW: 249}[batch_no]


def run_update(row, bundle, invoice_qty):
	real_get_doc = frappe.get_doc

	def get_doc(*args, **kwargs):
		if args and args[0] == "Serial and Batch Bundle":
			return bundle
		return real_get_doc(*args, **kwargs)

	with patch.object(frappe, "get_doc", side_effect=get_doc), patch.object(
		dn_events, "_batch_available_pieces_for_row", side_effect=lambda r, b=None: bars_left(b)
	), patch.object(dn_events, "sync_dn_item_length_from_entries"), patch.object(
		dn_events, "get_batch_qty_from_sle", side_effect=lambda i, w, b: {OLD: 12.438, NEW: 31.15}[b]
	), patch.object(dn_events, "_has_live_batch_ledger", return_value=True):
		dn_events.update_bundle_to_invoice_qty(row, invoice_qty, row.qty, 1)
	return {e.batch_no: cint(e.pieces) for e in bundle.entries}


class TestBilledWeightKeepsBars(FrappeTestCase):
	def test_team_note_keeps_each_batch_count(self):
		bundle = team_bundle()
		pieces = run_update(team_row(), bundle, 39.68)
		self.assertEqual(pieces, {OLD: 98, NEW: 218})
		self.assertTrue(bundle.saved)

	def test_billed_weight_above_qty_keeps_each_batch_count(self):
		pieces = run_update(team_row(), team_bundle(), 39.70)
		self.assertEqual(pieces, {OLD: 98, NEW: 218})

	def test_bars_without_a_count_never_go_above_the_batch(self):
		# A bundle with no bar counts: shared by weight (99 / 217), then the
		# extra bar of the old batch moves to the newer one.
		row = team_row()
		pieces = run_update(row, team_bundle(0, 0), 39.68)
		self.assertEqual(pieces, {OLD: 98, NEW: 218})
		self.assertEqual(row.pieces, 316)

	def test_typed_lower_count_stays_within_each_batch(self):
		# The row says 300 while the bundle has 316: shared out again, each
		# batch within its bars, total 300.
		row = team_row(pieces=300)
		pieces = run_update(row, team_bundle(), 39.68)
		self.assertEqual(sum(pieces.values()), 300)
		self.assertLessEqual(pieces[OLD], 98)
		self.assertLessEqual(pieces[NEW], 249)


class TestFitPiecesToBatchStock(FrappeTestCase):
	def test_spills_to_the_next_batch_with_bars(self):
		entries = team_bundle().entries
		with patch.object(dn_events, "_batch_available_pieces_for_row", side_effect=lambda r, b=None: bars_left(b)):
			self.assertEqual(dn_events._fit_pieces_to_batch_stock(team_row(), entries, [99, 217], [1, 1]), [98, 218])

	def test_no_room_anywhere_keeps_the_total_for_the_piece_check(self):
		entries = team_bundle().entries
		with patch.object(dn_events, "_batch_available_pieces_for_row", return_value=100):
			self.assertEqual(dn_events._fit_pieces_to_batch_stock(team_row(), entries, [150, 150], [1, 1]), [100, 200])


class TestTeamNoteOnLocalData(FrappeTestCase):
	"""The team's note on the local copy: MUBT-14991 (98 bars) and MUBT-16390,
	both reserved for MU-SO26-00550. Submitted and rolled back."""

	def setUp(self):
		frappe.conf.developer_mode = 1
		frappe.local.doc_events_hooks = None
		ok = frappe.db.get_value("Batch", OLD, "pieces") == 98 and frappe.db.exists(
			"Stock Reservation Entry", {"voucher_detail_no": TEAM_LINE, "docstatus": 1}
		)
		if not ok:
			self.skipTest("MUBT-14991 / MU-SO26-00550 are not as on the 4 Dec copy")

	def tearDown(self):
		frappe.db.rollback()

	def test_no_batch_below_zero_and_the_total_stays(self):
		dn = dn_events.make_delivery_note_custom(
			TEAM_SO, kwargs={"for_reserved_stock": 1, "selected_sre": [TEAM_LINE]}
		)
		dn.items = [r for r in dn.items if r.so_detail == TEAM_LINE]
		for r in dn.items:
			r.invoice_qty = r.qty
		dn.insert()
		row = dn.items[0]
		# The team's bundle: every bar of MUBT-14991 and 218 of MUBT-16390.
		for e in frappe.get_all("Serial and Batch Entry", {"parent": row.serial_and_batch_bundle}, ["name", "batch_no"]):
			qty, pcs = (-12.438, 98) if e.batch_no == OLD else (-27.247, 218)
			frappe.db.set_value("Serial and Batch Entry", e.name, {"qty": qty, "pieces": pcs})
		frappe.db.set_value("Serial and Batch Bundle", row.serial_and_batch_bundle, "total_qty", -39.685)
		frappe.db.set_value("Delivery Note Item", row.name, {
			"qty": 39.685, "stock_qty": 39.685, "pieces": 316, "invoice_qty": 39.68, "custom_deliver_as_qty": 1})
		dn.reload()
		dn.save()
		dn.submit()

		self.assertEqual(cint(frappe.db.get_value("Batch", OLD, "pieces")), 0)
		self.assertEqual(cint(frappe.db.get_value("Batch", NEW, "pieces")), 31)
		dn.reload()
		self.assertEqual(cint(dn.items[0].pieces), 316)
		taken = {
			p.batch_no: -cint(p.actual_qty)
			for p in frappe.get_all("Piece Stock Ledger Entry", {"voucher_no": dn.name, "is_cancelled": 0},
				["batch_no", "actual_qty"])
		}
		self.assertEqual(taken, {OLD: 98, NEW: 218})
