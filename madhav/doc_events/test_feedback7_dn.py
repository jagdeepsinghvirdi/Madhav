"""Team feedback 7 (3 Dec 2026), Delivery Note.

DC 2: no Invoice Qty tolerance on assorted lengths T/L and F/L. Their batches
carry a book length (F/L: 11 m) while the bars go out at their real length
(12 m), so the invoice weight is often ~9 % over; the shortfall Stock
Reconciliation tops the batch up as before. R/L keeps the 3 % check.

Q7: an extra bar the mill made for an order stays reserved to it after its
line is fully delivered, while the order's 20 % can still take it. Bars the
20 % cannot take are released, and weight with no bar behind it is released
as before (feedback 4).

Real-data tests run on the production copy and roll back.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.doc_events import delivery_note as dn

MOD = "madhav.doc_events.delivery_note"
FG = "Finished Goods RD - MUPL"


def row(**kw):
	base = dict(idx=1, custom_deliver_as_qty=1, qty=11.0, invoice_qty=12.0, conversion_factor=1,
		so_detail=None, si_detail=None, batch_no=None, serial_and_batch_bundle=None, assorted_length=None)
	base.update(kw)
	return frappe._dict(base)


# ── DC 2 ────────────────────────────────────────────────────────────────────


class TestTlFlHeldOnLive(FrappeTestCase):
	"""Live release of 5 Dec 2026: the T/L, F/L exemption waits for the team's test on demo."""

	def test_fl_row_keeps_the_3_percent_on_live(self):
		with patch(f"{MOD}._delivery_tolerance_percent", return_value=3), self.assertRaises(frappe.ValidationError):
			dn._enforce_delivery_tolerance(SimpleNamespace(items=[row(assorted_length="F/L")]))


@unittest.skipIf(dn.HOLD_TL_FL_EXEMPTION, "held on demo for the live release of 5 Dec 2026")
class TestAssortedLengthHasNoInvoiceQtyLimit(FrappeTestCase):
	def enforce(self, *rows):
		with patch(f"{MOD}._delivery_tolerance_percent", return_value=3):
			dn._enforce_delivery_tolerance(SimpleNamespace(items=list(rows)))

	def test_fl_row_9_percent_over_submits(self):
		# Old code: "Invoice Qty 12.0 differs from Qty 11.0 by 9.09%".
		self.enforce(row(assorted_length="F/L"))
		self.enforce(row(assorted_length="T/L", invoice_qty=9.5))  # under by 13.6 % too

	def test_rl_and_fixed_lengths_keep_the_3_percent(self):
		for value in ("R/L", None):
			with self.assertRaises(frappe.ValidationError):
				self.enforce(row(assorted_length=value))

	def test_one_fl_row_does_not_exempt_the_others(self):
		with self.assertRaises(frappe.ValidationError):
			self.enforce(row(assorted_length="F/L"), row(idx=2, assorted_length=""))

	def test_batch_then_order_line_when_the_row_is_blank(self):
		batch = frappe.db.get_value("Batch", {"assorted_length": "F/L"}, "name")
		line = frappe.db.get_value("Sales Order Item", {"assorted_length": "T/L", "docstatus": 1}, "name")
		plain = frappe.db.get_value("Sales Order Item", {"assorted_length": "", "docstatus": 1}, "name")
		if not (batch and line and plain):
			self.skipTest("no F/L batch or T/L order line")
		self.assertTrue(dn._skips_invoice_qty_tolerance(row(batch_no=batch)))
		self.assertTrue(dn._skips_invoice_qty_tolerance(row(so_detail=line)))
		self.assertFalse(dn._skips_invoice_qty_tolerance(row(so_detail=plain)))
		# The row's own value wins over the batch's.
		self.assertFalse(dn._skips_invoice_qty_tolerance(row(batch_no=batch, assorted_length="R/L")))

	def test_old_fl_spelling_counts(self):
		self.assertTrue(dn._skips_invoice_qty_tolerance(row(assorted_length="FL")))

	def test_fl_row_does_not_switch_off_the_relaxation_for_the_note(self):
		# Row 1 F/L 9 % over its qty, row 2 2 % over: ERPNext's over-delivery
		# check is relaxed for the note. Old code: False (row 1 "outside").
		doc = SimpleNamespace(items=[row(assorted_length="F/L"), row(idx=2, qty=10, invoice_qty=10.2)])
		with patch(f"{MOD}._delivery_tolerance_percent", return_value=3):
			self.assertTrue(dn._over_delivery_rows_inside_tolerance(doc))
			doc.items[1].invoice_qty = 10.5
			self.assertFalse(dn._over_delivery_rows_inside_tolerance(doc))


def reserved_line(test, pieces=(4, 30), deliver_as_qty=None, offset=0):
	"""An open order line with one reservation (one batch) in Finished Goods RD,
	nothing delivered, no other line of the order fully delivered with bars
	still reserved."""
	cond = "" if deliver_as_qty is None else f"and so.deliver_as_qty = {cint(deliver_as_qty)}"
	rows = frappe.db.sql(f"""
		select sre.name, sre.voucher_no so, sre.voucher_detail_no line, sbe.batch_no, sbe.qty, sbe.pieces,
			sbe.name entry
		from `tabStock Reservation Entry` sre join `tabSerial and Batch Entry` sbe on sbe.parent=sre.name
		join `tabSales Order` so on so.name=sre.voucher_no
		where sre.docstatus=1 and sre.status in ('Reserved','Partially Reserved') and ifnull(sre.delivered_qty,0)=0
			and sre.warehouse=%(wh)s and sre.reservation_based_on='Serial and Batch'
			and ifnull(sre.custom_is_tolerance,0)=0 and so.status not in ('Closed','On Hold','Completed')
			and sbe.pieces between %(lo)s and %(hi)s {cond}
			and (select count(*) from `tabStock Reservation Entry` x where x.voucher_detail_no=sre.voucher_detail_no
				and x.docstatus=1 and x.status not in ('Delivered','Cancelled'))=1
			and not exists (select 1 from `tabStock Reservation Entry` y where y.voucher_no=sre.voucher_no
				and y.docstatus=1 and y.status='Partially Delivered')
		group by sre.name having count(*)=1
		order by sre.creation desc limit 1 offset %(off)s""",
		{"wh": FG, "lo": pieces[0], "hi": pieces[1], "off": offset}, as_dict=True)
	if not rows:
		test.skipTest("no open line with one reservation")
	return rows[0]


def fetch_dn(so, line):
	frappe.flags.args = None
	d = dn.make_delivery_note_custom(so, kwargs={"for_reserved_stock": True, "selected_sre": [line]})
	d.posting_date, d.set_posting_time = today(), 0
	d.items = [i for i in d.items if i.so_detail == line]
	for r in d.items:
		r.branch = r.branch or "Rolling Division"
		if cint(r.custom_deliver_as_qty):
			r.invoice_qty = r.qty
	return d


def stock_reconciliations(dn_name, docstatus):
	return frappe.db.sql_list("""select distinct sr.name from `tabStock Reconciliation` sr
		join `tabStock Reconciliation Item` i on i.parent = sr.name
		where i.delivery_note_ref = %s and sr.docstatus = %s""", (dn_name, docstatus))


@unittest.skipIf(dn.HOLD_TL_FL_EXEMPTION, "held on demo for the live release of 5 Dec 2026")
class TestAssortedLengthOnRealData(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_fl_batch_9_percent_over_is_topped_up_and_cancel_undoes_it(self):
		c = reserved_line(self, pieces=(2, 60))
		frappe.db.set_value("Sales Order", c.so, "deliver_as_qty", 1)
		frappe.db.set_value("Batch", c.batch_no, "assorted_length", "F/L")
		d = fetch_dn(c.so, c.line)
		d.insert()
		qty = flt(d.items[0].qty)
		d.items[0].invoice_qty = flt(qty * 1.09, 3)  # 11 m book, 12 m actual
		d.save()
		d.submit()  # old code: "Invoice Qty ... above the 3% tolerance"
		d.reload()
		self.assertAlmostEqual(flt(d.items[0].qty), flt(qty * 1.09, 3), places=3)
		srs = stock_reconciliations(d.name, 1)
		self.assertEqual(len(srs), 1, "the weight difference is topped up by one Stock Reconciliation")
		diff = sum(flt(r.difference_qty) for r in frappe.get_all("Stock Reconciliation Item",
			{"parent": srs[0]}, ["difference_qty"]))
		self.assertAlmostEqual(diff, flt(d.items[0].difference_qty), places=3)
		self.assertGreater(diff, 0.05 * qty)
		d.cancel()
		self.assertEqual(stock_reconciliations(d.name, 1), [])
		self.assertEqual(stock_reconciliations(d.name, 2), srs)


# ── Q7 ──────────────────────────────────────────────────────────────────────


def bar(entry, line="L1", left_qty=0.755, left_bars=1, sre="SRE-1", delivered=3.022, pieces=5):
	return frappe._dict(entry=entry, so_detail=line, left_qty=left_qty, left_bars=left_bars, sre=sre,
		delivered_qty=delivered, pieces=pieces)


class TestPlanKeptExtraBars(FrappeTestCase):
	def plan(self, candidates, allowance, excess, pct=20, cf=None):
		with patch.object(dn.frappe.db, "get_single_value", return_value=pct), \
			patch(f"{MOD}._open_reserved_by_line", return_value={}), \
			patch(f"{MOD}._order_over_delivery_figures",
				return_value=frappe._dict(allowance=allowance, excess=excess)), \
			patch.object(dn.frappe.db, "sql", return_value=list((cf or {}).items())):
			return dn.plan_kept_extra_bars("SO-1", candidates)

	def test_team_case_00637_bar_does_not_fit(self):
		# Order 4.835 t: 20 % = 0.967; line 2 already 0.759 over, so 0.208 left.
		self.assertEqual(self.plan([bar("E1")], allowance=0.967, excess=0.759), {"E1": 0})

	def test_bar_that_fits_is_kept(self):
		self.assertEqual(self.plan([bar("E1")], allowance=0.967, excess=0.1), {"E1": 1})

	def test_two_bars_only_one_fits(self):
		self.assertEqual(self.plan([bar("E1", left_qty=1.5, left_bars=2)], 0.967, 0.1), {"E1": 1})
		self.assertEqual(self.plan([bar("E1"), bar("E2", sre="SRE-2")], 0.967, 0.1), {"E1": 1, "E2": 0})

	def test_no_allowance_releases_as_before(self):
		self.assertEqual(self.plan([bar("E1")], 10, 0, pct=0), {"E1": 0})

	def test_bars_taken_away_from_the_projected_excess(self):
		# The candidates' own weight is not counted twice: it is taken off the
		# order's open reservations before the figure is made.
		seen = {}

		def figures(so, extra, pct):
			seen.update(extra)
			return frappe._dict(allowance=1, excess=0)

		with patch.object(dn.frappe.db, "get_single_value", return_value=20), \
			patch(f"{MOD}._open_reserved_by_line", return_value={"L1": 1.0, "L2": 0.4}), \
			patch(f"{MOD}._order_over_delivery_figures", side_effect=figures), \
			patch.object(dn.frappe.db, "sql", return_value=[]):
			dn.plan_kept_extra_bars("SO-1", [bar("E1", left_qty=0.755)], {"L1": 0.2})
		self.assertAlmostEqual(seen["L1"], 1.0 - 0.2 - 0.755)
		self.assertEqual(seen["L2"], 0.4)


class TestReleaseKeepsWholeBars(FrappeTestCase):
	def test_weight_without_bars_is_still_released(self):
		# Feedback 4 path unchanged: all bars delivered, the weight goes.
		doc = SimpleNamespace(name="DN-1", is_return=0, items=[frappe._dict(so_detail="L-NONE")])
		with patch(f"{MOD}._stuck_sres_for_so_line", return_value=[]), \
			patch(f"{MOD}._sres_with_all_bars_delivered", return_value=["SRE-04081"]), \
			patch(f"{MOD}._release_leftover_on_sre", return_value=None) as rel:
			dn.release_fully_delivered_so_reservations(doc)
		rel.assert_called_once_with("SRE-04081")


def projected_excess(sales_order, exclude_line=None):
	"""How far the order's lines would go beyond their qty if every open
	reservation were delivered (order UOM), worked out here on its own."""
	excess = 0
	for line in frappe.db.sql("""select soi.name, soi.qty, soi.delivered_qty, soi.conversion_factor,
			(select ifnull(sum(reserved_qty - ifnull(delivered_qty, 0)), 0) from `tabStock Reservation Entry` sre
				where sre.voucher_detail_no = soi.name and sre.docstatus = 1
				and sre.status not in ('Delivered', 'Cancelled')) as open_qty
			from `tabSales Order Item` soi where soi.parent = %s and soi.docstatus = 1""", sales_order, as_dict=True):
		if line.name == exclude_line:
			continue
		delivered = flt(line.delivered_qty) + flt(line.open_qty) / (flt(line.conversion_factor) or 1)
		excess += max(0, delivered - flt(line.qty))
	return excess


class TestExtraBarsOnRealData(FrappeTestCase):
	"""An order line whose reservation holds 2 bars more than the line: a note
	delivers the line in full and leaves the 2 bars."""

	def tearDown(self):
		frappe.db.rollback()

	def setup_case(self, bars_room):
		"""Line qty lowered to all bars but 2; the order's 20 % set so that
		``bars_room`` bars fit."""
		c = reserved_line(self, deliver_as_qty=0)
		per_bar = flt(c.qty) / cint(c.pieces)
		line_qty = flt(c.qty - 2 * per_bar, 3)
		frappe.db.set_value("Sales Order Item", c.line, {"qty": line_qty, "stock_qty": line_qty})
		total = flt(frappe.db.sql("select sum(qty) from `tabSales Order Item` where parent=%s", c.so)[0][0])
		base = projected_excess(c.so, exclude_line=c.line)
		if bars_room is None:
			pct = 0
		else:
			pct = (base + bars_room * (flt(c.qty) - line_qty) / 2) / total * 100
		frappe.db.set_single_value("Stock Settings", "over_reservation_allowance", pct)
		c.update(per_bar=per_bar, line_qty=line_qty, left=flt(c.qty) - line_qty)
		return c

	def deliver_line(self, c):
		d = fetch_dn(c.so, c.line)
		d.items[0].pieces = cint(c.pieces) - 2
		d.insert()
		d.reload()
		self.assertEqual(cint(d.items[0].pieces), cint(c.pieces) - 2)
		self.assertAlmostEqual(flt(d.items[0].qty), c.line_qty, places=3)
		d.submit()
		return d

	def entry(self, c):
		return frappe.db.get_value("Serial and Batch Entry", c.entry, ["qty", "delivered_qty", "pieces"], as_dict=True)

	def released_records(self, dn_name):
		return frappe.get_all("Comment", {"reference_name": dn_name,
			"content": ["like", dn.RELEASED_SRE_COMMENT_PREFIX + "%"]}, pluck="content")

	def test_two_extra_bars_one_fits_the_20_percent(self):
		c = self.setup_case(bars_room=1.5)
		d = self.deliver_line(c)
		e = self.entry(c)
		# Old code: qty back to delivered (both bars released), 6 pieces left on the entry.
		self.assertAlmostEqual(flt(e.qty) - flt(e.delivered_qty), c.left / 2, places=3)
		self.assertEqual(cint(e.pieces), cint(c.pieces) - 1)
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", c.name, "status"), "Partially Delivered")
		self.assertEqual(len(self.released_records(d.name)), 1)

		# Cancel: both bars reserved again, as before the note.
		d.cancel()
		e = self.entry(c)
		self.assertAlmostEqual(flt(e.qty), flt(c.qty), places=3)
		self.assertEqual(cint(e.pieces), cint(c.pieces))
		self.assertAlmostEqual(flt(e.delivered_qty), 0, places=3)

	def test_both_bars_fit_nothing_released_then_a_later_note_delivers_them(self):
		c = self.setup_case(bars_room=2.5)
		d = self.deliver_line(c)
		e = self.entry(c)
		self.assertAlmostEqual(flt(e.qty), flt(c.qty), places=3)  # old code: released
		self.assertEqual(self.released_records(d.name), [])

		# The team then delivers the kept bars within the order's 20 %.
		frappe.db.set_single_value("Stock Settings", "role_allowed_to_over_deliver_receive", None)
		frappe.clear_cache()
		d2 = fetch_dn(c.so, c.line)
		self.assertAlmostEqual(sum(flt(i.qty) for i in d2.items), c.left, places=3)
		d2.insert()
		d2.submit()
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", c.name, "status"), "Delivered")

	def test_no_allowance_releases_both_bars_as_before(self):
		c = self.setup_case(bars_room=None)
		d = self.deliver_line(c)
		e = self.entry(c)
		self.assertAlmostEqual(flt(e.qty), flt(e.delivered_qty), places=3)
		self.assertEqual(len(self.released_records(d.name)), 1)

	def test_return_after_delivery_releases_nothing(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		c = self.setup_case(bars_room=2.5)
		d = self.deliver_line(c)
		r = make_sales_return(d.name)
		r.posting_date, r.set_posting_time = today(), 0
		r.insert()
		r.submit()
		e = self.entry(c)
		self.assertAlmostEqual(flt(e.qty), flt(c.qty), places=3)  # the return released nothing

	def test_later_note_using_the_20_percent_releases_a_kept_bar(self):
		c = self.setup_case(bars_room=2.5)
		d = self.deliver_line(c)
		# Lower the allowance: the order's 20 % can now take only one bar. The
		# next note on any line of the order looks at the kept bars again.
		frappe.db.set_single_value("Stock Settings", "over_reservation_allowance",
			flt(frappe.db.get_single_value("Stock Settings", "over_reservation_allowance"))
			- 1.0 * c.left / 2 / flt(frappe.db.sql(
				"select sum(qty) from `tabSales Order Item` where parent=%s", c.so)[0][0]) * 100)
		other_line = frappe.db.get_value("Sales Order Item", {"parent": c.so, "name": ["!=", c.line]}, "name")
		if not other_line:
			self.skipTest("one-line order")
		other = SimpleNamespace(name=d.name, is_return=0, items=[frappe._dict(so_detail=other_line)])
		dn.release_fully_delivered_so_reservations(other)
		e = self.entry(c)
		self.assertAlmostEqual(flt(e.qty) - flt(e.delivered_qty), c.left / 2, places=3)
		self.assertEqual(cint(e.pieces), cint(c.pieces) - 1)
		# Cancelling that note puts the bar back. (The note here is the first
		# one again, which itself released nothing.)
		dn.restore_released_so_reservations(frappe._dict(name=other.name))
		e = self.entry(c)
		self.assertAlmostEqual(flt(e.qty), flt(c.qty), places=3)
		self.assertEqual(cint(e.pieces), cint(c.pieces))
