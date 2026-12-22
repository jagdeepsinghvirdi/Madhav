# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet corrections, team feedback 5 (30 Nov 2026).

- Dispatch was matched by order + item code: an order with the same item on two
  lines (two lengths) showed both lines' dispatch on each, and draft or
  cancelled invoices counted. It now comes from the line's Delivery Notes,
  since almost no invoice carries its order line.
- Trading lines counted each reservation twice in Clearance.
- Clearance counted cancelled reservations (docstatus 1 and 2).
- "Show Batch Wise" showed a diagnostic pop-up for every line.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet

DELIVERED = [
	# Two lines of one order, same item FG000938, 10.8 m and 12 m.
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=1, qty=2.0, pieces=8),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-12", docstatus=1, qty=3.0, pieces=10),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=2, qty=1.0, pieces=4),  # cancelled
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=0, qty=1.0, pieces=4),  # draft
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-10.8", docstatus=1, qty=-0.5, pieces=-2),  # return
	# Invoice made from the first note: already counted through the note.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-10.8", docstatus=1, qty=2.0, pieces=8,
		parent="SINV-FROM-DN", dn_detail="DNI-1", delivery_note="DN-1"),
	# Invoice that moved the stock itself (Update Stock) for the 12 m line.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-12", docstatus=1, qty=1.0, pieces=3,
		parent="SINV-STOCK", dn_detail=None, delivery_note=None),
	# Invoice without Update Stock and no note: no stock left with it.
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-12", docstatus=1, qty=4.0, pieces=12,
		parent="SINV-BILL-ONLY", dn_detail=None, delivery_note=None),
	frappe._dict(doctype="Sales Invoice", name="SINV-FROM-DN", update_stock=0),
	frappe._dict(doctype="Sales Invoice", name="SINV-STOCK", update_stock=1),
	frappe._dict(doctype="Sales Invoice", name="SINV-BILL-ONLY", update_stock=0),
]


def _fake_get_all(rows):
	real = frappe.get_all

	def side_effect(doctype, *a, filters=None, pluck=None, **k):
		if doctype not in ("Delivery Note Item", "Sales Invoice Item", "Sales Invoice", "Stock Reservation Entry"):
			return real(doctype, *a, filters=filters, pluck=pluck, **k)
		out = []
		for r in rows:
			if r.get("doctype", doctype) != doctype:
				continue
			keep = True
			for f, v in (filters or {}).items():
				if isinstance(v, list) and v[0] == "in":
					keep &= r.get(f) in v[1]
				else:
					keep &= r.get(f) == v
			if keep:
				out.append(r)
		return [r[pluck] for r in out] if pluck else out

	return side_effect


class TestDispatchPerLine(FrappeTestCase):
	def _dispatch(self, line):
		with patch.object(po_sheet.frappe, "get_all", side_effect=_fake_get_all(DELIVERED)):
			return po_sheet.get_line_dispatch(line)

	def test_dispatch_comes_from_the_lines_delivery_notes(self):
		# Most invoices carry no order line (Nov 2026: 7 of 1,321), so notes are the source.
		self.assertEqual(self._dispatch("LINE-10.8"), (6, 1.5))

	def test_invoice_that_moved_stock_counts_once(self):
		# 3 t / 10 pcs by note, 1 t / 3 pcs by an Update Stock invoice; the bill-only invoice does not count.
		self.assertEqual(self._dispatch("LINE-12"), (13, 4.0))

	def test_line_with_nothing_dispatched_shows_nothing(self):
		self.assertEqual(self._dispatch("LINE-OTHER"), (0, 0))


class TestReservedQtyCountedOnce(FrappeTestCase):
	def test_each_reservation_counted_once_per_warehouse(self):
		rows = [
			frappe._dict(name="SRE-A", warehouse="FG", reserved_qty=2.0),
			frappe._dict(name="SRE-B", warehouse="FG", reserved_qty=1.5),
			frappe._dict(name="SRE-C", warehouse="Trading", reserved_qty=4.0),
		]
		self.assertEqual(po_sheet.reserved_qty_by_warehouse(rows), {"FG": 3.5, "Trading": 4.0})

	def test_trading_branch_uses_the_single_count(self):
		import inspect

		src = inspect.getsource(po_sheet._build_rows)  # the row loop moved out of get_data (2 Dec 2026)
		self.assertNotIn("sb_entries", src)
		self.assertEqual(src.count("reserved_qty_by_warehouse(sre_rows)"), 2)


class TestClearanceIgnoresCancelledReservations(FrappeTestCase):
	def test_only_submitted_reservations(self):
		rows = [
			frappe._dict(voucher_type="Sales Order", voucher_no="SO-1", voucher_detail_no="L1", docstatus=1,
				name="SRE-A", reserved_qty=2.0),
			frappe._dict(voucher_type="Sales Order", voucher_no="SO-1", voucher_detail_no="L1", docstatus=2,
				name="SRE-B", reserved_qty=2.0),
		]
		with patch.object(po_sheet.frappe, "get_all", side_effect=_fake_get_all(rows)):
			out = po_sheet.get_line_reservations("SO-1", "L1", ["name", "reserved_qty"])
		self.assertEqual([r.name for r in out], ["SRE-A"])


class TestNoDiagnosticPopUp(FrappeTestCase):
	def test_report_code_has_no_msgprint(self):
		import inspect

		self.assertNotIn("msgprint", inspect.getsource(po_sheet))


class TestCancelledOrdersLeftOut(FrappeTestCase):
	"""2 Dec 2026: the PO Sheet listed cancelled Sales Orders (79 on the
	production copy); the newer reports already leave them out."""

	def test_cancelled_order_has_no_rows(self):
		name = frappe.db.get_value("Sales Order", {"docstatus": 2}, "name")
		if not name:
			self.skipTest("no cancelled Sales Order on this site")
		rows = po_sheet.get_data(frappe._dict(sales_order=name)) or []
		self.assertEqual([r for r in rows if (r.get("sales_order") or r.get("so_no")) == name], [])
		self.assertEqual(rows, [], name)

	def test_submitted_order_still_listed(self):
		name = frappe.db.get_value(
			"Sales Order", {"docstatus": 1, "status": ["not in", ["Closed", "Completed"]]}, "name")
		rows = po_sheet.get_data(frappe._dict(sales_order=name)) or []
		self.assertTrue(rows, name)

	def test_drafts_kept_unless_submitted_only(self):
		seen = []
		real = frappe.get_all

		def spy(doctype, *args, **kwargs):
			if doctype == "Sales Order":
				seen.append(kwargs.get("filters"))
				return []
			return real(doctype, *args, **kwargs)

		with patch.object(po_sheet.frappe, "get_all", side_effect=spy):
			po_sheet.get_data(frappe._dict())
			po_sheet.get_data(frappe._dict(submitted_only=1))
		self.assertEqual(seen[0]["docstatus"], ["!=", 2])
		self.assertEqual(seen[1]["docstatus"], 1)


class TestBulkLookups(FrappeTestCase):
	"""Team feedback 6 (2 Dec 2026): the PO Sheet and the three reports built on
	it made about 14 queries per order line (318,201 for FG Pending To Roll on
	the production copy; 72-224 s). The lookups are now one query each per run."""

	def _big_order(self):
		row = frappe.db.sql(
			"""select parent, count(*) n from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and soi.is_manufacture = 1
			group by parent order by n desc limit 1""", as_dict=True)
		if not row:
			self.skipTest("no submitted manufacturing order")
		return row[0]

	def test_query_count_does_not_grow_with_lines(self):
		order = self._big_order()
		calls = []
		real = frappe.db.sql

		def counting(*a, **k):
			calls.append(1)
			return real(*a, **k)

		with patch.object(frappe.db, "sql", side_effect=counting):
			rows = po_sheet.get_data(frappe._dict(sales_order=order.parent, type="Manufacturing"))
		self.assertTrue(rows)
		# 15 bulk lookups plus Frappe's own meta queries; the old code made
		# about 14 per line (thousands for this order).
		self.assertLess(len(calls), 80, f"{len(calls)} queries for {order.n} lines")

	def _sample_lines(self, n=60):
		return frappe.db.sql(
			"""select soi.parent so, soi.name line, soi.item_code from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and exists (select 1 from `tabDelivery Note Item` dni
				where dni.so_detail = soi.name and dni.docstatus = 1)
			order by soi.modified desc limit %s""", n, as_dict=True)

	def test_bulk_matches_the_per_line_helpers(self):
		lines = self._sample_lines()
		if not lines:
			self.skipTest("no delivered order lines")
		orders = frappe.get_all("Sales Order", filters={"name": ["in", list({l.so for l in lines})]},
			fields=["name", "customer_address"])
		bulk = po_sheet.PoSheetBulk(orders)
		for l in lines:
			self.assertEqual(bulk.dispatch(l.line), po_sheet.get_line_dispatch(l.line), l.line)
			key = lambda r: r.name
			self.assertEqual(
				sorted(((r.name, r.reserved_qty, r.warehouse) for r in bulk.reservations(l.so, l.line))),
				sorted(((r.name, r.reserved_qty, r.warehouse) for r in po_sheet.get_line_reservations(
					l.so, l.line, ["name", "reserved_qty", "warehouse"]))), l.line)

	def test_bulk_batch_ledger_matches_get_sle_by_batch(self):
		rows = frappe.db.sql(
			"""select sed.item_code, sed.batch_no from `tabPending Work Orders` pwo
			join `tabStock Entry Detail` sed on sed.parent = pwo.stock_entry_reference and sed.item_code = pwo.item
			where pwo.docstatus = 1 and ifnull(sed.batch_no, '') != ''
			order by pwo.modified desc limit 40""", as_dict=True)
		if not rows:
			self.skipTest("no Finish Work Order batches")
		bulk = po_sheet.PoSheetBulk([])
		bulk._load_batch_ledger({r.batch_no for r in rows}, {r.item_code for r in rows})
		fields = ("warehouse", "qty_after_transaction", "posting_date", "posting_time", "creation")
		for r in rows:
			old = [tuple(e[f] for f in fields) for e in po_sheet.get_sle_by_batch(r.item_code, r.batch_no)]
			new = [tuple(e[f] for f in fields) for e in bulk.sle_by_batch(r.item_code, r.batch_no)]
			self.assertEqual(new, old, r.batch_no)

	def test_rejected_warehouse_is_read_once_per_run(self):
		names = frappe.get_all("Warehouse", filters={"is_rejected_warehouse": 1}, pluck="name")
		frappe.local.po_sheet_rejected_warehouses = set(names)
		try:
			with patch.object(frappe.db, "get_value") as get_value:
				if names:
					self.assertTrue(po_sheet.is_rejected_warehouse(names[0]))
				self.assertFalse(po_sheet.is_rejected_warehouse("Not A Warehouse"))
			get_value.assert_not_called()
		finally:
			frappe.local.po_sheet_rejected_warehouses = None


class TestReportsRunDirectly(FrappeTestCase):
	"""Demo, 2 Dec 2026: these four reports ran as Prepared Reports on the one
	long-queue worker; queued behind each other they took up to an hour. With
	the bulk lookups a run takes seconds, so they run directly again, and
	Frappe's 15 s automatic switch to Prepared Report is off for them."""

	def test_report_files_run_directly(self):
		import json
		from pathlib import Path

		root = Path(frappe.get_app_path("madhav", "madhav", "report"))
		for name in ("po_sheet", "fg_pending_to_roll", "pending_sales_order_sheet", "so_consolidated_status"):
			d = json.loads((root / name / f"{name}.json").read_text())
			self.assertEqual(d.get("prepared_report"), 0, name)
			self.assertEqual(d.get("disable_prepared_report_automation"), 1, name)

	def test_patch_switches_the_sites_reports_back(self):
		# Report sync keeps a site's own prepared_report value, so a patch sets it.
		from madhav.patches.v1_0 import reports_run_directly

		for name in reports_run_directly.REPORTS:
			frappe.db.set_value("Report", name, "prepared_report", 1, update_modified=False)
		reports_run_directly.execute()
		for name in reports_run_directly.REPORTS:
			self.assertEqual(frappe.db.get_value("Report", name, "prepared_report"), 0, name)
		frappe.db.rollback()


class TestTeamFeedback6Layout(FrappeTestCase):
	"""Team feedback 6 (2 Dec 2026, Reports-Sales_NEW.xlsx): the PO Sheet in the
	approved column order, and FG Pending To Roll as a view of it."""

	def test_columns_follow_the_approved_format(self):
		# Feedback 7 (3 Dec 2026) moved Customer Code, Sales Order No. and Assorted Length in.
		labels = [c["label"] for c in po_sheet.get_columns({})]
		self.assertEqual(labels[:18], [
			"Customer Code", "Customer Name", "Item Code", "Item Name", "Customer PO Date", "Sales Order No.",
			"Customer PO No.", "SO Length (Mtr)", "Assorted Length", "SO Pcs", "SO Qty",
			"Expected Delivery Date", "Rate", "Location",
			"Ready PC", "Ready Qty", "Reserved PC", "Reserved Qty"])
		# Feedback 7, Q5: the QC columns in pieces and qty.
		self.assertEqual(labels[18:32], [
			"QC Accepted PC", "QC Accepted Qty", "QC Rejected PC", "QC Rejected Qty",
			"Under Inspection PC", "Under Inspection Qty",
			"Pending To Ready PC", "Pending To Ready Qty", "Dispatch PCS", "Dispatch Qty",
			"SO Balance PCS", "SO Balance Qty", "RFD PC", "RFD Qty"])
		# Every other field of the old sheet is still there (After MFG, Grade and Section went in feedback 7).
		fields = {c["fieldname"] for c in po_sheet.get_columns({"show_batch_wise": 1})}
		for f in ("customer", "sales_order", "so_warehouse", "assorted_length", "new_length", "batch_no", "warehouse"):
			self.assertIn(f, fields)

	def test_item_name_is_on_every_row(self):
		order = frappe.db.get_value("Sales Order", {"docstatus": 1, "status": ["not in", ["Closed", "Completed"]]})
		rows = po_sheet.get_data(frappe._dict(sales_order=order, type=""))
		self.assertTrue(rows)
		self.assertTrue(all("item_name" in r for r in rows))

	def test_fg_pending_to_roll_view(self):
		from madhav.madhav.report.fg_pending_to_roll import fg_pending_to_roll

		filters = {"view": "FG Pending To Roll", "item_code": [frappe.db.get_value(
			"Sales Order Item", {"docstatus": 1, "is_manufacture": 1}, "item_code")]}
		self.assertEqual(po_sheet.execute(dict(filters))[:2], tuple(fg_pending_to_roll.execute(dict(filters))[:2]))
		cols, rows = po_sheet.execute({"view": "Lines"})[:2]
		self.assertEqual(cols[0]["label"], "Customer Code")

	def test_pending_sales_order_sheet_opens_so_consolidated(self):
		import os

		js = open(os.path.join(frappe.get_app_path("madhav", "madhav", "report", "pending_sales_order_sheet"),
			"pending_sales_order_sheet.js")).read()
		self.assertIn('frappe.set_route("query-report", "SO Consolidated Status"', js)
		self.assertIn('order_status: "Incomplete"', js)


# ----------------------------------------------------------------------------
# Team feedback 7 (3 Dec 2026, tested on demo d0687d6)
# ----------------------------------------------------------------------------


class FakeBulk:
	"""Stands in for PoSheetBulk: one order's lines, Work Orders, Finish rows and reservations."""

	def __init__(self, lines, work_orders=(), pwo=(), rejected_by_se=None, wo_se=None, sre=(), dispatch=None,
			rejected_warehouses=(), pr_items=None, sle=None, transfers=(), hold_transfers=None, given=None,
			qc_warehouses=("QI - T",), returned=None):
		self._lines = lines
		self._returned = returned or {}
		self._wo = list(work_orders)
		self._pwo = list(pwo)
		self._rejected_by_se = rejected_by_se or {}
		self._wo_se = wo_se or {}
		self._sre = list(sre)
		self._dispatch = dispatch or {}
		self.rejected_warehouses = set(rejected_warehouses)
		self._pr = pr_items or {}
		self._sle = sle or {}
		# QC (feedback 7, Q5): Stock Transfer rows of own stock by source,
		# rows that decided QC holds by line, own production given away by line.
		self.qc_warehouses = set(qc_warehouses)
		self._transfers = list(transfers)
		for se, qty in self._rejected_by_se.items():
			self.rejected_warehouses.add("Rejected - FAKE")
			self._transfers.append(frappe._dict(item_code=None, source=se, qty=qty, pieces=0,
				source_warehouse="Finished Goods - T", target_warehouse="Rejected - FAKE"))
		self._hold_transfers = hold_transfers or {}
		self._given = given or {}

	def transfers(self, item, sources):
		return [t for t in self._transfers if t.source in sources and t.item_code in (None, item)]

	def hold_transfers(self, line):
		return self._hold_transfers.get(line, [])

	def held(self, line):
		# Stock held in QC without a reservation (MAD-134): none here.
		return getattr(self, "_held", {}).get(line, [])

	def given_away(self, line):
		return self._given.get(line, [])

	def written_off(self, batch_no):
		return getattr(self, "_written_off", {}).get(batch_no, 0)

	def so_items(self, so):
		return [l for l in self._lines if l.parent == so]

	def work_orders(self, so, item):
		return [w for w in self._wo if w.sales_order == so and w.production_item == item]

	def work_order_line(self, name):
		w = next((w for w in self._wo if w.name == name), None)
		return (w.sales_order, w.sales_order_item) if w else None

	def pwo_rows(self, so, item):
		return [r for r in self._pwo if r.item == item and so in (r.sales_order, r.old_sales_order)]

	def stock_entries(self, wo_names):
		return [se for wo in wo_names for se in self._wo_se.get(wo, [])]

	def rejected_transfer_qty(self, item, se_names):
		return sum(self._rejected_by_se.get(se, 0) for se in se_names)

	def stock_entry_detail(self, se, item):
		return [frappe._dict(batch_no="B-" + se, length=None)]

	def batch_length(self, batch):
		return None

	def sle_by_batch(self, item, batch):
		return self._sle.get(batch, [])

	def pr_items(self, so, line):
		return self._pr.get(line, [])

	def reservations(self, so, line):
		return [r for r in self._sre if r.voucher_detail_no == line]

	def dispatch(self, line):
		return self._dispatch.get(line, (0, 0))

	def dispatch_by_batch(self, line):
		return getattr(self, "_dispatch_by_batch", {}).get(line, {})

	def returned(self, line):
		return self._returned.get(line, (0, 0))

	def grade(self, item):
		return ""

	def city(self, address):
		return ""


SO = frappe._dict(name="SO-FB7", customer="CUST-1", customer_name="Party 1", po_no="PO-1", po_date=None,
	delivery_date=None, customer_address=None, transaction_date=None, status="To Deliver and Bill")


def fb7_line(name, item="FG-1", pieces=0, qty=10.0, manufacture=1, warehouse="Finished Goods - T", **k):
	return frappe._dict(name=name, parent=SO.name, item_code=item, item_name="Item " + item, length_size=12,
		qty=qty, pieces=pieces, rate=50, assorted_length="", is_manufacture=manufacture, warehouse=warehouse,
		stock_reserved_qty=0, **k)


def fb7_pwo(name, item="FG-1", ready_qty=0.0, ready_pieces=0, work_order=None, warehouse="Finished Goods - T"):
	return frappe._dict(name=name, item=item, item_name="Item " + item, sales_order=SO.name, old_sales_order=None,
		variation=0, length_size=12, ready_qty=ready_qty, ready_pieces=ready_pieces, work_order=work_order,
		target_warehouse=warehouse, stock_entry_reference="SE-" + name)


def fb7_sre(line, warehouse, qty, source="Batch Wise Reservation Tool", pieces=0):
	return frappe._dict(voucher_detail_no=line, warehouse=warehouse, reserved_qty=qty, from_voucher_type=source,
		pieces=pieces)


def fb7_rows(bulk, **filters):
	frappe.local.po_sheet_rejected_warehouses = bulk.rejected_warehouses
	try:
		rows = po_sheet._build_rows([SO], frappe._dict(filters), bulk)
	finally:
		frappe.local.po_sheet_rejected_warehouses = None
	for r in rows:
		# As get_data does after building the rows (absent before feedback 7).
		getattr(po_sheet, "settle_by_pieces", lambda r: r)(r)
	return rows


class TestFb7Columns(FrappeTestCase):
	def _fields(self, **filters):
		return [c["fieldname"] for c in po_sheet.get_columns(filters)]

	def test_po2_item_code_shows_only_the_code(self):
		# A Link to Item shows "code: name" when the row has item_name (ERPNext link formatter).
		col = next(c for c in po_sheet.get_columns({}) if c["fieldname"] == "item_code")
		self.assertEqual(col["fieldtype"], "Data")

	def test_po6_po8_after_mfg_grade_section_removed(self):
		for filters in ({}, {"show_batch_wise": 1}):
			fields = self._fields(**filters)
			for f in ("after_mfg", "grade", "section"):
				self.assertNotIn(f, fields)

	def test_rows_keep_grade_and_section_for_fg_pending_to_roll(self):
		rows = fb7_rows(FakeBulk([fb7_line("L1")]))
		self.assertIn("grade", rows[0])
		self.assertIn("section", rows[0])

	def test_po7_column_order(self):
		for filters in ({}, {"show_batch_wise": 1}):
			fields = self._fields(**filters)
			self.assertEqual(fields.index("party_name") - fields.index("customer"), 1)
			self.assertEqual(fields.index("assorted_length") - fields.index("length"), 1)
			self.assertEqual(fields.index("po_no") - fields.index("sales_order"), 1)
		labels = {c["fieldname"]: c["label"] for c in po_sheet.get_columns({})}
		self.assertEqual(labels["customer"], "Customer Code")
		self.assertEqual(labels["sales_order"], "Sales Order No.")


class TestFb7QtyFollowsPieces(FrappeTestCase):
	"""PO 9a / 9b: Pending To Ready Qty and SO Balance Qty did not reach 0 when the pieces did."""

	def test_all_pieces_ready_and_sent(self):
		bulk = FakeBulk([fb7_line("L1", pieces=2, qty=0.291)], pwo=[fb7_pwo("P1", ready_qty=0.29, ready_pieces=2)],
			dispatch={"L1": (2, 0.29)})
		row = fb7_rows(bulk)[0]
		self.assertEqual(row["pending_ready_pc"], 0)
		self.assertEqual(row["pending_ready_weight"], 0)
		self.assertEqual(row["balance_pcs"], 0)
		self.assertEqual(row["balance_weight"], 0)
		self.assertTrue(po_sheet.line_is_complete(row))

	def test_more_weight_sent_than_ordered_with_all_pieces(self):
		bulk = FakeBulk([fb7_line("L1", pieces=16, qty=3.452)], dispatch={"L1": (16, 3.475)})
		self.assertEqual(fb7_rows(bulk)[0]["balance_weight"], 0)

	def test_pieces_still_to_send_keep_their_qty(self):
		bulk = FakeBulk([fb7_line("L1", pieces=53, qty=34.003)], dispatch={"L1": (51, 32.805)})
		row = fb7_rows(bulk)[0]
		self.assertAlmostEqual(row["balance_weight"], 1.198, 6)
		self.assertFalse(po_sheet.line_is_complete(row))
		# Weight over-sent while pieces remain: 0, as in SO Consolidated Status (team feedback 22, MAD-245).
		bulk = FakeBulk([fb7_line("L1", pieces=53, qty=34.003)], dispatch={"L1": (51, 34.5)})
		self.assertEqual(fb7_rows(bulk)[0]["balance_weight"], 0)

	def test_line_without_pieces_keeps_its_qty(self):
		bulk = FakeBulk([fb7_line("L1", pieces=0, qty=5)], pwo=[fb7_pwo("P1", ready_qty=4.99)], dispatch={"L1": (0, 4.99)})
		row = fb7_rows(bulk)[0]
		self.assertAlmostEqual(row["pending_ready_weight"], 0.01, 6)
		self.assertAlmostEqual(row["balance_weight"], 0.01, 6)

	def test_rejected_weight_stays_pending_when_pieces_are_ready(self):
		row = po_sheet.settle_by_pieces({"pcs": 100, "pending_ready_pc": 0, "pending_ready_weight": 3.01,
			"after_clr_rejected": 3, "balance_pcs": 100, "balance_weight": 10})
		self.assertEqual(row["pending_ready_weight"], 3)  # the 0.01 t drift dropped
		row = po_sheet.settle_by_pieces({"pcs": 100, "pending_ready_pc": -20, "pending_ready_weight": 1,
			"after_clr_rejected": 3, "balance_pcs": 100, "balance_weight": 10})
		self.assertEqual(row["pending_ready_weight"], 1)  # never more than the weight still short

	def test_real_order_mu_so26_00307(self):
		# Production copy (2 Dec): FG000911 lines with every piece sent, a few kg left on the qty.
		if not frappe.db.exists("Sales Order", "MU-SO26-00307"):
			self.skipTest("MU-SO26-00307 not on this site")
		rows = po_sheet.get_data(frappe._dict(sales_order="MU-SO26-00307", type=""))
		done = [r for r in rows if r["item_code"] == "FG000911" and r["pcs"] > 0 and r["balance_pcs"] <= 0]
		self.assertTrue(done)
		for r in done:
			self.assertEqual(r["balance_weight"], 0, r.get("sales_order_item"))
		for r in rows:
			if r["pcs"] > 0 and r["pending_ready_pc"] <= 0:
				self.assertLessEqual(r["pending_ready_weight"], r["after_clr_rejected"] + 1e-9)


class TestFb7PendingToReadyAddsRejectedBack(FrappeTestCase):
	def test_over_made_line_counts_only_what_is_short(self):
		# 10 ordered, 12 made, 3 rejected: 9 good, 1 still to make (was 3).
		bulk = FakeBulk([fb7_line("L1", qty=10)], work_orders=[
			frappe._dict(name="WO-1", sales_order=SO.name, production_item="FG-1", sales_order_item="L1")],
			pwo=[fb7_pwo("P1", ready_qty=12, work_order="WO-1")], wo_se={"WO-1": ["SE-1"]}, rejected_by_se={"SE-1": 3})
		row = fb7_rows(bulk)[0]
		self.assertEqual(row["after_clr_rejected"], 3)
		self.assertAlmostEqual(row["pending_ready_weight"], 1, 6)

	def test_short_line_adds_rejected_back(self):
		bulk = FakeBulk([fb7_line("L1", qty=10)], work_orders=[
			frappe._dict(name="WO-1", sales_order=SO.name, production_item="FG-1", sales_order_item="L1")],
			pwo=[fb7_pwo("P1", ready_qty=8, work_order="WO-1")], wo_se={"WO-1": ["SE-1"]}, rejected_by_se={"SE-1": 1})
		self.assertAlmostEqual(fb7_rows(bulk)[0]["pending_ready_weight"], 3, 6)


class TestFb7RejectedPerLine(FrappeTestCase):
	"""PO 12: rejections matched to Work Orders by order + item; MU-SO26-00664 has three FG001451 lines."""

	def _bulk(self):
		lines = [fb7_line("L1"), fb7_line("L2"), fb7_line("L3")]
		wos = [frappe._dict(name=f"WO-{i}", sales_order=SO.name, production_item="FG-1", sales_order_item=f"L{i}")
			for i in (1, 2, 3)]
		return FakeBulk(lines, work_orders=wos, wo_se={f"WO-{i}": [f"SE-{i}"] for i in (1, 2, 3)},
			rejected_by_se={"SE-1": 0.5, "SE-2": 0.256})

	def test_each_line_shows_its_own_rejections(self):
		# Rows come in line order.
		self.assertEqual([r["after_clr_rejected"] for r in fb7_rows(self._bulk())], [0.5, 0.256, 0])

	def test_work_order_without_line_or_of_another_order_still_counts(self):
		soi = fb7_line("L1")
		wos = [frappe._dict(name="WO-A", sales_order=SO.name, production_item="FG-1", sales_order_item=None),
			frappe._dict(name="WO-B", sales_order=SO.name, production_item="FG-1", sales_order_item="L2")]
		pwo = [frappe._dict(work_order="WO-OTHER-ORDER"), frappe._dict(work_order="WO-B")]
		self.assertEqual(po_sheet.line_work_orders(SO.name, soi, wos, pwo, FakeBulk([soi], work_orders=wos)),
			["WO-A", "WO-OTHER-ORDER"])

	def test_real_order_with_one_item_on_several_lines(self):
		# Production copy: an order with the same item on several lines, a Work Order and
		# Manufacture entry per line. Rejected - MUPL is not flagged on demo or production
		# (is_rejected_warehouse = 0), so the test flags it and adds one Stock Transfer to it.
		row = frappe.db.sql(
			"""select wo.sales_order, wo.production_item from `tabWork Order` wo
			join `tabSales Order` so on so.name = wo.sales_order
			where wo.docstatus = 1 and so.docstatus = 1 and so.status not in ('Closed', 'Completed')
				and exists (select 1 from `tabStock Entry` se where se.work_order = wo.name and se.docstatus = 1)
			group by wo.sales_order, wo.production_item having count(distinct wo.sales_order_item) > 1
			order by wo.sales_order desc limit 1""", as_dict=True)
		if not row or not frappe.db.exists("Warehouse", "Rejected - MUPL"):
			self.skipTest("no order with one item on several lines")
		so, item = row[0].sales_order, row[0].production_item
		wo = frappe.db.sql(
			"""select wo.name, wo.sales_order_item, se.name se from `tabWork Order` wo
			join `tabStock Entry` se on se.work_order = wo.name and se.docstatus = 1
			where wo.sales_order = %s and wo.production_item = %s and wo.docstatus = 1
			order by wo.creation limit 1""", (so, item), as_dict=True)[0]
		frappe.db.set_value("Warehouse", "Rejected - MUPL", "is_rejected_warehouse", 1)
		st = frappe.get_doc({"doctype": "Stock Transfer", "name": "ST-FB7-TEST", "docstatus": 1,
			"company": frappe.db.get_value("Sales Order", so, "company"), "target_warehouse": "Rejected - MUPL"})
		st.db_insert()
		frappe.get_doc({"doctype": "Stock Transfer Item", "name": "STI-FB7-TEST", "parent": st.name,
			"parenttype": "Stock Transfer", "parentfield": "items", "idx": 1, "docstatus": 1, "item_code": item,
			"qty": 0.321, "source_document_type": "Stock Entry", "source_document_name": wo.se}).db_insert()
		try:
			rows = po_sheet.get_data(frappe._dict(sales_order=so, type="Manufacturing", item_code=[item]))
			self.assertGreater(len(rows), 1)
			# One line has the rejection, the others none (each showed 0.321 before).
			self.assertEqual(sorted(round(r["after_clr_rejected"], 6) for r in rows),
				[0] * (len(rows) - 1) + [0.321])
			for r in rows:
				self.assertAlmostEqual(r["after_clr_rejected"], 0.321 if r.get("sales_order_item") == wo.sales_order_item
					else 0, 6)
		finally:
			frappe.db.rollback()


class TestFb7ClearanceEveryWarehouse(FrappeTestCase):
	"""PO 5 (part 1): Clearance counted only the line's own warehouse."""

	def test_manufacturing_line(self):
		bulk = FakeBulk([fb7_line("L1")], sre=[fb7_sre("L1", "Finished Goods - T", 80.091),
			fb7_sre("L1", "For Mill (EXTRA) - T", 39.12)])
		self.assertAlmostEqual(fb7_rows(bulk)[0]["clearence"], 119.211, 6)

	def test_reservation_in_a_rejected_warehouse_does_not_count(self):
		bulk = FakeBulk([fb7_line("L1")], sre=[fb7_sre("L1", "Finished Goods - T", 2),
			fb7_sre("L1", "Rejected - T", 1)], rejected_warehouses=["Rejected - T"])
		self.assertEqual(fb7_rows(bulk)[0]["clearence"], 2)

	def test_trading_line(self):
		# Feedback 7, Q5: a line without QC accepts what was bought (10) and
		# what the tool reserved for it in any warehouse (5); nothing waits.
		pr = frappe._dict(name="PR-1", qty=10, pieces=0, batch_no="", warehouse="Trading - T", average_length=None)
		bulk = FakeBulk([fb7_line("L1", manufacture=0, warehouse="Trading - T")], pr_items={"L1": [pr]},
			sre=[fb7_sre("L1", "Trading - T", 2), fb7_sre("L1", "For Mill (EXTRA) - T", 3)])
		row = fb7_rows(bulk, type="")[0]
		self.assertEqual(row["reserved_weight"], 5)
		self.assertEqual(row["clearence"], 15)
		self.assertEqual(row["pending_clr"], 0)

	def test_batch_wise_row(self):
		sle = {"B-SE-P1": [frappe._dict(warehouse="Finished Goods - T", qty_after_transaction=100,
			posting_date=None, posting_time=None, creation=None)]}
		bulk = FakeBulk([fb7_line("L1", qty=150)], pwo=[fb7_pwo("P1", ready_qty=100)], sle=sle,
			sre=[fb7_sre("L1", "Finished Goods - T", 80.091), fb7_sre("L1", "For Mill (EXTRA) - T", 39.12)])
		row = fb7_rows(bulk, show_batch_wise=1)[0]
		# Feedback 7, Q5: the batch row's 100 made plus the line's reservations
		# (on its first row), all accepted on a line without QC.
		self.assertAlmostEqual(row["reserved_weight"], 119.211, 6)
		self.assertAlmostEqual(row["clearence"], 219.211, 6)
		self.assertEqual(row["pending_clr"], 0)

	def test_take_reserved_prefers_the_batch_warehouse(self):
		remaining = {"A": 5, "B": 5, "C": 5}
		self.assertEqual(po_sheet.take_reserved(remaining, ["B"], 7), 7)
		self.assertEqual(remaining, {"A": 3, "B": 0, "C": 5})

	def test_real_line_mu_so26_00322(self):
		# Written on MU-SO26-00322 (80.091 reserved from its own production in
		# Finished Goods, 39.12 by the tool in Finished Goods RD). Its own
		# reservations were cancelled by 16 Dec, so a line of the same shape is
		# picked at run time: an open order line reserved both by the tool /
		# Party Transfer / Stock Upload and by its own production, the only line
		# of its item and length in the order.
		tool_types = ("Batch Wise Reservation Tool", "Party Transfer", "Stock Upload")
		found = frappe.db.sql(
			"""select sre.voucher_no so, sre.voucher_detail_no line
			from `tabStock Reservation Entry` sre
			join `tabSales Order` so on so.name = sre.voucher_no
			join `tabSales Order Item` soi on soi.name = sre.voucher_detail_no
			where sre.voucher_type = 'Sales Order' and sre.docstatus = 1 and so.docstatus = 1
				and so.status not in ('Closed', 'Completed')
				and not exists (select 1 from `tabSales Order Item` o where o.parent = soi.parent
					and o.name != soi.name and o.item_code = soi.item_code
					and ifnull(o.length_size, '') = ifnull(soi.length_size, ''))
			group by sre.voucher_no, sre.voucher_detail_no
			having sum(if(sre.from_voucher_type in %(t)s, sre.reserved_qty, 0)) > 0
				and sum(if(ifnull(sre.from_voucher_type, '') not in %(t)s, sre.reserved_qty, 0)) > 0
			order by sum(if(ifnull(sre.from_voucher_type, '') not in %(t)s, sre.reserved_qty, 0)) desc
			limit 1""",
			{"t": tool_types}, as_dict=True,
		)
		if not found:
			self.skipTest("no open order line reserved both by the tool and by its own production")
		so, line = found[0].so, found[0].line
		rows = po_sheet.get_data(frappe._dict(sales_order=so, type=""))
		item, length = frappe.db.get_value("Sales Order Item", line, ["item_code", "length_size"])
		same = [r for r in rows if r["item_code"] == item and r["length"] == length]
		self.assertEqual(len(same), 1)  # the only line of this item and length
		row = same[0]
		# Feedback 7, Q5: Reserved is the tool / Party Transfer part; the rest
		# is the line's own production, in Ready.
		sres = po_sheet.get_line_reservations(so, line, ["reserved_qty", "from_voucher_type"])
		tool = sum(r.reserved_qty for r in sres if r.from_voucher_type in tool_types)
		self.assertGreater(tool, 0)
		self.assertGreater(sum(r.reserved_qty for r in sres), tool)  # its own production is reserved too
		self.assertAlmostEqual(row["reserved_weight"], tool, 6)
		self.assertAlmostEqual(row["clearence"], row["ready_weight"] + tool - row["after_clr_rejected"], 6)


class TestFb7OrderStatusByWholeOrder(FrappeTestCase):
	"""PO 11: Complete / Incomplete was judged per line; MU-SO26-00526 showed under both."""

	def test_filter_judges_the_whole_order(self):
		rows = [frappe._dict(sales_order="A", so_status="To Deliver", balance_pcs=0, balance_weight=0),
			frappe._dict(sales_order="A", so_status="To Deliver", balance_pcs=2, balance_weight=1),
			frappe._dict(sales_order="B", so_status="To Deliver", balance_pcs=0, balance_weight=0)]
		self.assertEqual([r.sales_order for r in po_sheet.filter_by_order_status(rows, "Complete")], ["B"])
		self.assertEqual([r.sales_order for r in po_sheet.filter_by_order_status(rows, "Incomplete")], ["A", "A"])

	def test_real_order_mu_so26_00526(self):
		# One FG001375 line fully sent, the other 51 of 53 pieces.
		if not frappe.db.exists("Sales Order", "MU-SO26-00526"):
			self.skipTest("MU-SO26-00526 not on this site")
		# The team closed it on 8 Dec 2026, and every line of a Closed order is
		# Complete. Judged here as when it was open (rolled back).
		self.addCleanup(frappe.db.rollback)
		frappe.db.set_value("Sales Order", "MU-SO26-00526", "status", "To Deliver and Bill", update_modified=False)
		f = dict(sales_order="MU-SO26-00526", type="")
		lines = po_sheet.get_data(frappe._dict(f))
		self.assertEqual(sorted(po_sheet.line_is_complete(r) for r in lines), [False, True])
		self.assertEqual(po_sheet.get_data(frappe._dict(f, order_status="Complete")), [])
		self.assertEqual(len(po_sheet.get_data(frappe._dict(f, order_status="Incomplete"))),
			len(po_sheet.get_data(frappe._dict(f))))

	def test_lines_hidden_by_an_item_filter_still_count(self):
		# An order with a complete line of one item and an unfinished line of another.
		row = frappe.db.sql(
			"""select so.name, a.item_code from `tabSales Order` so
			join `tabSales Order Item` a on a.parent = so.name and a.pieces > 0
				and (select ifnull(sum(pieces), 0) from `tabDelivery Note Item` d
					where d.so_detail = a.name and d.docstatus = 1) >= a.pieces
			join `tabSales Order Item` b on b.parent = so.name and b.item_code != a.item_code and b.pieces > 0
				and (select ifnull(sum(pieces), 0) from `tabDelivery Note Item` d
					where d.so_detail = b.name and d.docstatus = 1) < b.pieces
			where so.docstatus = 1 and so.status not in ('Closed', 'Completed')
				and not exists (select 1 from `tabSales Order Item` c where c.parent = so.name
					and c.item_code = a.item_code and c.name != a.name)
			limit 1""", as_dict=True)
		if not row:
			self.skipTest("no such order")
		so, item = row[0].name, row[0].item_code
		f = dict(sales_order=so, type="", item_code=[item])
		shown = po_sheet.get_data(frappe._dict(f))
		self.assertTrue(shown and all(po_sheet.line_is_complete(r) for r in shown))
		self.assertEqual(po_sheet.get_data(frappe._dict(f, order_status="Complete")), [])
		self.assertEqual(len(po_sheet.get_data(frappe._dict(f, order_status="Incomplete"))), len(shown))
		# Same answer from the Type filter path, which reads the hidden lines from the run.
		self.assertEqual(po_sheet.complete_orders_of(
			frappe.get_all("Sales Order", filters={"name": so}, fields=["name", "status"]),
			po_sheet.PoSheetBulk(frappe.get_all("Sales Order", filters={"name": so},
				fields=["name", "customer_address"])), None), set())


class TestFb7TotalRow(FrappeTestCase):
	"""PO 10: the PO Sheet had no Total row (add_total_row 0 since July)."""

	def test_report_has_a_total_row(self):
		import json
		from pathlib import Path

		d = json.loads((Path(frappe.get_app_path("madhav", "madhav", "report", "po_sheet")) / "po_sheet.json").read_text())
		self.assertEqual(d["add_total_row"], 1)

	def test_patch_sets_the_sites_report(self):
		from madhav.patches.v1_0 import po_sheet_total_row

		frappe.db.set_value("Report", "PO Sheet", "add_total_row", 0, update_modified=False)
		po_sheet_total_row.execute()
		self.assertEqual(frappe.db.get_value("Report", "PO Sheet", "add_total_row"), 1)
		frappe.db.rollback()

	def test_rate_left_out_of_the_total(self):
		col = next(c for c in po_sheet.get_columns({}) if c["fieldname"] == "rate")
		self.assertTrue(col.get("disable_total"))

	def test_fg_pending_to_roll_view_skips_the_report_total(self):
		result = po_sheet.execute({"view": "FG Pending To Roll", "item_code": ["NO-SUCH-ITEM"]})
		self.assertEqual(len(result), 6)
		self.assertTrue(result[5])
		self.assertEqual(len(po_sheet.execute({"view": "Lines", "sales_order": "NO-SUCH-ORDER"})), 2)

	def test_batch_rows_carry_their_order_line(self):
		# The Total counts a line's order figures once over its batch rows (po_sheet.js).
		bulk = FakeBulk([fb7_line("L1", qty=150)], pwo=[fb7_pwo("P1", ready_qty=100), fb7_pwo("P2", ready_qty=40)])
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r.get("sales_order_item") for r in rows], ["L1", "L1"])

	def test_total_hook_in_the_report_script(self):
		import os

		js = open(os.path.join(frappe.get_app_path("madhav", "madhav", "report", "po_sheet"), "po_sheet.js")).read()
		self.assertIn("get_datatable_options", js)
		self.assertIn("columnTotal", js)
		# Team feedback 13 (MAD-201): a line's own figures are on its first batch
		# row only, so the Total adds every row; lengths and rates get none.
		self.assertIn("MADHAV_PO_SHEET_NO_TOTAL_FIELDS", js)


class TestRfdFollowsPieces(FrappeTestCase):
	"""RFD Qty is 0 when no pieces are ready to dispatch (browser check, 3 Dec 2026:
	MU-SO26-00526 showed RFD 0 PC with -0.025 t and 0.12 t)."""

	def test_no_rfd_pieces_no_rfd_qty(self):
		for rfd_pc, rfd in ((0, -0.025), (0, 0.12), (-2, -1.5)):
			row = po_sheet.settle_by_pieces({"pcs": 53, "rfd_pc": rfd_pc, "rfd": rfd})
			self.assertEqual(row["rfd"], 0, (rfd_pc, rfd))

	def test_rfd_pieces_keep_their_qty(self):
		row = po_sheet.settle_by_pieces({"pcs": 53, "rfd_pc": 3, "rfd": 1.9})
		self.assertEqual(row["rfd"], 1.9)

	def test_line_without_pieces_keeps_qty(self):
		row = po_sheet.settle_by_pieces({"pcs": 0, "rfd_pc": 0, "rfd": 0.4})
		self.assertEqual(row["rfd"], 0.4)
