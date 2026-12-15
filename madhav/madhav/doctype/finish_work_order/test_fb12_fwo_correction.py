# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Correct a submitted Finish Work Order within 72 hours (team feedback 12, MAD-208).

Team (10 Dec 2026): "Correction should be allowed upto 72 hours to change
quantity, pieces, length, batch."
"""

from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, cint, flt, now_datetime, nowdate

from madhav.madhav.doctype.finish_work_order import correction as c

MOD = "madhav.madhav.doctype.finish_work_order.correction"
NOW = datetime(2026, 12, 11, 12, 0, 0)


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def _doc(name="FWO-1", **kw):
	d = frappe._dict(name=name, docstatus=1, pending_work_orders=[], flags=frappe._dict())
	d.update(kw)
	return d


class TestWindow(FrappeTestCase):
	def check(self, hours, blockers=(), correct_blockers=None):
		"""correct_blockers: what Correct itself can't take back (default: the same as plain Cancel)."""
		doc = _doc()
		plan = frappe._dict(blockers=list(blockers if correct_blockers is None else correct_blockers))
		with patch(f"{MOD}.submitted_at", return_value=add_to_date(NOW, hours=-hours)), \
			patch(f"{MOD}.correction_blockers", return_value=list(blockers)), \
			patch(f"{MOD}.correction_plan", return_value=plan):
			c.check_correction_allowed(doc, now=NOW)

	def test_cancel_after_qc_points_to_correct(self):
		# MAD-208 wording (15 Dec 2026): the batch only went on to QC, which Correct takes back.
		with self.assertRaises(frappe.ValidationError) as e:
			self.check(1, ["Row 1: batch B1 has moved on: Stock Entry STE-1."], correct_blockers=[])
		msg = str(e.exception)
		self.assertIn("Correct", msg)
		self.assertIn("STE-1", msg)
		self.assertNotIn("can't be corrected", msg)

	def test_cancel_after_delivery_still_says_it_cannot_be_corrected(self):
		with self.assertRaises(frappe.ValidationError) as e:
			self.check(1, ["Row 1: batch B1 has moved on: Delivery Note DN-1."],
				correct_blockers=["Row 1: batch B1 is on submitted Delivery Note DN-1."])
		self.assertIn("can't be corrected or cancelled", str(e.exception))

	def test_71_hours_is_allowed(self):
		self.check(71)

	def test_exactly_72_hours_is_allowed(self):
		self.check(72)

	def test_73_hours_is_refused_and_says_why(self):
		with self.assertRaises(frappe.ValidationError) as e:
			self.check(73)
		self.assertIn("72 hours", str(e.exception))
		self.assertIn("73 hours ago", str(e.exception))

	def test_used_stock_is_refused_with_each_reason(self):
		with self.assertRaises(frappe.ValidationError) as e:
			self.check(1, ["Row 1: batch B1 has moved on: Delivery Note DN-1.", "Row 2: batch B2 is reserved"])
		self.assertIn("DN-1", str(e.exception))
		self.assertIn("B2", str(e.exception))

	def test_data_fix_flag_skips_the_checks(self):
		doc = _doc()
		doc.flags.ignore_correction_window = True
		with patch(f"{MOD}.submitted_at", return_value=add_to_date(NOW, hours=-500)), \
			patch(f"{MOD}.correction_blockers", return_value=["x"]):
			c.check_correction_allowed(doc, now=NOW)

	def test_unknown_submit_time_only_checks_the_stock(self):
		with patch(f"{MOD}.submitted_at", return_value=None), \
			patch(f"{MOD}.correction_blockers", return_value=[]):
			c.check_correction_allowed(_doc(), now=NOW)

	def test_finish_work_order_cancel_runs_the_check(self):
		from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder

		with patch(f"{MOD}.check_correction_allowed", side_effect=frappe.ValidationError("late")) as chk:
			with self.assertRaises(frappe.ValidationError):
				FinishWorkOrder.before_cancel(_doc())
		chk.assert_called_once()


class TestSubmitTime(FrappeTestCase):
	def test_amended_order_keeps_the_first_submit(self):
		first = _doc("FWO-1", pending_work_orders=[frappe._dict(stock_entry_reference="SE-1")])
		second = _doc("FWO-1-1", amended_from="FWO-1", pending_work_orders=[frappe._dict(stock_entry_reference="SE-2")])
		with patch.object(c.frappe.db, "exists", return_value=True), \
			patch.object(c.frappe, "get_doc", return_value=first), \
			patch.object(c.frappe.db, "sql", return_value=[[datetime(2026, 12, 9, 8, 0)]]) as sql:
			self.assertEqual(c.submitted_at(second), datetime(2026, 12, 9, 8, 0))
		self.assertEqual(set(sql.call_args[0][1][0]), {"SE-1", "SE-2"})

	def test_no_stock_entry_no_time(self):
		self.assertIsNone(c.submitted_at(_doc(pending_work_orders=[frappe._dict(stock_entry_reference=None)])))


# ── Real data (each test rolls back) ────────────────────────────────────────


def open_work_order(deliver_as_qty):
	rows = frappe.db.sql(
		"""select wo.name, wo.production_item, wo.fg_warehouse, wo.sales_order, wo.sales_order_item,
			wo.qty, wo.produced_qty, wo.pending_pcs, wo.length, wo.variation_allowed, wo.item_name,
			wo.customer, so.customer_name, so.deliver_as_qty, i.weight_per_meter, wo.bom_no, wo.company
		from `tabWork Order` wo
		join `tabSales Order` so on so.name = wo.sales_order
		join `tabSales Order Item` soi on soi.name = wo.sales_order_item
		join tabItem i on i.name = wo.production_item
		where wo.docstatus = 1 and wo.status in ('Not Started', 'In Process')
			and so.status in ('To Deliver and Bill', 'To Deliver') and so.docstatus = 1
			and ifnull(soi.quality_required, ifnull(so.quality_required, 0)) = 0
			and ifnull(soi.assorted_length, '') = '' and soi.length_size > 3
			and wo.fg_warehouse = soi.warehouse and i.has_batch_no = 1
			and wo.qty - wo.produced_qty > 2 and wo.pending_pcs > 10 and i.weight_per_meter > 0
			and ifnull(so.deliver_as_qty, 0) = %s
		order by wo.creation desc limit 40""",
		cint(deliver_as_qty),
		as_dict=True,
	)
	for wo in rows:
		for rm in frappe.get_all("BOM Item", filters={"parent": wo.bom_no}, pluck="item_code") + ["RM000085"]:
			b = frappe.db.sql(
				"""select sbe.batch_no, sle.warehouse, sum(sbe.qty) qty from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				where sle.item_code = %s and sle.is_cancelled = 0 and sle.warehouse like 'Raw Material%%'
				group by sbe.batch_no, sle.warehouse having qty > 20 order by qty desc limit 1""",
				rm,
				as_dict=True,
			)
			if b:
				return wo, frappe._dict(item_code=rm, **b[0])
	return None, None


def submitted_fwo(test, deliver_as_qty, pieces=10):
	wo, rm = open_work_order(deliver_as_qty)
	if not wo:
		test.skipTest("no open Work Order with raw material")
	qty = flt(pieces * flt(wo.length) * flt(wo.weight_per_meter) / 1000 * 1.02, 3)
	fwo = frappe.new_doc("Finish Work Order")
	fwo.company, fwo.posting_date = wo.company, nowdate()
	fwo.append("pending_work_orders", {
		"work_order": wo.name, "party": wo.customer, "party_name": wo.customer_name, "quality_required": 0,
		"sales_order_qty": wo.qty, "target_warehouse": wo.fg_warehouse, "item": wo.production_item,
		"item_name": wo.item_name, "stock_uom": "Tonne", "grade": wo.item_name, "pieces": wo.pending_pcs,
		"length_size": wo.length, "actual_average_length": wo.length, "ready_pieces": pieces,
		"variation": wo.variation_allowed, "actual_weight": wo.weight_per_meter,
		"standard_weight": wo.weight_per_meter, "actual_section_weight": wo.weight_per_meter,
		"qty": flt(wo.qty) - flt(wo.produced_qty), "ready_qty": qty,
		"remaining_qty": flt(wo.qty) - flt(wo.produced_qty), "sales_order": wo.sales_order,
		"deliver_as_qty": cint(wo.deliver_as_qty),
	})
	fwo.append("raw_materials", {"source_warehouse": rm.warehouse, "item_code": rm.item_code,
		"batch_no": rm.batch_no, "qty": flt(qty * 1.08, 3)})
	before = frappe.db.get_value("Work Order", wo.name, ["produced_qty", "completed_pcs"], as_dict=True)
	fwo.insert()
	fwo.submit()
	return wo, frappe.get_doc("Finish Work Order", fwo.name), before


def made(fwo):
	(row, item, wh, batch, se), = c.produced_batches(fwo)
	return batch, wh, se


def balance(batch):
	return flt(frappe.db.sql(
		"""select sum(sbe.qty) from `tabSerial and Batch Entry` sbe
		join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
		where sbe.batch_no = %s and sbb.docstatus = 1 and sbb.is_cancelled = 0""",
		batch,
	)[0][0])


def age(fwo, hours):
	at = add_to_date(now_datetime(), hours=-hours)
	for r in fwo.pending_work_orders:
		if r.stock_entry_reference:
			frappe.db.set_value("Stock Entry", r.stock_entry_reference, "creation", at, update_modified=False)


class TestCorrectOnRealData(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def wo_now(self, wo):
		return frappe.db.get_value("Work Order", wo.name, ["produced_qty", "completed_pcs"], as_dict=True)

	def test_section_weight_row_corrected_and_resubmitted(self):
		wo, fwo, before = submitted_fwo(self, 0)
		batch, wh, se = made(fwo)
		age(fwo, 71)
		new_name = c.correct_finish_work_order(fwo.name)
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 2)
		self.assertAlmostEqual(balance(batch), 0, places=6)
		mid = self.wo_now(wo)
		self.assertAlmostEqual(flt(mid.produced_qty), flt(before.produced_qty), places=3)
		self.assertEqual(cint(mid.completed_pcs), cint(before.completed_pcs), "old code took the bars off twice")

		new = frappe.get_doc("Finish Work Order", new_name)
		self.assertEqual((new.docstatus, new.amended_from), (0, fwo.name))
		self.assertFalse(new.pending_work_orders[0].stock_entry_reference)
		r = new.pending_work_orders[0]
		r.ready_pieces = 12
		r.ready_qty = flt(12 * flt(wo.length) * flt(wo.weight_per_meter) / 1000, 3)
		new.raw_materials[0].qty = flt(r.ready_qty * 1.08, 3)
		new.save()
		new.submit()
		batch2, wh2, se2 = made(frappe.get_doc("Finish Work Order", new.name))
		self.assertAlmostEqual(balance(batch2), flt(r.ready_qty), places=3)
		after = self.wo_now(wo)
		self.assertAlmostEqual(flt(after.produced_qty) - flt(before.produced_qty), flt(r.ready_qty), places=3)
		self.assertEqual(cint(after.completed_pcs) - cint(before.completed_pcs), 12)
		reserved = frappe.db.sql(
			"""select sre.voucher_detail_no from `tabStock Reservation Entry` sre
			join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
			where sre.docstatus = 1 and sbe.batch_no = %s""", batch2, pluck=True)
		self.assertEqual(reserved, [wo.sales_order_item])

		# The amended order keeps the first submit time: still about 71 h.
		self.assertAlmostEqual(c.hours_since_submit(new), 71, delta=0.2)
		# Cancel after the correction: back to before both.
		frappe.get_doc("Finish Work Order", new.name).cancel()
		end = self.wo_now(wo)
		self.assertAlmostEqual(flt(end.produced_qty), flt(before.produced_qty), places=3)
		self.assertEqual(cint(end.completed_pcs), cint(before.completed_pcs))

	def test_73_hours_refused_correct_and_cancel(self):
		wo, fwo, before = submitted_fwo(self, 1)
		age(fwo, 73)
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn("72 hours", str(e.exception))
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Finish Work Order", fwo.name).cancel()
		self.assertFalse(c.get_correction_status(fwo.name)["allowed"])
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 1)

	def test_deliver_as_qty_row_corrected_weight(self):
		wo, fwo, before = submitted_fwo(self, 1)
		new = frappe.get_doc("Finish Work Order", c.correct_finish_work_order(fwo.name))
		r = new.pending_work_orders[0]
		r.ready_qty = flt(r.ready_qty * 0.95, 3)
		new.save()
		new.submit()
		batch2, wh, se = made(frappe.get_doc("Finish Work Order", new.name))
		self.assertAlmostEqual(balance(batch2), flt(r.ready_qty), places=3)

	def test_batch_on_a_draft_note_or_delivered_is_refused(self):
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		wo, fwo, before = submitted_fwo(self, 0)
		batch, wh, se = made(fwo)
		frappe.flags.args = None
		dn = make_delivery_note_custom(wo.sales_order, kwargs={"for_reserved_stock": True, "selected_sre": [wo.sales_order_item]})
		dn.posting_date, dn.set_posting_time = nowdate(), 0
		dn.items = [d for d in dn.items if d.so_detail == wo.sales_order_item]
		dn.insert()
		if batch not in frappe.get_all("Serial and Batch Entry", {"parent": dn.items[0].serial_and_batch_bundle}, pluck="batch_no"):
			self.skipTest("the note took other batches")
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn(dn.name, str(e.exception))
		dn.submit()
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn("moved on", str(e.exception))
		dn.cancel()
		self.assertTrue(c.correct_finish_work_order(fwo.name))
