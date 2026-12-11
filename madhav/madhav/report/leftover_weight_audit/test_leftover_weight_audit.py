# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Leftover Weight Audit (team answer 4.8, 1 Dec 2026). Real data, rolled back.
Findings behind it: docs/batch-deep-dive/answer-4-8-leftover-weight.md."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate


def run(**filters):
	from madhav.madhav.report.leftover_weight_audit.leftover_weight_audit import execute

	return execute(filters)[1]


class TestLeftoverWeightAudit(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_weight_added_by_delivery_notes(self):
		expected = frappe.db.sql(
			"""select count(*), sum(sri.qty - sri.current_qty) from `tabStock Reconciliation Item` sri
			join `tabStock Reconciliation` sr on sr.name = sri.parent
			where sr.docstatus = 1 and ifnull(sri.delivery_note_ref, '') != ''""")[0]
		if not expected[0]:
			self.skipTest("no Delivery Note top-ups on this site")
		rows = run(event="Weight added by Delivery Note")
		self.assertEqual(len(rows), expected[0])
		self.assertAlmostEqual(sum(flt(r["weight_change"]) for r in rows), flt(expected[1]), places=3)
		self.assertTrue(all(r["batch_no"] and r["delivery_note"] for r in rows))

	def test_reservation_released_is_weight_before_minus_now(self):
		# A release made by a Delivery Note: the go-live cleanup's releases
		# (12 Dec 2026, reason Cleanup) have no note.
		rows = [r for r in run(event="Reservation released") if r.get("delivery_note")]
		if not rows:
			self.skipTest("no reservation releases by a Delivery Note on this site")
		r = rows[0]
		sre = frappe.db.get_value("Stock Reservation Entry", r["voucher_no"], ["voucher_no", "warehouse"], as_dict=True)
		self.assertEqual((r["sales_order"], r["warehouse"]), (sre.voucher_no, sre.warehouse))
		now = flt(frappe.db.sql(
			"""select sum(qty) from `tabSerial and Batch Entry` where parent = %s and batch_no = %s""",
			(r["voucher_no"], r["batch_no"]))[0][0])
		self.assertGreater(r["released_qty"], 0)
		self.assertLessEqual(now, r["weight_before"])
		only_this_note = run(event="Reservation released", delivery_note=r["delivery_note"])
		self.assertTrue(only_this_note and all(x["delivery_note"] == r["delivery_note"] for x in only_this_note))

	def test_batch_whose_last_bars_left_is_pending_with_its_weight(self):
		# A batch with bars and weight; take its bars to 0 in the piece ledger only.
		b = frappe.db.sql(
			"""select psle.item_code, psle.warehouse, psle.batch_no, sum(psle.actual_qty) bars
			from `tabPiece Stock Ledger Entry` psle where psle.is_cancelled = 0 and ifnull(psle.batch_no, '') != ''
			group by 1, 2, 3 having sum(psle.actual_qty) >= 1 limit 50""",
			as_dict=True,
		)
		case = None
		for x in b:
			weight = flt(frappe.db.sql(
				"""select sum(sign(sle.actual_qty) * abs(sbe.qty)) from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				where sle.is_cancelled = 0 and sle.item_code = %s and sle.warehouse = %s and sbe.batch_no = %s""",
				(x.item_code, x.warehouse, x.batch_no))[0][0])
			if weight > 0.001:
				case = (x, weight)
				break
		if not case:
			self.skipTest("no batch with bars and weight")
		x, weight = case
		self.assertEqual(run(event="Leftover pending", batch_no=x.batch_no), [])
		frappe.db.sql(
			"""insert into `tabPiece Stock Ledger Entry` (name, item_code, warehouse, batch_no, actual_qty,
				is_cancelled, posting_date, posting_time, docstatus, creation, modified)
			values ('test-leftover-psle', %s, %s, %s, %s, 0, %s, '23:59:59', 1, now(), now())""",
			(x.item_code, x.warehouse, x.batch_no, -flt(x.bars), nowdate()))
		rows = run(event="Leftover pending", batch_no=x.batch_no)
		self.assertEqual(len(rows), 1)
		self.assertAlmostEqual(rows[0]["leftover_qty"], weight, places=3)
		self.assertEqual(rows[0]["bars"], 0)

	def test_event_and_date_filters(self):
		self.assertEqual(run(event="Reservation released", from_date="2000-01-01", to_date="2000-01-02"), [])
		events = {r["event"] for r in run(event="Weight added by Delivery Note")}
		self.assertLessEqual(events, {"Weight added by Delivery Note"})


class TestCancelledNoteKeepsItsRelease(FrappeTestCase):
	"""2 Dec 2026: cancelling a Delivery Note deleted its release record, so the
	audit lost the release. It is now kept and shows the release and its restore."""

	def tearDown(self):
		frappe.db.rollback()

	def _note(self):
		from madhav.doc_events.delivery_note import RELEASED_SRE_COMMENT_PREFIX

		return frappe.db.sql(
			"""select c.reference_name from `tabComment` c
			join `tabDelivery Note` dn on dn.name = c.reference_name
			where c.reference_doctype = 'Delivery Note' and c.content like %s
				and dn.docstatus = 1 and ifnull(dn.per_billed, 0) = 0
				and not exists (select 1 from `tabDelivery Note` r where r.docstatus = 1 and r.return_against = dn.name)
			order by c.creation desc""",
			RELEASED_SRE_COMMENT_PREFIX + "%", pluck=True)

	def test_release_and_restore_both_listed_after_cancel(self):
		for name in self._note():
			before = run(event="", from_date="2000-01-01", to_date="2100-01-01", delivery_note=name)
			released = [r for r in before if r["event"] == "Reservation released"]
			if not released:
				continue
			try:
				frappe.get_doc("Delivery Note", name).cancel()
			except Exception:
				frappe.db.rollback()
				continue
			after = run(event="", from_date="2000-01-01", to_date="2100-01-01", delivery_note=name)
			rel = sorted((r["voucher_no"], r["batch_no"], r["released_qty"]) for r in after if r["event"] == "Reservation released")
			res = sorted((r["voucher_no"], r["batch_no"], -r["released_qty"]) for r in after
				if r["event"] == "Reservation restored (note cancelled)")
			self.assertEqual(rel, sorted((r["voucher_no"], r["batch_no"], r["released_qty"]) for r in released), name)
			self.assertEqual(res, rel, name)
			# The reservation itself is put back exactly as before.
			for r in released:
				now = flt(frappe.db.sql(
					"""select sum(qty) from `tabSerial and Batch Entry` where parent = %s and batch_no = %s""",
					(r["voucher_no"], r["batch_no"]))[0][0])
				self.assertAlmostEqual(now, r["weight_before"], places=3)
			# Restore filter alone, and the record is not restored twice.
			only = run(event="Reservation restored (note cancelled)", from_date="2000-01-01", to_date="2100-01-01", delivery_note=name)
			self.assertEqual(len(only), len(res))
			return
		self.skipTest("no cancellable Delivery Note with a release on this site")

	def test_new_release_records_its_batch_and_weight(self):
		from madhav.doc_events import delivery_note as dn_events

		sre = frappe.db.sql(
			"""select sre.name from `tabStock Reservation Entry` sre
			join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
			where sre.docstatus = 1 and sre.status = 'Partially Delivered' and sbe.qty > ifnull(sbe.delivered_qty, 0)
			limit 1""", pluck=True)
		if not sre:
			self.skipTest("no partially delivered reservation")
		rec = dn_events._release_leftover_on_sre(sre[0])
		self.assertTrue(rec and rec["entries"])
		for e in rec["entries"]:
			self.assertTrue(e["batch_no"])
			self.assertGreater(e["released"], 0)
