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
		labels = [c["label"] for c in po_sheet.get_columns({})]
		self.assertEqual(labels[:16], [
			"Customer Name", "Item Code", "Item Name", "Customer PO Date", "Customer PO No.",
			"SO Length (Mtr)", "SO Pcs", "SO Qty", "Expected Delivery Date", "Rate", "Location",
			"Ready PC", "Ready Qty", "Clearance", "Pending CLR", "After CLR (Rejected)"])
		self.assertEqual(labels[16:23], [
			"Pending To Ready PC", "Pending To Ready Qty", "Dispatch PCS", "Dispatch Qty",
			"SO Balance PCS", "SO Balance Qty", "RFD Qty"])
		# Nothing dropped: every field of the old sheet is still there.
		fields = {c["fieldname"] for c in po_sheet.get_columns({"show_batch_wise": 1})}
		for f in ("customer", "sales_order", "grade", "section", "so_warehouse", "assorted_length",
				"after_mfg", "new_length", "batch_no", "warehouse"):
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
		self.assertEqual(po_sheet.execute(dict(filters)), fg_pending_to_roll.execute(dict(filters)))
		cols, rows = po_sheet.execute({"view": "Lines"})[:2]
		self.assertEqual(cols[0]["label"], "Customer Name")

	def test_pending_sales_order_sheet_opens_so_consolidated(self):
		import os

		js = open(os.path.join(frappe.get_app_path("madhav", "madhav", "report", "pending_sales_order_sheet"),
			"pending_sales_order_sheet.js")).read()
		self.assertIn('frappe.set_route("query-report", "SO Consolidated Status"', js)
		self.assertIn('order_status: "Incomplete"', js)
