# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Roll back rows: every figure back at its production value (MAD-208, team feedback 18).

Team, 18 Dec 2026 (demo PEN-WO-00739 row 3): "the stock value recorded at the time of the rollback does
not match the original stock value captured during the initial Finish Work Order entry". MUST26-11653 put
scrap SC000002 in at 38,800; the roll back MUST26-11655 took it out at 50,648.68 (the oldest scrap in
Scrap RD, FIFO) and so gave the raw material back at 48,290 instead of 47,083.78.

Now scrap goes out at the rate its production put it in (the FIFO lot of that rate), so the raw material
comes back at its own value. Real data of the local production copy; every test rolls back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.doctype.finish_work_order import correction as corr
from madhav.madhav.doctype.finish_work_order import roll_back as rb


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def _values(entry):
	return {
		r.voucher_detail_no: flt(r.v, 2)
		for r in frappe.db.sql(
			"""select voucher_detail_no, sum(stock_value_difference) v from `tabStock Ledger Entry`
			where voucher_no = %s and is_cancelled = 0 group by voucher_detail_no""",
			entry,
			as_dict=True,
		)
	}


def _lot_left(item_code, warehouse, rate, qty):
	"""Is a FIFO lot of ``qty`` at ``rate`` still in the warehouse (the scrap was not used since)?"""
	import json

	last = frappe.db.get_value("Stock Ledger Entry", {"item_code": item_code, "warehouse": warehouse,
		"is_cancelled": 0}, ["stock_queue", "qty_after_transaction"], order_by="posting_datetime desc, creation desc",
		as_dict=True)
	if not last or flt(last.qty_after_transaction) < qty:
		return False
	return any(abs(flt(b[1]) - rate) < 0.01 and flt(b[0]) >= qty - 0.0005 for b in json.loads(last.stock_queue or "[]"))


def _in_stock(item_code, warehouse, qty):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty")) >= qty


def fwo_with_scrap_row():
	"""(Finish Work Order, row idx) of a submitted order whose row can be rolled back and whose production
	entry made scrap that is still in its warehouse at the rate it came in, at a rate other than the oldest
	scrap there (otherwise FIFO alone would give the same figure)."""
	for fwo in frappe.get_all("Finish Work Order", filters={"docstatus": 1}, order_by="creation desc", limit=40,
			pluck="name"):
		doc = frappe.get_doc("Finish Work Order", fwo)
		doc.flags.ignore_correction_window = True
		for p in rb.roll_back_plan(doc):
			if p.reasons:
				continue
			scrap = frappe.get_all("Stock Entry Detail", filters={"parent": p.stock_entry, "is_scrap_item": 1,
				"transfer_qty": [">", 0]}, fields=["name", "item_code", "t_warehouse", "transfer_qty", "valuation_rate"])
			if not scrap or not all(_in_stock(s.item_code, s.t_warehouse, flt(s.transfer_qty)) for s in scrap):
				continue
			for s in scrap:
				first = frappe.db.sql("""select incoming_rate from `tabStock Ledger Entry` where item_code = %s
					and warehouse = %s and is_cancelled = 0 and actual_qty > 0 order by posting_datetime, creation
					limit 1""", (s.item_code, s.t_warehouse))
				if first and abs(flt(first[0][0]) - flt(s.valuation_rate)) > 1:
					if _lot_left(s.item_code, s.t_warehouse, flt(s.valuation_rate), flt(s.transfer_qty)):
						return fwo, p.idx
	return None, None


class TestTheTeamsCase(FrappeTestCase):
	def setUp(self):
		self.fwo, self.idx = fwo_with_scrap_row()
		if not self.fwo:
			self.skipTest("no Finish Work Order row with scrap at a rate other than the oldest")
		self.window = patch.object(corr, "check_correction_window", lambda doc, now=None: None)
		self.window.start()

	def tearDown(self):
		self.window.stop()
		frappe.db.rollback()
		frappe.local.message_log = []
		if hasattr(frappe.local, "request_cache"):
			frappe.local.request_cache.clear()

	def test_every_row_goes_back_at_its_production_value(self):
		p = [r for r in rb.get_roll_back_plan(self.fwo)["rows"] if r["idx"] == self.idx][0]
		plan = rb.get_roll_back_plan(self.fwo)
		entry = rb.roll_back_rows(self.fwo, [p["row"]], plan["signature"])[0]
		se = frappe.get_doc("Stock Entry", entry)
		made = _values(se.source_stock_entry)
		back = _values(entry)
		for d in se.items:
			# same value, opposite sign: finished batch and scrap out, raw material in
			self.assertAlmostEqual(back[d.name], -made[d.ste_detail], places=1, msg=f"{d.item_code} ({d.name})")
		self.assertAlmostEqual(sum(back.values()), 0, places=2)
		self.assertFalse(frappe.get_all("GL Entry", filters={"voucher_no": entry, "is_cancelled": 0}))
		scrap = [d for d in se.items if d.is_scrap_item]
		self.assertTrue(scrap)
		for d in scrap:
			src = frappe.db.get_value("Stock Entry Detail", d.ste_detail, "valuation_rate")
			self.assertAlmostEqual(flt(d.basic_rate), flt(src), delta=0.01)

	def test_cancelling_the_roll_back_puts_the_values_back(self):
		plan = rb.get_roll_back_plan(self.fwo)
		p = [r for r in plan["rows"] if r["idx"] == self.idx][0]
		entry = rb.roll_back_rows(self.fwo, [p["row"]], plan["signature"])[0]
		frappe.get_doc("Stock Entry", entry).cancel()
		self.assertEqual(_values(entry), {})


class TestRules(FrappeTestCase):
	def test_only_scrap_rows_get_a_set_outgoing_rate(self):
		def row(name, rate, s=None, t=None, fg=0, batch=None):
			return frappe._dict(name=name, basic_rate=rate, s_warehouse=s, t_warehouse=t, is_finished_item=fg,
				batch_no=batch, serial_and_batch_bundle=None)

		se = frappe._dict(docstatus=1, items=[row("rm", 47083.78, t="RM"), row("sc", 38800.0, s="SC"),
			row("fg", 49603.9, s="QC", fg=1, batch="B1")])
		sles = [frappe._dict(voucher_detail_no=n, actual_qty=q) for n, q in (("rm", 0.943), ("sc", -0.096), ("fg", -0.82))]
		with patch.object(rb, "is_roll_back", return_value=True):
			rb.set_roll_back_outgoing_rates(se, sles)
		self.assertEqual([s.get("outgoing_rate") for s in sles], [None, 38800.0, None])
		# not on cancel (ERPNext reverses the posted values itself)
		se.docstatus = 2
		sles = [frappe._dict(voucher_detail_no="sc", actual_qty=-0.096)]
		with patch.object(rb, "is_roll_back", return_value=True):
			rb.set_roll_back_outgoing_rates(se, sles)
		self.assertIsNone(sles[0].get("outgoing_rate"))

	def test_scrap_used_since_goes_out_at_its_stock_rate(self):
		"""No lot left at the production's rate: as before, ERPNext's rate, the raw material takes the difference."""
		def row(name, item, qty, rate=0.0, s=None, t=None, fg=0, scrap=0, ste="x"):
			d = frappe._dict(name=name, item_code=item, transfer_qty=qty, basic_rate=rate, s_warehouse=s,
				t_warehouse=t, is_finished_item=fg, is_scrap_item=scrap, ste_detail=ste, set_basic_rate_manually=0)
			d.precision = lambda f: 2
			return d

		items = [row("a", "RM1", 0.943, 1, t="RM", ste="s-rm"), row("c", "SC1", 0.096, 50648.68, s="SC", scrap=1,
			ste="s-sc"), row("e", "FG", 0.82, 1, s="QC", fg=1, ste="s-fg")]
		se = frappe._dict(items=items, source_stock_entry="MAN-1", purpose="Disassemble")
		values = [frappe._dict(voucher_detail_no=k, value=v) for k, v in
			(("s-rm", -44400.0), ("s-fg", 40675.2), ("s-sc", 3724.8))]
		for left, rm_value in ((True, 44400.0), (False, round(40675.2 + round(0.096 * 50648.68, 2), 2))):
			# the lot came in at 3724.8 / 0.096 = 38,800
			items[1].basic_rate = 50648.68
			with patch.object(rb, "is_roll_back", return_value=True), \
					patch.object(rb.frappe.db, "sql", return_value=values), \
					patch.object(rb, "_scrap_lot_rate", return_value=38800.0 if left else None):
				rb.set_roll_back_rates(se)
			self.assertAlmostEqual(round(items[0].transfer_qty * items[0].basic_rate, 2), rm_value, places=2, msg=left)
