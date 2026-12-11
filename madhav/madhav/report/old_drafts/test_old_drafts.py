# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

"""Audit 12 Dec 2026, gap 8: the Old Drafts report. On the 12 Dec copy of live, drafts older
than 7 days: Delivery Note 67, Sales Invoice 39, Stock Entry 72, Batch Wise Reservation Tool 84,
Payment Entry 41, Stock Transfer 66, Finish Work Order 0. Read-only; every test rolls back."""

import json
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from madhav.madhav.report.old_drafts import old_drafts


def _sql_count(doctype, days):
	return frappe.db.sql(
		f"select count(*) from `tab{doctype}` where docstatus = 0 and creation < %s",
		add_days(now_datetime(), -days),
	)[0][0]


class TestOldDrafts(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	def run_report(self, **filters):
		columns, data = old_drafts.execute(filters)
		return columns, data

	def test_counts_match_the_database_for_every_doctype(self):
		_, data = self.run_report()
		for doctype in old_drafts.DOCTYPES:
			with self.subTest(doctype=doctype):
				self.assertEqual(sum(1 for r in data if r.doctype == doctype), _sql_count(doctype, 7))
		self.assertTrue(data, "no old drafts on this copy")

	def test_columns_and_link(self):
		columns, data = self.run_report()
		self.assertEqual(
			[c["fieldname"] for c in columns], ["doctype", "name", "owner", "creation", "modified", "days_old"]
		)
		name_col = columns[1]
		self.assertEqual((name_col["fieldtype"], name_col["options"]), ("Dynamic Link", "doctype"))
		row = data[0]
		self.assertEqual(frappe.db.get_value(row.doctype, row.name, "docstatus"), 0)
		self.assertEqual(frappe.db.get_value(row.doctype, row.name, "owner"), row.owner)
		self.assertGreaterEqual(row.days_old, 7)
		self.assertEqual(data, sorted(data, key=lambda r: (-r.days_old, r.doctype, r.name)))  # oldest first

	def test_days_filter(self):
		_, data = self.run_report(days=30)
		self.assertTrue(all(r.days_old >= 30 for r in data))
		self.assertEqual(len(data), sum(_sql_count(dt, 30) for dt in old_drafts.DOCTYPES))
		_, default = self.run_report(days="")
		self.assertEqual(len(default), sum(_sql_count(dt, 7) for dt in old_drafts.DOCTYPES))

	def test_document_type_and_owner_filters(self):
		_, data = self.run_report(document_type="Stock Transfer")
		self.assertEqual({r.doctype for r in data}, {"Stock Transfer"} if data else set())
		_, all_rows = self.run_report()
		owner = all_rows[0].owner
		_, mine = self.run_report(owner=owner)
		self.assertEqual(mine, [r for r in all_rows if r.owner == owner])

	def test_a_new_draft_is_not_listed_and_an_old_one_is(self):
		name = frappe.db.get_value("Stock Transfer", {"docstatus": 0}, "name", order_by="creation desc")
		if not name:
			self.skipTest("no Stock Transfer draft")
		frappe.db.set_value("Stock Transfer", name, "creation", now_datetime(), update_modified=False)
		_, data = self.run_report(document_type="Stock Transfer")
		self.assertNotIn(name, [r.name for r in data])
		frappe.db.set_value("Stock Transfer", name, "creation", add_days(now_datetime(), -8), update_modified=False)
		_, data = self.run_report(document_type="Stock Transfer")
		self.assertIn(name, [r.name for r in data])
		self.assertEqual(next(r.days_old for r in data if r.name == name), 8)

	def test_submitted_and_cancelled_are_never_listed(self):
		_, data = self.run_report(days=0)
		for r in data[:200]:
			self.assertEqual(frappe.db.get_value(r.doctype, r.name, "docstatus"), 0)

	def test_doctypes_the_user_may_not_read_are_left_out(self):
		real = frappe.has_permission

		def no_payment_entry(doctype, *args, **kwargs):
			return False if doctype == "Payment Entry" else real(doctype, *args, **kwargs)

		with patch.object(old_drafts.frappe, "has_permission", side_effect=no_payment_entry):
			_, data = self.run_report()
		self.assertNotIn("Payment Entry", {r.doctype for r in data})

	def test_report_definition(self):
		path = os.path.join(os.path.dirname(old_drafts.__file__), "old_drafts.json")
		with open(path) as f:
			report = json.load(f)
		self.assertEqual((report["name"], report["report_type"], report["module"]), ("Old Drafts", "Script Report", "Madhav"))
		self.assertIn("Stock User", [r["role"] for r in report["roles"]])
