# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Roll back rows of a Finish Work Order (MAD-208, team feedback 17).

Team, 17 Dec 2026: "major problem is that if Finish work order is used even of
any single line item then it does not allow to correct the Finish work order.
so alternatively we can plan to roll back the production entry to reduce the
production of FG, Scrap and to reduce consumption of RM connected with this
Finish work order."

Real-data tests use the local production copy (16 Dec) and roll back after
each test. They are skipped where those documents don't exist.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.doctype.finish_work_order import correction as corr
from madhav.madhav.doctype.finish_work_order import roll_back as rb

FG_RD = "Finished Goods RD - MUPL"


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


def _balance(item, batch):
	from madhav.madhav.report.po_sheet.bulk import batch_warehouse_balances

	return {w: flt(q, 3) for w, q in batch_warehouse_balances([batch]).get((item, batch), {}).items()}


def _reservations(batch):
	return frappe.db.sql(
		"""select sre.name, sre.voucher_detail_no, sre.reserved_qty, sre.from_voucher_type, sre.from_voucher_no
		from `tabStock Reservation Entry` sre join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
		where sre.docstatus = 1 and sre.status not in ('Cancelled', 'Delivered') and sbe.batch_no = %s""",
		batch, as_dict=True)


def _wo(name):
	return frappe.db.get_value("Work Order", name, ["qty", "produced_qty", "status", "completed_pcs", "pending_pcs",
		"pending_qty", "sales_order_item"], as_dict=True)


def _stock_value_change(entry):
	return flt(frappe.db.sql("""select sum(stock_value_difference) from `tabStock Ledger Entry`
		where voucher_no = %s and is_cancelled = 0""", entry)[0][0], 2)


class RealData(FrappeTestCase):
	FWO = None

	def setUp(self):
		if self.FWO and not frappe.db.exists("Finish Work Order", {"name": self.FWO, "docstatus": 1}):
			self.skipTest(f"{self.FWO} is not on this site")
		self.window = patch.object(corr, "check_correction_window", lambda doc, now=None: None)
		self.window.start()

	def tearDown(self):
		self.window.stop()
		frappe.db.rollback()
		frappe.local.message_log = []
		# Names used here come back after the rollback.
		if hasattr(frappe.local, "request_cache"):
			frappe.local.request_cache.clear()

	def plan(self, idx, fwo=None):
		return [r for r in rb.get_roll_back_plan(fwo or self.FWO)["rows"] if r["idx"] == idx][0]

	def roll(self, idxs, fwo=None):
		p = rb.get_roll_back_plan(fwo or self.FWO)
		return rb.roll_back_rows(fwo or self.FWO, [r["row"] for r in p["rows"] if r["idx"] in idxs], p["signature"])


class TestTeamShape(RealData):
	"""PEN-WO-00700: row 1's batch went through QC transfer STE-26-0701 together
	with row 11's and was then delivered (DCA/26-27/1741), as in the team's
	PEN-WO-00728 (STE-26-0729, DCA/26-27/1764)."""

	FWO = "PEN-WO-00700"

	def test_only_the_undelivered_row_is_offered(self):
		row1, row11 = self.plan(1), self.plan(11)
		self.assertFalse(row1["allowed"])
		self.assertIn("Delivery Note DCA/26-27/1741", " ".join(row1["reasons"]))
		self.assertTrue(row11["allowed"])
		self.assertEqual(row11["warehouse"], FG_RD)

	def test_roll_back_takes_the_row_back_at_the_same_value(self):
		doc = frappe.get_doc("Finish Work Order", self.FWO)
		row = doc.pending_work_orders[10]
		p = self.plan(11)
		before = _wo(row.work_order)
		reserved = _reservations(p["batch"])
		self.assertEqual([r.from_voucher_type for r in reserved], ["Stock Transfer"])

		entry = self.roll([11])[0]
		se = frappe.get_doc("Stock Entry", entry)
		self.assertEqual((se.purpose, se.source_stock_entry, se.work_order or None),
			("Disassemble", row.stock_entry_reference, None))
		# batch out of where it is now, at its production value; balanced; no GL entry
		self.assertEqual(_balance(row.item, p["batch"]), {})
		self.assertAlmostEqual(_stock_value_change(entry), 0, places=2)
		self.assertFalse(frappe.get_all("GL Entry", filters={"voucher_no": entry, "is_cancelled": 0}))
		fg = [d for d in se.items if d.is_finished_item][0]
		made = abs(flt(frappe.db.get_value("Stock Ledger Entry", {"voucher_no": row.stock_entry_reference,
			"voucher_detail_no": fg.ste_detail, "is_cancelled": 0}, "stock_value_difference")))
		gone = abs(flt(frappe.db.get_value("Stock Ledger Entry", {"voucher_no": entry, "voucher_detail_no": fg.name,
			"is_cancelled": 0}, "stock_value_difference")))
		self.assertAlmostEqual(made, gone, places=2)
		# reservation of the QC transfer cancelled, the transfer itself kept
		self.assertEqual(_reservations(p["batch"]), [])
		self.assertEqual(cint(frappe.db.get_value("Stock Transfer", "STE-26-0701", "docstatus")), 1)
		# Work Order and order line no longer count the row
		after = _wo(row.work_order)
		self.assertAlmostEqual(flt(before.produced_qty) - flt(after.produced_qty), p["qty"], places=3)
		self.assertEqual(flt(after.completed_pcs), flt(before.completed_pcs) - p["pieces"])
		self.assertEqual(after.status, "In Process")
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Order Item", after.sales_order_item, "produced_qty")),
			flt(after.produced_qty), places=3)
		self.assertEqual(rb.rolled_back_qty_of_work_order(row.work_order), p["qty"])
		# Fetch Pending Work Orders offers it again
		pend = frappe.call("madhav.api.populate_pending_work_orders", filters={"wo_number": row.work_order})
		self.assertEqual(len(pend), 1)
		# the row shows it
		self.assertEqual(frappe.get_doc("Finish Work Order", self.FWO).pending_work_orders[10].rolled_back_by, entry)

	def test_same_row_is_not_rolled_back_twice(self):
		entry = self.roll([11])[0]
		self.assertFalse(self.plan(11)["allowed"])
		self.assertIn(entry, self.plan(11)["reasons"][0])
		row = frappe.get_doc("Finish Work Order", self.FWO).pending_work_orders[10]
		with self.assertRaises(frappe.ValidationError):
			rb.roll_back_rows(self.FWO, [row.name])

	def test_cancelling_the_roll_back_puts_everything_back(self):
		doc = frappe.get_doc("Finish Work Order", self.FWO)
		row = doc.pending_work_orders[10]
		p = self.plan(11)
		before = _wo(row.work_order)
		line_before = frappe.db.get_value("Sales Order Item", before.sales_order_item,
			["produced_qty", "stock_reserved_qty"], as_dict=True)
		reserved = _reservations(p["batch"])
		entry = self.roll([11])[0]
		frappe.get_doc("Stock Entry", entry).cancel()
		self.assertEqual(_balance(row.item, p["batch"]), {FG_RD: flt(p["qty"], 3)})
		after = _wo(row.work_order)
		for k in ("qty", "produced_qty", "completed_pcs", "pending_pcs", "pending_qty", "status"):
			self.assertEqual(after[k], before[k], k)
		line_after = frappe.db.get_value("Sales Order Item", before.sales_order_item,
			["produced_qty", "stock_reserved_qty"], as_dict=True)
		self.assertEqual(line_after, line_before)
		again = _reservations(p["batch"])
		self.assertEqual([(r.voucher_detail_no, flt(r.reserved_qty), r.from_voucher_type, r.from_voucher_no) for r in again],
			[(r.voucher_detail_no, flt(r.reserved_qty), r.from_voucher_type, r.from_voucher_no) for r in reserved])
		self.assertTrue(self.plan(11)["allowed"])

	def test_window_of_72_hours(self):
		self.window.stop()
		try:
			with self.assertRaisesRegex(frappe.ValidationError, "72 hours"):
				rb.get_roll_back_plan(self.FWO)  # submitted 11 Dec
		finally:
			self.window.start()


class TestManyRows(RealData):
	"""PEN-WO-00714: rows in Quality Inspection (two scrap items; two raw-material
	rows), in Restraight, and in Finished Goods RD reserved by the order itself."""

	FWO = "PEN-WO-00714"

	def test_each_row_balanced_with_scrap_and_raw_materials(self):
		doc = frappe.get_doc("Finish Work Order", self.FWO)
		entries = self.roll([3, 8, 13, 16])
		self.assertEqual(len(set(entries)), 4)
		for idx, entry in zip((3, 8, 13, 16), entries):
			row = doc.pending_work_orders[idx - 1]
			source = {d.name: d for d in frappe.get_doc("Stock Entry", row.stock_entry_reference).items}
			se = frappe.get_doc("Stock Entry", entry)
			self.assertEqual(sorted((d.item_code, flt(d.transfer_qty)) for d in se.items),
				sorted((d.item_code, flt(d.transfer_qty)) for d in source.values()), idx)
			for d in se.items:
				src = source[d.ste_detail]
				if d.is_finished_item or d.is_scrap_item:
					self.assertTrue(d.s_warehouse and not d.t_warehouse)
				else:
					self.assertEqual(d.t_warehouse, src.s_warehouse)
			self.assertAlmostEqual(_stock_value_change(entry), 0, places=2)
			self.assertFalse(frappe.get_all("GL Entry", filters={"voucher_no": entry, "is_cancelled": 0}), idx)
		restraight = frappe.get_doc("Stock Entry", entries[2])
		self.assertEqual([d.s_warehouse for d in restraight.items if d.is_finished_item], ["Restraight - MUPL"])

	def test_own_reservation_cancelled_and_made_again(self):
		p = self.plan(16)
		reserved = _reservations(p["batch"])
		self.assertEqual([(r.from_voucher_type, r.from_voucher_no) for r in reserved], [("Finish Work Order", self.FWO)])
		entry = self.roll([16])[0]
		self.assertEqual(_reservations(p["batch"]), [])
		frappe.get_doc("Stock Entry", entry).cancel()
		again = _reservations(p["batch"])
		self.assertEqual([(r.voucher_detail_no, r.from_voucher_type, r.from_voucher_no) for r in again],
			[(r.voucher_detail_no, r.from_voucher_type, r.from_voucher_no) for r in reserved])

	def test_po_sheet_leaves_the_row_out(self):
		from madhav.madhav.report.po_sheet.po_sheet import get_data

		row = frappe.get_doc("Finish Work Order", self.FWO).pending_work_orders[15]
		line = frappe.db.get_value("Work Order", row.work_order, "sales_order_item")

		def figures():
			r = [x for x in get_data({"sales_order": row.sales_order})
				if x.get("sales_order_item") == line and not x.get("batch_no")][0]
			return flt(r.get("ready_weight")), flt(r.get("qc_accepted_pc")), flt(r.get("pending_ready_weight"))

		ready, accepted, pending = figures()
		entry = self.roll([16])[0]
		ready2, accepted2, pending2 = figures()
		self.assertAlmostEqual(ready - ready2, flt(row.ready_qty), places=3)
		self.assertEqual(accepted - accepted2, flt(row.ready_pieces))
		self.assertGreater(pending2, pending)
		frappe.get_doc("Stock Entry", entry).cancel()
		self.assertEqual(figures(), (ready, accepted, pending))

	def test_delivered_row_not_offered(self):
		self.assertFalse(self.plan(39)["allowed"])


class TestCorrectAndCancel(RealData):
	FWO = "PEN-WO-00716"

	def test_correct_and_cancel_refused_while_a_row_is_rolled_back(self):
		self.assertEqual(corr.get_correction_plan(self.FWO)["blockers"], [])
		entry = self.roll([1])[0]
		blockers = corr.get_correction_plan(self.FWO)["blockers"]
		self.assertEqual(len(blockers), 1)
		self.assertIn(entry, blockers[0])
		self.assertIn("rolled back", blockers[0])
		doc = frappe.get_doc("Finish Work Order", self.FWO)
		doc.flags.ignore_permissions = True
		with self.assertRaisesRegex(frappe.ValidationError, "rolled back"):
			doc.cancel()

	def test_correct_works_again_after_the_roll_back_is_cancelled(self):
		entry = self.roll([1])[0]
		frappe.get_doc("Stock Entry", entry).cancel()
		self.assertEqual(corr.get_correction_plan(self.FWO)["blockers"], [])

	def test_cancel_refused_once_the_raw_material_is_used(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		entry = self.roll([1])[0]
		rm = [d for d in frappe.get_doc("Stock Entry", entry).items if d.t_warehouse][0]
		batch = frappe.db.get_value("Serial and Batch Entry", {"parent": rm.serial_and_batch_bundle}, "batch_no")
		issue = make_stock_entry(item_code=rm.item_code, qty=flt(rm.transfer_qty), from_warehouse=rm.t_warehouse,
			company=frappe.db.get_value("Stock Entry", entry, "company"), batch_no=batch, do_not_save=True)
		for d in issue.items:
			d.cost_center, d.branch = rm.cost_center, rm.branch
		issue.insert()
		issue.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "raw material it gave back has been used"):
			frappe.get_doc("Stock Entry", entry).cancel()

	def test_manual_disassembly_of_the_production_is_refused(self):
		row = frappe.get_doc("Finish Work Order", self.FWO).pending_work_orders[1]
		p = self.plan(2)
		se = frappe.new_doc("Stock Entry")
		se.update({"stock_entry_type": "Disassemble", "purpose": "Disassemble",
			"company": frappe.db.get_value("Stock Entry", row.stock_entry_reference, "company"),
			"source_stock_entry": row.stock_entry_reference, "from_bom": 1, "fg_completed_qty": p["qty"],
			"bom_no": frappe.db.get_value("Stock Entry", row.stock_entry_reference, "bom_no")})
		se._add_items_for_disassembly_from_stock_entry()
		for d in se.items:
			d.cost_center = "Rolling Division - MUPL"
			if d.is_finished_item:
				d.s_warehouse = p["warehouse"]
		se.insert()
		with self.assertRaisesRegex(frappe.ValidationError, "Roll back rows"):
			se.submit()

	def test_changed_since_the_dialog(self):
		row = frappe.get_doc("Finish Work Order", self.FWO).pending_work_orders[0]
		with self.assertRaisesRegex(frappe.ValidationError, "changed since"):
			rb.roll_back_rows(self.FWO, [row.name], ["not what is there now"])
		self.assertEqual(rb.rolled_back_rows(frappe.get_doc("Finish Work Order", self.FWO)), {})

	def test_other_reservation_stops_it(self):
		p = self.plan(2)
		for r in _reservations(p["batch"]):
			frappe.db.set_value("Stock Reservation Entry", r.name, "from_voucher_type", "Batch Wise Reservation Tool")
		q = self.plan(2)
		self.assertFalse(q["allowed"])
		self.assertIn("is reserved to Sales Order", q["reasons"][0])


class TestUnplanned(RealData):
	FWO = "PEN-WO-00704"

	def test_unplanned_rows_work_order_is_closed_then_reopened(self):
		row = frappe.get_doc("Finish Work Order", self.FWO).pending_work_orders[9]
		self.assertEqual(cint(row.make_it_unplanned), 1)
		before = _wo(row.work_order)
		entry = self.roll([10])[0]
		after = _wo(row.work_order)
		self.assertEqual((after.status, flt(after.produced_qty)), ("Closed", 0))
		self.assertFalse(frappe.call("madhav.api.populate_pending_work_orders", filters={"wo_number": row.work_order}))
		frappe.get_doc("Stock Entry", entry).cancel()
		self.assertEqual(_wo(row.work_order), before)


class TestRates(FrappeTestCase):
	"""set_roll_back_rates on stand-in rows: the raw material takes the value of
	what goes out, in paise, so the stock ledger nets to zero."""

	def test_raw_material_takes_the_value_out_in_paise(self):
		def row(name, item, qty, rate=0.0, s=None, t=None, fg=0, scrap=0, ste="x"):
			d = frappe._dict(name=name, item_code=item, transfer_qty=qty, basic_rate=rate, s_warehouse=s,
				t_warehouse=t, is_finished_item=fg, is_scrap_item=scrap, ste_detail=ste, set_basic_rate_manually=0)
			d.precision = lambda f: 2
			return d

		items = [
			row("a", "RM1", 4.0, 1, t="RM", ste="s-rm1"),
			row("b", "RM2", 3.241, 1, t="RM", ste="s-rm2"),
			row("c", "SC1", 0.233, 50645.572065379, s="SC", scrap=1, ste="s-sc1"),
			row("d", "SC2", 0.102, 50648.677832102, s="SC", scrap=1, ste="s-sc2"),
			row("e", "FG", 6.725, 999, s="QC", fg=1, ste="s-fg"),
		]
		se = frappe._dict(items=items, source_stock_entry="MAN-1", purpose="Disassemble")
		values = [frappe._dict(voucher_detail_no=k, value=v) for k, v in
			(("s-rm1", -200000.0), ("s-rm2", -161836.78), ("s-fg", 344667.47), ("s-sc1", 11941.64), ("s-sc2", 5227.67))]
		with patch.object(rb, "is_roll_back", return_value=True), patch.object(rb.frappe.db, "sql", return_value=values):
			rb.set_roll_back_rates(se)
		fg = items[4]
		self.assertAlmostEqual(fg.basic_rate * fg.transfer_qty, 344667.47, places=6)
		out = round(344667.47 + round(0.233 * 50645.572065379, 2) + round(0.102 * 50648.677832102, 2), 2)
		ins = [round(d.transfer_qty * d.basic_rate, 2) for d in items[:2]]
		self.assertAlmostEqual(sum(ins), out, places=6)
		self.assertTrue(all(d.set_basic_rate_manually for d in items[:2]))
		# split by what each raw material row was worth
		self.assertAlmostEqual(ins[0] / out, 200000.0 / 361836.78, places=4)


class TestVirtualFieldIsNotALink(FrappeTestCase):
	"""Found in the local browser check (18 Dec): "Rolled back by" was a virtual Link to Stock Entry.
	Frappe's cancel check (check_if_doc_is_linked) looks up every Link field that points at the
	doctype in the database, and a virtual field has no column, so cancelling ANY Stock Entry failed
	with "Unknown column 'tabPending Work Orders.rolled_back_by'"."""

	def test_rolled_back_by_is_not_a_link_field(self):
		import json, os
		path = os.path.join(os.path.dirname(__file__), "..", "pending_work_orders", "pending_work_orders.json")
		fields = {f["fieldname"]: f for f in json.load(open(path))["fields"]}
		f = fields["rolled_back_by"]
		self.assertTrue(f.get("is_virtual"))
		self.assertNotIn(f["fieldtype"], ("Link", "Dynamic Link"))

	def test_no_virtual_link_field_points_at_stock_entry(self):
		"""Any virtual Link to Stock Entry in the app's doctypes breaks Stock Entry cancel."""
		import glob, json, os
		root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
		bad = []
		for path in glob.glob(os.path.join(root, "**", "*.json"), recursive=True):
			try:
				d = json.load(open(path))
			except Exception:
				continue
			if not isinstance(d, dict) or d.get("doctype") != "DocType":
				continue
			for f in d.get("fields", []):
				if f.get("is_virtual") and f.get("fieldtype") == "Link":
					bad.append(f"{d.get('name')}.{f.get('fieldname')}")
		self.assertEqual(bad, [])
