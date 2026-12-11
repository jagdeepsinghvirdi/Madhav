# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 12 (10 Dec 2026), two Delivery Note points.

MAD-206 / PDF 1: DCA/26-27/1719 (MU-SO26-00437, FG003791), Qty 10.320 and
Invoice Qty 10.315 over MUBT-13512 (0.595 t, 6 bars) and MUBT-13573 (9.725 t,
96 bars). Submit refused: "MUBT-13573 has negative batch quantity -0.000288".
The billed weight was shared by ratio, so MUBT-13573 got 9.720288 t; its last
bars left 0.004712 t, and the leftover removal (a Stock Reconciliation that
ERPNext works out at 3 decimals) took 0.005 t. Each share is now kept at 3
decimals (0.595 and 9.720), and a leftover that would round up is not removed.

MAD-105 / PDF 6: a 12.885 m reservation showed 12.880 on the draft note. The
row took the centimetre key used to group batches by length.

Real-data tests use the team's own batches on the local copy and roll back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.doc_events import delivery_note as dn_events
from madhav.doc_events import leftover_weight as lw
from madhav.madhav.utils.reserved_length_groups import group_pool_by_length

ITEM = "FG003791"
WAREHOUSE = "Finished Goods RD - MUPL"
SMALL, BIG = "MUBT-13512", "MUBT-13573"
TEAM_SO, TEAM_LINE = "MU-SO26-00437", "cchbg9rpco"
LW = "madhav.doc_events.leftover_weight"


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


def team_bundle():
	return FakeBundle([
		{"batch_no": SMALL, "qty": -0.595, "pieces": 6, "length": 5.9, "section_weight": 16.8,
			"warehouse": WAREHOUSE},
		{"batch_no": BIG, "qty": -9.725, "pieces": 96, "length": 5.9, "section_weight": 16.8,
			"warehouse": WAREHOUSE},
	])


def team_row():
	return frappe._dict(
		item_code=ITEM, warehouse=WAREHOUSE, serial_and_batch_bundle="SABB-TEST", pieces=102,
		so_detail=None, qty=10.32, invoice_qty=10.315, custom_deliver_as_qty=1, conversion_factor=1,
	)


def run_update(row, bundle, invoice_qty, live=None):
	live = live or {SMALL: 0.595, BIG: 9.725}
	real_get_doc = frappe.get_doc

	def get_doc(*args, **kwargs):
		if args and args[0] == "Serial and Batch Bundle":
			return bundle
		return real_get_doc(*args, **kwargs)

	with patch.object(frappe, "get_doc", side_effect=get_doc), patch.object(
		dn_events, "_batch_available_pieces_for_row", side_effect=lambda r, b=None: {SMALL: 6, BIG: 96}[b]
	), patch.object(dn_events, "sync_dn_item_length_from_entries"), patch.object(
		dn_events, "get_batch_qty_from_sle", side_effect=lambda i, w, b: live[b]
	), patch.object(dn_events, "_has_live_batch_ledger", return_value=True):
		allocated = dn_events.update_bundle_to_invoice_qty(row, invoice_qty, row.qty, 1)
	return allocated, {e.batch_no: (-e.qty, cint(e.pieces)) for e in bundle.entries}


def three_decimals(value):
	return abs(value * 1000 - round(value * 1000)) < 1e-6


# ── MAD-206: the billed weight, without the database ───────────────────────


class TestBilledWeightAtStockPrecision(FrappeTestCase):
	def test_team_note_gives_each_batch_a_three_decimal_share(self):
		bundle = team_bundle()
		allocated, entries = run_update(team_row(), bundle, 10.315)
		self.assertEqual(entries, {SMALL: (0.595, 6), BIG: (9.72, 96)})
		self.assertAlmostEqual(allocated, 10.315, places=9)
		self.assertAlmostEqual(-bundle.total_qty, 10.315, places=9)

	def test_billed_weight_above_qty_stays_within_each_batch(self):
		# 10.33 billed, but the batches hold only 0.5953 and 9.7301 (dust off
		# the 3-decimal grid): no share above what its batch holds.
		live = {SMALL: 0.5953, BIG: 9.7301}
		_, entries = run_update(team_row(), team_bundle(), 10.33, live=live)
		for batch_no, (qty, _) in entries.items():
			self.assertTrue(three_decimals(qty), (batch_no, qty))
			self.assertLessEqual(qty, live[batch_no] + 1e-9)

	def test_three_batches_still_add_up_to_the_billed_weight(self):
		shares = dn_events._round_allocation_to_stock_precision(
			[1.0003334, 1.0003333, 1.0003333], [2, 2, 2]
		)
		self.assertTrue(all(three_decimals(s) for s in shares))
		self.assertAlmostEqual(sum(shares), 3.001, places=9)

	def test_no_share_goes_above_its_cap_or_below_zero(self):
		shares = dn_events._round_allocation_to_stock_precision([0.0047, 0.0003], [0.004712, 0.0003])
		self.assertEqual(shares, [0.004, 0.0])


class TestLeftoverOffTheGrid(FrappeTestCase):
	def judge(self, weight, came_in=9.725):
		doc = frappe._dict(name="DN-1", is_return=0)
		with patch(f"{LW}.batches_on_note", return_value=[(ITEM, WAREHOUSE, BIG)]), \
			patch(f"{LW}.limit_percent", return_value=3.0), \
			patch(f"{LW}.bar_balance", return_value=0.0), \
			patch(f"{LW}.batch_weight", return_value=weight), \
			patch(f"{LW}.weight_in", return_value=came_in), \
			patch(f"{LW}.reserved_on_batch", return_value=0.0), \
			patch(f"{LW}.moved_after", return_value=False), \
			patch.object(lw.frappe, "get_cached_value", return_value=1):
			removable, held = lw.leftover_batches(doc)
		return [r.batch_no for r in removable], [r.reason for r in held]

	def test_weight_that_would_round_up_is_not_removed(self):
		# 0.004712 t would be reconciled as 0.005 t: the batch would go below 0.
		self.assertEqual(self.judge(0.004712), ([], [lw.OFF_GRID]))

	def test_weight_on_the_grid_is_removed(self):
		self.assertEqual(self.judge(0.005), ([BIG], []))

	def test_weight_that_rounds_down_is_removed(self):
		self.assertEqual(self.judge(0.042104, came_in=3.0), ([BIG], []))


# ── MAD-105: the length on a draft note, without the database ──────────────


def pool_entry(batch, length, pieces, qty, date="2026-12-09"):
	return {
		"sre": "SRE-1", "batch_no": batch, "warehouse": WAREHOUSE, "qty": qty, "pieces": pieces,
		"length": length, "section_weight": 34.2, "assorted_length": None,
		"batch_date": date, "creation": date + " 10:00:00",
	}


class TestGroupShowsTheBatchLength(FrappeTestCase):
	def test_team_length_keeps_its_third_decimal(self):
		groups = group_pool_by_length([pool_entry("MUBT-14653", 12.885, 13, 5.53)])
		self.assertEqual(groups[0]["length"], 12.885)

	def test_batches_differing_in_the_third_decimal_show_the_weighted_length(self):
		groups = group_pool_by_length([
			pool_entry("B-1", 12.885, 10, 3.0),
			pool_entry("B-2", 12.881, 10, 1.0, date="2026-12-10"),
		])
		self.assertEqual(len(groups), 1)
		self.assertEqual(groups[0]["length"], 12.884)

	def test_whole_lengths_stay_as_they_are(self):
		groups = group_pool_by_length([pool_entry("B-1", 6.5, 10, 1.0), pool_entry("B-2", 6.5, 4, 0.4)])
		self.assertEqual(groups[0]["length"], 6.5)


class TestDraftRowLength(FrappeTestCase):
	def test_draft_row_takes_the_group_length(self):
		row = frappe._dict(length_size=0, average_length=0, length_sizeso=0, pieces=0, lengthpieces_so=0,
			section_weight=0)
		so_item = frappe._dict(length_size=12.885, item_code="FG002295", section_weight=34.2)
		group = group_pool_by_length([pool_entry("MUBT-14653", 12.885, 13, 5.53)])[0]
		with patch.object(dn_events, "batch_section_weight", return_value=34.2):
			dn_events._stamp_length_group_on_dn_item(row, so_item, group, 5.53, 13)
		self.assertEqual(row.length_size, 12.885)


# ── Real data on the local copy ────────────────────────────────────────────


def _team_note(invoice_qty):
	dn = dn_events.make_delivery_note_custom(
		TEAM_SO, kwargs={"for_reserved_stock": 1, "selected_sre": [TEAM_LINE]}
	)
	dn.items = [r for r in dn.items if r.so_detail == TEAM_LINE]
	for r in dn.items:
		r.custom_deliver_as_qty = 1
		r.invoice_qty = invoice_qty
	dn.insert()
	return dn


BIG_SRE = "MAT-SRE-2026-03097"


def put_back_the_12_dec_cleanup():
	"""Reserve MUBT-13573 whole on the team's line again, as on 9 Dec.

	The go-live cleanup on live (12 Dec 2026, Reservation Release Log
	RRL-2026-00109, reason Cleanup) released 0.320 t / 3 bars of it, so the
	order now makes a 10.000 t note, not the team's 10.320. The batch itself
	is unchanged (9.725 t, 96 bars). The test rolls this back."""
	entry = frappe.db.get_value(
		"Serial and Batch Entry", {"parent": BIG_SRE, "batch_no": BIG}, ["name", "qty", "pieces"], as_dict=True
	)
	if not entry:
		return False
	if (flt(entry.qty, 3), cint(entry.pieces)) == (9.405, 93):
		frappe.db.set_value("Serial and Batch Entry", entry.name, {"qty": 9.725, "pieces": 96}, update_modified=False)
		frappe.db.set_value("Stock Reservation Entry", BIG_SRE, "reserved_qty", 9.725, update_modified=False)
		dn_events._refresh_sre_totals(BIG_SRE)
	return flt(frappe.db.get_value("Stock Reservation Entry", BIG_SRE, "reserved_qty"), 3) == 9.725


class TestTeamNoteOnLocalData(FrappeTestCase):
	"""DCA/26-27/1719's shape on the team's own batches (still on the local copy)."""

	def setUp(self):
		frappe.conf.developer_mode = 1
		frappe.local.doc_events_hooks = None
		frappe.set_user("Administrator")
		ok = (
			flt(dn_events.get_batch_qty_from_sle(ITEM, WAREHOUSE, SMALL), 3) == 0.595
			and flt(dn_events.get_batch_qty_from_sle(ITEM, WAREHOUSE, BIG), 3) == 9.725
			and lw.bar_balance(ITEM, WAREHOUSE, BIG) == 96
		)
		if not ok:
			self.skipTest("MUBT-13512 / MUBT-13573 are not as on the 9 Dec copy")
		if not put_back_the_12_dec_cleanup():
			frappe.db.rollback()
			self.skipTest(f"{BIG_SRE} no longer reserves MUBT-13573 for the team's line")

	def tearDown(self):
		frappe.db.rollback()

	def weights(self):
		return {b: dn_events.get_batch_qty_from_sle(ITEM, WAREHOUSE, b) for b in (SMALL, BIG)}

	def bars(self):
		return {b: lw.bar_balance(ITEM, WAREHOUSE, b) for b in (SMALL, BIG)}

	def test_qty_10_320_and_invoice_10_315_submits_with_no_negative_batch(self):
		dn = _team_note(10.315)
		self.assertAlmostEqual(flt(dn.items[0].qty), 10.32, places=6)
		dn.submit()
		dn.reload()
		row = dn.items[0]
		self.assertAlmostEqual(flt(row.qty), 10.315, places=9)
		self.assertEqual(cint(row.pieces), 102)
		entries = {
			e.batch_no: (-flt(e.qty), cint(e.pieces))
			for e in frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle).entries
		}
		self.assertEqual(entries, {SMALL: (0.595, 6), BIG: (9.72, 96)})
		for batch_no, weight in self.weights().items():
			self.assertAlmostEqual(weight, 0, places=9, msg=batch_no)
		self.assertEqual(self.bars(), {SMALL: 0, BIG: 0})
		removals = frappe.get_all("Stock Reconciliation", {lw.NOTE_FIELD: dn.name, "docstatus": 1}, pluck="name")
		self.assertEqual(len(removals), 1)

	def test_cancel_puts_both_batches_back(self):
		dn = _team_note(10.315)
		dn.submit()
		dn.reload()
		dn.cancel()
		weights = self.weights()
		self.assertAlmostEqual(weights[SMALL], 0.595, places=9)
		self.assertAlmostEqual(weights[BIG], 9.725, places=9)
		self.assertEqual(self.bars(), {SMALL: 6, BIG: 96})
		self.assertFalse(frappe.get_all("Stock Reconciliation", {lw.NOTE_FIELD: dn.name, "docstatus": 1}))

	def test_invoice_equal_to_qty_still_submits(self):
		dn = _team_note(10.32)
		dn.submit()
		for batch_no, weight in self.weights().items():
			self.assertAlmostEqual(weight, 0, places=9, msg=batch_no)

	def test_invoice_above_qty_tops_up_and_submits(self):
		# 10.330 billed from 10.320 of stock: the 0.010 shortfall is topped up
		# by the note's reconciliation, and no batch ends below 0.
		dn = _team_note(10.33)
		dn.submit()
		for batch_no, weight in self.weights().items():
			self.assertGreaterEqual(weight, -1e-9, batch_no)
			self.assertTrue(three_decimals(weight), (batch_no, weight))


def three_decimal_reservation():
	"""(order, line, batch, length) of an open order line reserved on one batch
	whose length has a third decimal. The team's case first: MU-SO26-00594,
	MUBT-16405 at 6.877 m (closed by the team on 9 Dec 2026, 16:09)."""
	rows = frappe.db.sql(
		"""select sre.voucher_no so, sre.voucher_detail_no line, min(sbe.batch_no) batch,
			min(b.average_length) length
		from `tabStock Reservation Entry` sre
		join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
		join tabBatch b on b.name = sbe.batch_no
		join `tabSales Order` so on so.name = sre.voucher_no
		where sre.docstatus = 1 and sre.status not in ('Delivered', 'Cancelled')
			and sre.voucher_type = 'Sales Order' and so.status in ('To Deliver and Bill', 'To Deliver')
			and sbe.qty > sbe.delivered_qty
		group by sre.voucher_no, sre.voucher_detail_no
		having count(*) = 1 and mod(round(min(b.average_length) * 1000), 10) != 0
		order by (sre.voucher_detail_no = '5nk8vjhgmb') desc, max(sre.creation) desc limit 1""",
		as_dict=True,
	)
	return rows[0] if rows else None


class TestDraftLengthOnLocalData(FrappeTestCase):
	"""A reservation at a three-decimal length (the team's MUBT-16405 at 6.877 m
	on MU-SO26-00594; their 12.885 m order of 10 Dec is not on the local copy)."""

	def setUp(self):
		frappe.conf.developer_mode = 1
		frappe.local.doc_events_hooks = None
		frappe.set_user("Administrator")
		case = three_decimal_reservation()
		if not case:
			self.skipTest("no open reservation on a batch with a three-decimal length")
		self.SO, self.LINE, self.BATCH, self.LENGTH = case.so, case.line, case.batch, flt(case.length, 3)

	def tearDown(self):
		frappe.db.rollback()

	def test_draft_shows_and_saves_the_three_decimal_length(self):
		dn = dn_events.make_delivery_note_custom(
			self.SO, kwargs={"for_reserved_stock": 1, "selected_sre": [self.LINE]}
		)
		dn.items = [r for r in dn.items if r.so_detail == self.LINE]
		self.assertEqual(flt(dn.items[0].length_size), self.LENGTH)
		for r in dn.items:
			r.invoice_qty = r.qty
		dn.insert()
		self.assertEqual(flt(frappe.db.get_value("Delivery Note Item", dn.items[0].name, "length_size")), self.LENGTH)
		dn.reload()
		dn.save()
		self.assertEqual(flt(frappe.db.get_value("Delivery Note Item", dn.items[0].name, "length_size")), self.LENGTH)
		dn.submit()
		self.assertEqual(flt(frappe.db.get_value("Delivery Note Item", dn.items[0].name, "length_size")), self.LENGTH)
