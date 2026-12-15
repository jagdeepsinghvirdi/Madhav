# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

"""Feedback 14: the Billing Readiness report. Each check is shown with minimal documents
written straight to the database (no validation, nothing posted) next to the real data, and
every test rolls back."""

import json
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, today

from madhav.madhav.report.billing_readiness import billing_readiness as br

COMPANY = br.DN_FIRST_COMPANY
FG_WH = "Finished Goods RD - MUPL"
SCRAP_WH = "Scrap U1 - MUPL"
SCRAP_WH2 = "Scrap U3 - MUPL"


def _name(prefix):
	return f"_BR-{prefix}-{frappe.generate_hash(length=8)}"


def make_item(group="FINISH GOODS", stock=1):
	name = _name("ITEM")
	frappe.get_doc(
		doctype="Item", name=name, item_code=name, item_name=name, item_group=group,
		stock_uom="Tonne", is_stock_item=stock,
	).db_insert()
	return name


def make_bin(item, warehouse, qty):
	frappe.get_doc(
		doctype="Bin", name=_name("BIN"), item_code=item, warehouse=warehouse, actual_qty=qty, stock_uom="Tonne"
	).db_insert()


def make_si(rows, docstatus=1, posting_date=None, update_stock=0, set_posting_time=1, is_return=0):
	"""rows: (item, warehouse, qty, delivery_note)."""
	si = frappe.get_doc(
		doctype="Sales Invoice", name=_name("SI"), company=COMPANY, customer_name="BR Test",
		posting_date=posting_date or today(), docstatus=docstatus, update_stock=update_stock,
		set_posting_time=set_posting_time, is_return=is_return, is_opening="No",
	)
	si.db_insert()
	for idx, (item, warehouse, qty, dn) in enumerate(rows, 1):
		frappe.get_doc(
			doctype="Sales Invoice Item", name=_name("SII"), parent=si.name, parenttype="Sales Invoice",
			parentfield="items", idx=idx, item_code=item, item_name=item, warehouse=warehouse, qty=qty,
			stock_qty=qty, stock_uom="Tonne", delivery_note=dn, dn_detail=_name("DND") if dn else None,
			docstatus=docstatus,
		).db_insert()
	return si.name


def make_dn(docstatus=0, per_billed=0, status="Draft", is_return=0):
	dn = frappe.get_doc(
		doctype="Delivery Note", name=_name("DN"), company=COMPANY, customer_name="BR Test",
		posting_date=today(), docstatus=docstatus, per_billed=per_billed, status=status,
		is_return=is_return, total_qty=12.5, set_warehouse=FG_WH,
	)
	dn.db_insert()
	return dn.name


class TestBillingReadiness(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def run_report(self, **filters):
		columns, data, _message, _chart, summary = br.execute(filters)
		return columns, data, summary

	def rows(self, check, **filters):
		return [r for r in self.run_report(**filters)[1] if r.check == check]

	def test_runs_with_default_filters(self):
		columns, data, summary = self.run_report()
		self.assertEqual(
			[c["fieldname"] for c in columns],
			["check", "doctype", "document", "item_code", "item_name", "warehouse", "qty", "note"],
		)
		self.assertEqual([s["label"] for s in summary], list(br.CHECKS))
		for s in summary:
			rows = [r for r in data if r.check == s["label"]]
			expected = sum(1 for r in rows if r.needs_count) if s["label"] == br.SCRAP_STOCK else len(rows)
			self.assertEqual(s["value"], expected, s["label"])
		drafts = frappe.db.count("Delivery Note", {"docstatus": 0, "company": COMPANY})
		self.assertEqual(sum(1 for r in data if r.check == br.DRAFT_DN), drafts)

	def test_default_start_date(self):
		with patch.object(br, "delivery_note_first_from", return_value=getdate("2026-12-21")):
			self.assertEqual(br.default_start_date(), "2026-12-21")
		with patch.object(br, "delivery_note_first_from", return_value=None):
			self.assertEqual(br.default_start_date(), str(getdate(today())))

	def test_1_draft_delivery_notes(self):
		draft, submitted = make_dn(0), make_dn(1, status="To Bill")
		names = [r.document for r in self.rows(br.DRAFT_DN)]
		self.assertIn(draft, names)
		self.assertNotIn(submitted, names)
		self.assertFalse(self.rows(br.DRAFT_DN, company="_No Such Company"))

	def test_2_unbilled_delivery_notes(self):
		half = make_dn(1, 50, "Partially Billed")
		to_bill = make_dn(1, 0, "To Bill")
		billed = make_dn(1, 100, "Completed")
		closed = make_dn(1, 0, "Closed")
		returned = make_dn(1, 0, "Return", is_return=1)
		draft = make_dn(0)
		rows = {r.document: r for r in self.rows(br.UNBILLED_DN)}
		self.assertIn(half, rows)
		self.assertIn(to_bill, rows)
		self.assertEqual(rows[half].qty, 12.5)
		self.assertIn("billed 50.0%", rows[half].note)
		for name in (billed, closed, returned, draft):
			self.assertNotIn(name, rows)

	def test_3_sold_without_delivery_note(self):
		empty, stocked, with_dn, upd, old = (make_item() for _ in range(5))
		nonstock = make_item(stock=0)
		trading = make_item("TRADING")
		trading_empty = make_item("TRADING")
		make_bin(empty, FG_WH, 0)
		make_bin(stocked, FG_WH, 5)
		make_bin(trading, FG_WH, 3.25)
		make_si([(empty, FG_WH, 2, None), (stocked, FG_WH, 2, None), (with_dn, FG_WH, 2, "X"),
				(nonstock, FG_WH, 2, None), (trading, FG_WH, 7, None), (trading_empty, None, 1, None)])
		make_si([(empty, FG_WH, 3, None)])
		make_si([(upd, FG_WH, 2, None)], update_stock=1)
		make_si([(old, FG_WH, 2, None)], posting_date=add_days(today(), -40))
		make_si([(empty, FG_WH, 9, None)], docstatus=0)  # draft: not sold
		make_si([(empty, FG_WH, 9, None)], is_return=1)

		no_stock = {r.item_code: r for r in self.rows(br.NO_STOCK)}
		self.assertIn(empty, no_stock)
		self.assertEqual((no_stock[empty].warehouse, no_stock[empty].qty), (FG_WH, 0))
		self.assertIn("Sold 5.0 on 2 invoice(s)", no_stock[empty].note)
		for item in (stocked, with_dn, upd, old, nonstock, trading):
			self.assertNotIn(item, no_stock)
		self.assertIn(old, [r.item_code for r in self.rows(br.NO_STOCK, look_back_days=60)])

		trading_rows = {r.item_code: r for r in self.rows(br.TRADING_SOLD)}
		self.assertEqual(trading_rows[trading].qty, 3.25)
		self.assertNotIn("no stock", trading_rows[trading].note)
		self.assertIsNone(trading_rows[trading_empty].warehouse)
		self.assertIn("no stock to deliver from", trading_rows[trading_empty].note)

	def test_4_scrap_stock(self):
		scrap = make_item("BY PRODUCT")
		unsold = make_item("SCRAP")
		make_bin(scrap, SCRAP_WH, 0)
		make_bin(scrap, SCRAP_WH2, 4)
		make_bin(unsold, SCRAP_WH, 0)
		make_si([(scrap, SCRAP_WH, 6, None)], update_stock=1)
		make_si([(scrap, SCRAP_WH, 1, None), (scrap, None, 2, None)])  # no Update Stock: still check 4 only

		_, data, summary = self.run_report()
		rows = {r.warehouse: r for r in data if r.check == br.SCRAP_STOCK and r.item_code == scrap}
		self.assertEqual(set(rows), {SCRAP_WH, SCRAP_WH2, None})
		self.assertTrue(rows[SCRAP_WH].needs_count)
		self.assertIn("needs a physical count", rows[SCRAP_WH].note)
		self.assertIn("Sold 7.0 on 2 invoice(s)", rows[SCRAP_WH].note)
		self.assertFalse(rows[SCRAP_WH2].needs_count)
		self.assertEqual(rows[None].qty, 4)  # rows without warehouse: stock in all warehouses
		self.assertNotIn(unsold, [r.item_code for r in data])
		self.assertNotIn(scrap, [r.item_code for r in data if r.check in (br.NO_STOCK, br.TRADING_SOLD)])
		flagged = sum(1 for r in data if r.check == br.SCRAP_STOCK and r.needs_count)
		self.assertEqual(next(s["value"] for s in summary if s["label"] == br.SCRAP_STOCK), flagged)

	def test_5_draft_invoices_refused(self):
		fg, nonstock = make_item(), make_item(stock=0)
		start = add_days(today(), 5)
		on_start = make_si([(fg, FG_WH, 2, None), (fg, FG_WH, 1, "DN-1"), (nonstock, FG_WH, 1, None)],
						docstatus=0, posting_date=start)
		before_fixed = make_si([(fg, FG_WH, 2, None)], docstatus=0, posting_date=today())
		before_floating = make_si([(fg, FG_WH, 2, None)], docstatus=0, posting_date=today(), set_posting_time=0)
		scrap_style = make_si([(fg, FG_WH, 2, None)], docstatus=0, posting_date=start, update_stock=1)
		submitted = make_si([(fg, FG_WH, 2, None)], posting_date=start)

		rows = self.rows(br.DRAFT_SI, start_date=start)
		found = [(r.document, r.item_code, r.qty) for r in rows if r.item_code in (fg, nonstock)]
		self.assertIn((on_start, fg, 2), found)
		self.assertIn((before_floating, fg, 2), found)  # takes the submit date
		self.assertEqual(sum(1 for d in found if d[0] == on_start), 1)  # DN row and non-stock row left out
		for name in (before_fixed, scrap_style, submitted):
			self.assertNotIn(name, [d[0] for d in found])
		self.assertIn(before_fixed, [r.document for r in self.rows(br.DRAFT_SI, start_date=today())])

	def test_report_definition(self):
		path = os.path.join(os.path.dirname(br.__file__), "billing_readiness.json")
		with open(path) as f:
			report = json.load(f)
		self.assertEqual(
			(report["name"], report["report_type"], report["module"], report["ref_doctype"]),
			("Billing Readiness", "Script Report", "Madhav", "Sales Invoice"),
		)
		self.assertIn("Accounts User", [r["role"] for r in report["roles"]])
