"""Automatic removal of leftover weight and the Reservation Release Log
(team answer 4.8, sheet 7 Q8; built 5 Dec 2026).

A note that takes the last bars of a batch removes the weight left on it when
that is at most 3 % of the weight that came in, by a Stock Reconciliation 10 s
after the note (Stock Adjustment). Cancelling the note cancels it. Each
reservation release is logged; a cancel marks the log rows Restored.

Real-data tests run on the production copy and roll back.
"""

from datetime import datetime, timedelta
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.doc_events import delivery_note as dn
from madhav.doc_events import leftover_weight as lw
from madhav.madhav.utils import reservation_release_log as rrl

MOD = "madhav.doc_events.leftover_weight"
FG = "Finished Goods RD - MUPL"


# ── Rules, without the database ─────────────────────────────────────────────


class TestRules(FrappeTestCase):
	def judge(self, bars=0.0, weight=0.03, came_in=3.0, reserved=0.0, moved=False, pieces_item=1, limit=3.0,
			production=False):
		doc = frappe._dict(name="DN-1", is_return=0)
		# A section-weight row (the 3 % limit goes for own production there).
		with patch(f"{MOD}.batches_on_note", return_value=[("FG1", FG, "B-1")]), \
			patch(f"{MOD}.made_by_finish_work_order", return_value=production), \
			patch(f"{MOD}.limit_percent", return_value=limit), \
			patch(f"{MOD}.bar_balance", return_value=bars), \
			patch(f"{MOD}.batch_weight", return_value=weight), \
			patch(f"{MOD}.weight_in", return_value=came_in), \
			patch(f"{MOD}.reserved_on_batch", return_value=reserved), \
			patch(f"{MOD}.moved_after", return_value=moved), \
			patch.object(lw.frappe, "get_cached_value", return_value=pieces_item):
			removable, held = lw.leftover_batches(doc)
		return [r.batch_no for r in removable], [(r.batch_no, r.reason) for r in held]

	def test_one_percent_left_is_removed(self):
		self.assertEqual(self.judge(weight=0.03, came_in=3.0), (["B-1"], []))

	def test_exactly_the_limit_is_removed(self):
		self.assertEqual(self.judge(weight=0.09, came_in=3.0), (["B-1"], []))

	def test_five_percent_left_stays_pending(self):
		self.assertEqual(self.judge(weight=0.15, came_in=3.0), ([], [("B-1", lw.ABOVE_LIMIT)]))

	def test_own_production_has_no_limit(self):
		# Team feedback 12 (MAD-188 / MAD-198): a batch a Finish Work Order made
		# holds the actual weight; whatever is left when its bars are gone is
		# taken out ("if PCS reduced to Nil then system will automatically
		# create the stock reconciliation").
		self.assertEqual(self.judge(weight=0.15, came_in=3.0, production=True), (["B-1"], []))
		self.assertEqual(self.judge(weight=0.9, came_in=3.0, production=True), (["B-1"], []))

	def test_own_production_still_kept_when_reserved_or_moved_later(self):
		self.assertEqual(self.judge(weight=0.15, reserved=0.03, production=True), ([], [("B-1", lw.RESERVED)]))
		self.assertEqual(self.judge(weight=0.15, moved=True, production=True), ([], [("B-1", lw.MOVED_LATER)]))

	def test_own_production_nothing_came_in_stays_pending(self):
		self.assertEqual(self.judge(came_in=0.0, production=True), ([], [("B-1", lw.ABOVE_LIMIT)]))

	def test_reserved_leftover_is_not_removed(self):
		self.assertEqual(self.judge(reserved=0.03), ([], [("B-1", lw.RESERVED)]))

	def test_back_dated_note_with_later_moves_is_not_removed(self):
		self.assertEqual(self.judge(moved=True), ([], [("B-1", lw.MOVED_LATER)]))

	def test_bars_left_nothing_to_do(self):
		self.assertEqual(self.judge(bars=1.0), ([], []))

	def test_no_piece_ledger_nothing_to_do(self):
		self.assertEqual(self.judge(bars=None), ([], []))

	def test_no_weight_left_nothing_to_do(self):
		self.assertEqual(self.judge(weight=0.0002), ([], []))

	def test_item_not_kept_in_pieces_is_left_alone(self):
		self.assertEqual(self.judge(pieces_item=0), ([], []))

	def test_nothing_came_in_stays_pending(self):
		self.assertEqual(self.judge(came_in=0.0), ([], [("B-1", lw.ABOVE_LIMIT)]))

	def test_return_does_nothing(self):
		with patch(f"{MOD}.leftover_batches") as judge:
			self.assertIsNone(lw.remove_leftover_weight(frappe._dict(name="DN-R", is_return=1)))
		judge.assert_not_called()

	def test_posted_ten_seconds_after_the_note_on_its_own_day(self):
		with patch(f"{MOD}._note_datetime", return_value=datetime(2026, 12, 5, 14, 0, 0)):
			self.assertEqual(lw.removal_datetime(None), datetime(2026, 12, 5, 14, 0, 10))
		with patch(f"{MOD}._note_datetime", return_value=datetime(2026, 12, 5, 23, 59, 55)):
			self.assertEqual(lw.removal_datetime(None), datetime(2026, 12, 5, 23, 59, 59))


# ── Real data ───────────────────────────────────────────────────────────────


def whole_batch_line(test, skip=0, production=None):
	"""An open, not-Deliver-as-Qty order line whose one reservation holds every
	bar and all the weight of one batch in Finished Goods RD. ``production``:
	True / False for a batch a Finish Work Order made / didn't make."""
	rows = frappe.db.sql("""
		select sre.name, sre.voucher_no so, sre.voucher_detail_no line, sbe.batch_no, sbe.qty, sbe.pieces,
			sbe.name entry, sre.item_code
		from `tabStock Reservation Entry` sre join `tabSerial and Batch Entry` sbe on sbe.parent=sre.name
		join `tabSales Order` so on so.name=sre.voucher_no
		where sre.docstatus=1 and sre.status in ('Reserved','Partially Reserved') and ifnull(sre.delivered_qty,0)=0
			and sre.warehouse=%(wh)s and sre.reservation_based_on='Serial and Batch' and so.deliver_as_qty=0
			and ifnull(sre.custom_is_tolerance,0)=0 and so.status not in ('Closed','On Hold','Completed')
			and sbe.pieces between 4 and 40
			and (select count(*) from `tabStock Reservation Entry` x where x.voucher_detail_no=sre.voucher_detail_no
				and x.docstatus=1 and x.status not in ('Delivered','Cancelled'))=1
			and not exists (select 1 from `tabStock Reservation Entry` y where y.voucher_no=sre.voucher_no
				and y.docstatus=1 and y.status='Partially Delivered')
		group by sre.name having count(*)=1
		order by sre.creation desc limit 80""", {"wh": FG}, as_dict=True)
	found = []
	for c in rows:
		bars = lw.bar_balance(c.item_code, FG, c.batch_no)
		if bars is None or cint(round(bars)) != cint(c.pieces):
			continue
		if abs(lw.batch_weight(c.item_code, FG, c.batch_no) - flt(c.qty)) > 0.0005:
			continue
		if lw.reserved_on_batch(FG, c.batch_no) > flt(c.qty) + 0.0005:
			continue
		if production is not None and lw.made_by_finish_work_order(c.item_code, c.batch_no) != production:
			continue
		found.append(c)
		if len(found) > skip:
			return c
	test.skipTest("no order line reserving a whole batch")


def fetch_dn(so, line):
	frappe.flags.args = None
	d = dn.make_delivery_note_custom(so, kwargs={"for_reserved_stock": True, "selected_sre": [line]})
	d.posting_date, d.set_posting_time = today(), 0
	d.items = [i for i in d.items if i.so_detail == line]
	for r in d.items:
		r.branch = r.branch or "Rolling Division"
	return d


def removals(dn_name, docstatus=1):
	return frappe.get_all("Stock Reconciliation", {lw.NOTE_FIELD: dn_name, "docstatus": docstatus}, pluck="name")


def logs(source_name):
	return frappe.get_all(rrl.DOCTYPE, {"source_name": source_name},
		["reason", "status", "batch_no", "released", "reserved_before", "restored_by"])


class TestRemovalOnRealData(FrappeTestCase):
	"""The removal itself, on a typed Qty. A Finish Work Order batch on a
	section-weight row is billed its section weight since team feedback 12
	(test_fb12_section_weight_billing); these tests keep the typed Qty."""

	def setUp(self):
		self.billing = patch("madhav.doc_events.section_weight_billing.bill_section_weight", return_value=None)
		self.billing.start()

	def tearDown(self):
		self.billing.stop()
		frappe.db.rollback()

	def deliver(self, c, share=0.99, pieces=None):
		d = fetch_dn(c.so, c.line)
		d.insert()
		if pieces is not None:
			d.items[0].pieces = pieces
		d.items[0].qty = flt(flt(c.qty) * share, 3)
		d.save()
		d.submit()
		return d

	def test_last_bars_leave_one_percent_it_is_removed_and_cancel_puts_it_back(self):
		c = whole_batch_line(self)
		d = self.deliver(c, 0.99)
		left = flt(c.qty) - flt(d.items[0].qty)

		srs = removals(d.name)
		self.assertEqual(len(srs), 1, "old code: the weight stays in stock with no bar")
		sr = frappe.get_doc("Stock Reconciliation", srs[0])
		self.assertEqual([(i.batch_no, flt(i.qty), flt(i.current_qty, 3)) for i in sr.items],
			[(c.batch_no, 0.0, flt(left, 3))])
		self.assertEqual(frappe.db.get_value("Stock Ledger Entry",
			{"voucher_no": sr.name, "is_cancelled": 0}, "posting_datetime"),
			lw.removal_datetime(d))
		gl = dict(frappe.db.sql("""select account, debit - credit from `tabGL Entry`
			where voucher_no = %s and is_cancelled = 0""", sr.name))
		stock_adjustment = frappe.get_cached_value("Company", d.company, "stock_adjustment_account")
		self.assertGreater(flt(gl.get(stock_adjustment)), 0)
		self.assertAlmostEqual(sum(gl.values()), 0, places=2)
		self.assertEqual(sr.cost_center, d.items[0].cost_center or d.get("cost_center"))
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), 0, places=4)
		self.assertGreater(flt(frappe.db.get_value("Batch", c.batch_no, "average_length")), 0,
			"the batch keeps its length")

		# The reservation's leftover was released first, and logged.
		self.assertEqual([(g.reason, g.status, g.batch_no) for g in logs(d.name)],
			[(rrl.ALL_BARS_DELIVERED, "Released", c.batch_no)])
		self.assertAlmostEqual(flt(logs(d.name)[0].released), left, places=3)

		d.reload()
		d.cancel()
		self.assertEqual((removals(d.name, 1), removals(d.name, 2)), ([], srs))
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), flt(c.qty), places=4)
		self.assertEqual(cint(round(lw.bar_balance(c.item_code, FG, c.batch_no))), cint(c.pieces))
		e = frappe.db.get_value("Serial and Batch Entry", c.entry, ["qty", "delivered_qty"], as_dict=True)
		self.assertAlmostEqual(flt(e.qty), flt(c.qty), places=4)
		self.assertAlmostEqual(flt(e.delivered_qty), 0, places=4)
		g = logs(d.name)[0]
		self.assertEqual((g.status, g.restored_by), ("Restored", frappe.session.user),
			"old code: the release record is not kept")

	def test_five_percent_left_is_not_removed_and_shows_as_pending(self):
		from madhav.madhav.report.leftover_weight_audit.leftover_weight_audit import execute

		c = whole_batch_line(self, production=False)
		d = self.deliver(c, 0.95)
		self.assertEqual(removals(d.name), [])
		self.assertGreater(lw.batch_weight(c.item_code, FG, c.batch_no), 0.04 * flt(c.qty))
		pending = execute({"event": "Leftover pending", "batch_no": c.batch_no})[1]
		self.assertEqual(len(pending), 1)
		self.assertIn("check the bar count", pending[0]["note"])

	def test_own_production_bills_section_weight_so_nothing_is_left(self):
		# Team feedback 12 (MAD-188 / MAD-198): a Finish Work Order batch on a
		# section-weight row is billed its section weight whatever Qty is typed.
		# This one was put in at section weight: nothing is left to remove.
		# (Actual-weight batches: test_fb12_section_weight_billing.)
		self.billing.stop()
		c = whole_batch_line(self, production=True)
		d = self.deliver(c, 0.95)
		self.billing.start()
		self.assertEqual(removals(d.name), [])
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), 0, places=4)

	def test_bars_still_left_nothing_is_removed(self):
		c = whole_batch_line(self)
		d = self.deliver(c, 0.5, pieces=cint(c.pieces) // 2)
		self.assertEqual(removals(d.name), [])

	def test_return_after_removal_leaves_the_removal(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		c = whole_batch_line(self)
		d = self.deliver(c, 0.99)
		srs = removals(d.name)
		self.assertEqual(len(srs), 1)
		r = make_sales_return(d.name)
		# A return comes later than the removal (10 s after the note).
		later = lw.removal_datetime(d) + timedelta(minutes=1)
		r.set_posting_time, r.posting_date, r.posting_time = 1, later.date(), later.strftime("%H:%M:%S")
		r.insert()
		r.submit()
		self.assertEqual(removals(d.name), srs)
		self.assertEqual(removals(r.name), [])
		# The returned bars come back with the weight they went out with.
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), flt(d.items[0].qty), places=3)

	def test_two_notes_on_one_batch_only_the_last_removes(self):
		c = whole_batch_line(self)
		half = cint(c.pieces) // 2
		per_bar = flt(c.qty) / cint(c.pieces)
		d1 = fetch_dn(c.so, c.line)
		d1.insert()
		d1.items[0].pieces = half
		d1.items[0].qty = flt(half * per_bar, 3)
		d1.save()
		d1.submit()
		self.assertEqual(removals(d1.name), [])

		left_bars = cint(c.pieces) - half
		frappe.db.set_single_value("Stock Settings", "role_allowed_to_over_deliver_receive", None)
		d2 = fetch_dn(c.so, c.line)
		d2.insert()
		d2.items[0].pieces = left_bars
		d2.items[0].qty = flt(flt(c.qty) - flt(d1.items[0].qty) - 0.01 * flt(c.qty), 3)
		d2.save()
		d2.submit()
		self.assertEqual(len(removals(d2.name)), 1)
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no), 0, places=4)

		# Cancelling the first note brings its bars back: the second note's
		# removal is cancelled with it (old code: ERPNext refuses the cancel,
		# "Since the stock reconciliation exists for future dates").
		srs = removals(d2.name)
		d1.reload()
		d1.cancel()
		self.assertEqual((removals(d2.name, 1), removals(d2.name, 2)), ([], srs))
		self.assertAlmostEqual(lw.batch_weight(c.item_code, FG, c.batch_no),
			flt(c.qty) - flt(d2.items[0].qty), places=4)
		self.assertEqual(cint(round(lw.bar_balance(c.item_code, FG, c.batch_no))), half)
		from madhav.madhav.report.leftover_weight_audit.leftover_weight_audit import REMOVAL_CANCELLED, execute

		rows = execute({"event": REMOVAL_CANCELLED, "delivery_note": d2.name})[1]
		self.assertIn(d1.name, rows[0]["note"])

	def test_report_shows_the_removal_and_its_cancel(self):
		from madhav.madhav.report.leftover_weight_audit.leftover_weight_audit import (
			REMOVAL_CANCELLED, REMOVED, RESTORED, RELEASED, execute)

		c = whole_batch_line(self)
		d = self.deliver(c, 0.99)
		rows = execute({"delivery_note": d.name})[1]
		self.assertEqual(sorted(r["event"] for r in rows), [REMOVED, RELEASED])
		removed = next(r for r in rows if r["event"] == REMOVED)
		self.assertAlmostEqual(-removed["weight_change"], flt(c.qty) - flt(d.items[0].qty), places=3)
		d.reload()
		d.cancel()
		rows = execute({"delivery_note": d.name})[1]
		self.assertEqual(sorted(r["event"] for r in rows), sorted([REMOVED, REMOVAL_CANCELLED, RELEASED, RESTORED]))


class TestReleaseLogPaths(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_log_rows_from_a_release_record(self):
		c = whole_batch_line(self)
		rec = {"sre": c.name, "so_detail": c.line, "entries": [
			{"name": c.entry, "qty": flt(c.qty), "batch_no": c.batch_no, "released": 0.02},
			{"name": c.entry, "qty": flt(c.qty), "batch_no": c.batch_no, "released": 0.0}]}
		names = rrl.log_releases([rec, None], "Sales Order", c.so, rrl.ORDER_CLOSED)
		self.assertEqual(len(names), 1, "nothing released, no row")
		g = frappe.get_doc(rrl.DOCTYPE, names[0])
		self.assertEqual((g.sales_order, g.so_detail, g.item_code, g.warehouse, g.batch_no, g.status),
			(c.so, c.line, c.item_code, FG, c.batch_no, "Released"))
		self.assertAlmostEqual(g.released, 0.02)
		# A Sales Order close is never marked Restored by a note's cancel.
		self.assertEqual(rrl.mark_restored("Sales Order", c.so), 0)

	def test_cancelled_whole_reservation_counts_its_open_weight(self):
		c = whole_batch_line(self)
		rec = rrl.cancelled_reservation_record(c.name)
		self.assertEqual([(e["batch_no"], round(e["released"], 6)) for e in rec["entries"]],
			[(c.batch_no, round(flt(c.qty), 6))])
