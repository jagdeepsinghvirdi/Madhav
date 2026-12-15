# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Section-weight billing of own production (team feedback 12, MAD-188 / MAD-198).

"in case of section weight billing it will be billed on section weight and in
Last if PCS reduced to Nil then system will automatically create the stock
reconciliation."
"""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.doc_events import leftover_weight as lw
from madhav.doc_events import section_weight_billing as swb
from madhav.doc_events.test_leftover_weight import FG, fetch_dn, removals, whole_batch_line

LW = "madhav.doc_events.leftover_weight"


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


class FakeBundle(frappe._dict):
	def __init__(self, **kw):
		super().__init__(**kw)
		self.flags = frappe._dict()

	def save(self, **kw):
		self.saved = True


def entry(batch, qty, pieces, length=10.0, section_weight=20.0):
	return frappe._dict(batch_no=batch, qty=-qty, pieces=pieces, length=length, section_weight=section_weight)


def row(**kw):
	r = frappe._dict(
		item_code="FG1", warehouse=FG, so_detail="L1", serial_and_batch_bundle="SBB-1",
		custom_deliver_as_qty=0, conversion_factor=1, qty=0,
	)
	r.update(kw)
	return r


DOC = frappe._dict(is_return=0)


class TestBill(FrappeTestCase):
	def bill(self, entries, holds, made=True, claimed=None, r=None, dims=None):
		"""dims: {batch: (length, section_weight)} on the Batch master."""
		bundle = FakeBundle(entries=entries, warehouse=FG, total_qty=0)
		r = r or row()
		dims = dims or {}

		def get_value(doctype, name, fields=None, as_dict=False, **kw):
			length, sw = dims.get(name, (10.0, 20.0))
			return frappe._dict(average_length=length, section_weight=sw)

		with patch.object(swb.frappe, "get_doc", return_value=bundle), \
			patch.object(swb.frappe.db, "get_value", side_effect=get_value), \
			patch(f"{LW}.made_by_finish_work_order", side_effect=lambda i, b: made if isinstance(made, bool) else b in made), \
			patch(f"{LW}.batch_weight", side_effect=lambda i, w, b: holds[b]):
			short = swb.bill_section_weight(DOC, r, already_claimed=claimed)
		return r, bundle, short

	def test_section_weight_qty(self):
		# 10 bars × 10 m × 20 kg/m = 2 t; 3 decimals.
		self.assertEqual(swb.section_weight_qty(10, 10, 20), 2.0)
		self.assertEqual(swb.section_weight_qty(7, 11.25, 13.4), 1.055)
		self.assertIsNone(swb.section_weight_qty(0, 10, 20))
		self.assertIsNone(swb.section_weight_qty(10, 0, 20))

	def test_heavier_batch_bills_section_weight(self):
		r, bundle, short = self.bill([entry("B1", 2.1, 10)], {"B1": 2.1})
		self.assertEqual((r.qty, bundle.entries[0].qty, bundle.total_qty), (2.0, -2.0, -2.0))
		self.assertTrue(bundle.saved)
		self.assertIsNone(short)

	def test_lighter_batch_part_of_its_bars_needs_no_top_up(self):
		# 10 of 20 bars of a 3.8 t batch (section 4.0): 2.0 t, the batch holds it.
		r, bundle, short = self.bill([entry("B1", 1.9, 10)], {"B1": 3.8})
		self.assertEqual(r.qty, 2.0)
		self.assertIsNone(short)

	def test_lighter_batch_last_bars_are_topped_up(self):
		r, bundle, short = self.bill([entry("B1", 1.9, 10)], {"B1": 1.9})
		self.assertEqual(r.qty, 2.0)
		self.assertEqual(short, {"B1": 0.1})
		self.assertEqual(getattr(r, swb.SHORTFALL_ATTR), {"B1": 0.1})

	def test_shortfall_rounds_up_to_the_gram(self):
		# Old dust 1.8996 t: 0.1004 short → 0.101 so the batch never goes below 0.
		r, bundle, short = self.bill([entry("B1", 1.8996, 10)], {"B1": 1.8996})
		self.assertEqual(short, {"B1": 0.101})

	def test_earlier_rows_claims_count(self):
		r, bundle, short = self.bill([entry("B1", 1.9, 10)], {"B1": 3.8}, claimed={("FG1", FG, "B1"): 1.9})
		self.assertEqual(short, {"B1": 0.1})

	def test_batch_not_made_by_a_finish_work_order_is_not_touched(self):
		r, bundle, short = self.bill([entry("B1", 2.1, 10)], {"B1": 2.1}, made=False)
		self.assertEqual((r.qty, bundle.entries[0].qty), (0, -2.1))
		self.assertFalse(bundle.get("saved"))

	def test_mixed_bundle_only_own_production_changes(self):
		r, bundle, short = self.bill(
			[entry("B1", 2.1, 10), entry("B2", 1.234, 6)], {"B1": 2.1, "B2": 1.234}, made={"B1"}
		)
		self.assertEqual([e.qty for e in bundle.entries], [-2.0, -1.234])
		self.assertEqual(r.qty, 3.234)

	def test_batch_master_length_and_section_weight(self):
		# 12 bars × 11.38 m × 13.4 kg/m = 1.830 t.
		r, bundle, short = self.bill([entry("B1", 1.9, 12, 9.88, 13.0)], {"B1": 1.9}, dims={"B1": (11.38, 13.4)})
		self.assertEqual(r.qty, 1.83)

	def test_already_at_section_weight_is_left_alone(self):
		# A batch posted at section weight before team feedback 12.
		r, bundle, short = self.bill([entry("B1", 2.0, 10)], {"B1": 2.0})
		self.assertEqual((r.qty, bundle.get("saved"), short), (0, None, None))

	def test_within_a_gram_is_left_alone(self):
		# Part of an old batch: its share is rounded from the batch's weight.
		r, bundle, short = self.bill([entry("B1", 2.0005, 10)], {"B1": 4.001})
		self.assertEqual((r.qty, bundle.get("saved")), (0, None))
		r, bundle, short = self.bill([entry("B1", 1.999, 10)], {"B1": 3.998})
		self.assertEqual((r.qty, bundle.get("saved")), (0, None))
		r, bundle, short = self.bill([entry("B1", 1.998, 10)], {"B1": 3.996})
		self.assertEqual(r.qty, 2.0)

	def test_rows_that_are_not_billed_at_section_weight(self):
		for kw in ({"custom_deliver_as_qty": 1}, {"so_detail": None}, {"serial_and_batch_bundle": None}):
			r, bundle, short = self.bill([entry("B1", 2.1, 10)], {"B1": 2.1}, r=row(**kw))
			self.assertFalse(bundle.get("saved"), kw)
		with patch.object(swb.frappe, "get_doc") as get_doc:
			self.assertIsNone(swb.bill_section_weight(frappe._dict(is_return=1), row()))
		get_doc.assert_not_called()

	def test_no_top_up_without_a_shortfall(self):
		doc = SimpleNamespace(name="DN-1", items=[row()])
		with patch.object(swb.frappe, "new_doc") as new_doc:
			self.assertIsNone(swb.top_up_section_weight_rows(doc))
		new_doc.assert_not_called()

	def test_invoice_qty_totals_follow_the_billed_qty(self):
		# FWO-9 (browser check): Total Invoice Qty / Total as per Invoice Qty
		# kept the reserved weight set in validate.
		r, bundle, short = self.bill([entry("B1", 2.1, 10)], {"B1": 2.1})
		doc = SimpleNamespace(name="DN-1", items=[r])
		with patch("madhav.doc_events.delivery_note.set_invoice_qty_totals") as totals:
			swb.top_up_section_weight_rows(doc)
		totals.assert_called_once_with(doc)

	def test_totals_untouched_when_nothing_was_rebilled(self):
		doc = SimpleNamespace(name="DN-1", items=[row()])
		with patch("madhav.doc_events.delivery_note.set_invoice_qty_totals") as totals:
			swb.top_up_section_weight_rows(doc)
		totals.assert_not_called()


class TestLeftoverLimit(FrappeTestCase):
	"""The 3 % limit goes only for own production on a section-weight row."""

	def judge(self, deliver_as_qty, production, weight=0.15, came_in=3.0):
		key = ("FG1", FG, "B-1")

		def on_note(doc, section_weight_rows_only=False):
			return [] if (section_weight_rows_only and deliver_as_qty) else [key]

		with patch(f"{LW}.batches_on_note", side_effect=on_note), \
			patch(f"{LW}.made_by_finish_work_order", return_value=production), \
			patch(f"{LW}.limit_percent", return_value=3.0), \
			patch(f"{LW}.bar_balance", return_value=0.0), \
			patch(f"{LW}.batch_weight", return_value=weight), \
			patch(f"{LW}.weight_in", return_value=came_in), \
			patch(f"{LW}.reserved_on_batch", return_value=0.0), \
			patch(f"{LW}.moved_after", return_value=False), \
			patch.object(lw.frappe, "get_cached_value", return_value=1):
			removable, held = lw.leftover_batches(frappe._dict(name="DN-1", is_return=0))
		return [r.batch_no for r in removable], [(r.batch_no, r.reason) for r in held]

	def test_own_production_on_a_section_weight_row_no_limit(self):
		self.assertEqual(self.judge(deliver_as_qty=0, production=True), (["B-1"], []))

	def test_own_production_on_a_deliver_as_qty_row_keeps_the_limit(self):
		self.assertEqual(self.judge(deliver_as_qty=1, production=True), ([], [("B-1", lw.ABOVE_LIMIT)]))

	def test_other_batches_keep_the_limit(self):
		self.assertEqual(self.judge(deliver_as_qty=0, production=False), ([], [("B-1", lw.ABOVE_LIMIT)]))

	def test_within_the_limit_always_removed(self):
		self.assertEqual(self.judge(deliver_as_qty=1, production=False, weight=0.03), (["B-1"], []))

	def test_section_weight_rows_only(self):
		doc = SimpleNamespace(items=[
			frappe._dict(item_code="FG1", warehouse=FG, batch_no="B1", custom_deliver_as_qty=1),
			frappe._dict(item_code="FG1", warehouse=FG, batch_no="B2", custom_deliver_as_qty=0),
		])
		self.assertEqual(lw.batches_on_note(doc), [("FG1", FG, "B1"), ("FG1", FG, "B2")])
		self.assertEqual(lw.batches_on_note(doc, section_weight_rows_only=True), [("FG1", FG, "B2")])


# ── Real data ───────────────────────────────────────────────────────────────


def section_weight_of(c):
	b = frappe.db.get_value("Batch", c.batch_no, ["average_length", "section_weight"], as_dict=True)
	return swb.section_weight_qty(c.pieces, b.average_length, b.section_weight)


def own_batch_off_section_weight(test, factor):
	"""A whole Finish Work Order batch reserved to a section-weight line, its
	master section weight moved so the stock is ``factor`` x what it bills
	(an actual-weight batch: 1.05 heavier, 0.96 lighter). Rolled back."""
	c = whole_batch_line(test, production=True)
	sw = flt(frappe.db.get_value("Batch", c.batch_no, "section_weight"))
	frappe.db.set_value("Batch", c.batch_no, "section_weight", flt(sw / factor, 6), update_modified=False)
	return c, section_weight_of(c)


class TestOnRealData(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def assert_invoice_totals_billed(self, d):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		billed = sum(flt(i.qty) for i in d.items)
		self.assertAlmostEqual(flt(d.total_invoice_qty), billed, places=3, msg="old code: reserved weight")
		self.assertAlmostEqual(flt(d.total_as_per_invoice_qty),
			sum(flt(i.qty) * flt(i.base_rate) for i in d.items), places=1)
		self.assertAlmostEqual(flt(d.total_qty), billed, places=3)
		si = make_sales_invoice(d.name)
		self.assertAlmostEqual(sum(flt(i.qty) for i in si.items), billed, places=3)

	def note(self, c, qty_share=None):
		d = fetch_dn(c.so, c.line)
		d.insert()
		if qty_share:
			d.items[0].qty = flt(flt(c.qty) * qty_share, 3)
			d.save()
		return d

	def test_old_own_batch_at_section_weight_bills_what_it_holds(self):
		# Posted at section weight before team feedback 12: a typed Qty does not
		# change the bill; the batch clears with no top-up and no leftover.
		c = whole_batch_line(self, production=True)
		d = self.note(c, 0.95)
		d.submit()
		d.reload()
		self.assertAlmostEqual(flt(d.items[0].qty), section_weight_of(c), places=3)
		self.assertAlmostEqual(flt(d.items[0].qty), flt(c.qty), delta=0.0015)
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), 0, places=6)

	def test_other_batches_keep_the_typed_qty(self):
		c = whole_batch_line(self, production=True)
		d = self.note(c, 0.99)
		with patch(f"{LW}.made_by_finish_work_order", return_value=False):
			d.submit()
		d.reload()
		self.assertAlmostEqual(flt(d.items[0].qty), flt(flt(c.qty) * 0.99, 3), places=3)

	def test_heavier_own_batch_bills_section_weight_and_leftover_goes(self):
		c, target = own_batch_off_section_weight(self, 1.05)
		d = self.note(c)
		d.submit()
		d.reload()
		self.assertAlmostEqual(flt(d.items[0].qty), target, places=3)
		self.assert_invoice_totals_billed(d)
		self.assertEqual(len(removals(d.name)), 1, "above 3 %: old code left it pending")
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), 0, places=6)
		self.assertEqual(cint(d.items[0].pieces), cint(c.pieces))
		d.cancel()
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), flt(c.qty), places=3)

	def test_lighter_own_batch_is_topped_up_and_cancel_undoes_it(self):
		from frappe.utils import add_to_date, get_datetime, now_datetime

		c, target = own_batch_off_section_weight(self, 0.96)
		d = self.note(c)
		# Saved a minute before Submit: Submit sets the note's time afresh.
		frappe.db.set_value("Delivery Note", d.name, "posting_time",
			add_to_date(now_datetime(), minutes=-1).strftime("%H:%M:%S"), update_modified=False)
		d.reload()
		d.submit()
		d.reload()
		top = list({p for p in frappe.get_all("Stock Reconciliation Item",
			{"delivery_note_ref": d.name, "docstatus": 1}, pluck="parent")})
		self.assertAlmostEqual(flt(d.items[0].qty), target, places=3)
		self.assertEqual(len(top), 1)
		self.assert_invoice_totals_billed(d)
		sr = frappe.db.get_value("Stock Reconciliation", top[0], ["posting_date", "posting_time"], as_dict=True)
		gap = (get_datetime(f"{d.posting_date} {d.posting_time}") - get_datetime(f"{sr.posting_date} {sr.posting_time}")).total_seconds()
		self.assertTrue(9 <= gap <= 11.5, f"top-up {gap} s before the note (old code: from the saved draft's time)")
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), 0, places=6)
		d.cancel()
		self.assertEqual(frappe.db.get_value("Stock Reconciliation", top[0], "docstatus"), 2)
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), flt(c.qty), places=3)
		reserved = frappe.db.sql(
			"""select sum(sbe.qty - sbe.delivered_qty) from `tabStock Reservation Entry` sre
			join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
			where sre.docstatus = 1 and sbe.batch_no = %s and sre.voucher_detail_no = %s""",
			(c.batch_no, c.line),
		)[0][0]
		self.assertAlmostEqual(flt(reserved), flt(c.qty), places=3)
