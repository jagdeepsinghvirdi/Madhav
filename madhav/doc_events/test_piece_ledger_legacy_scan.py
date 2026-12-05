"""The legacy blank-batch piece-row check is indexed and gives the same answer
as before (Stock Upload full-size test, 2 Dec 2026: the check scanned every
blank-batch piece row for each new batch, 21 % of a full Submit). Real data."""

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import stock_ledger_entry as sle_events

OLD_QUERY = """SELECT 1 FROM `tabPiece Stock Ledger Entry` psle WHERE psle.docstatus = 1 AND psle.is_cancelled = 0
	AND IFNULL(psle.batch_no, '') = '' AND psle.serial_and_batch_bundle IS NOT NULL
	AND EXISTS (SELECT 1 FROM `tabSerial and Batch Entry` sbe WHERE sbe.parent = psle.serial_and_batch_bundle AND sbe.batch_no = %s)
	AND (SELECT COUNT(DISTINCT sbe2.batch_no) FROM `tabSerial and Batch Entry` sbe2
		WHERE sbe2.parent = psle.serial_and_batch_bundle AND IFNULL(sbe2.batch_no, '') != '') = 1 LIMIT 1"""


class TestLegacyScan(FrappeTestCase):
	def setUp(self):
		frappe.flags.pop("_madhav_legacy_null_batch_psle", None)

	def test_piece_ledger_lookup_columns_are_indexed(self):
		import json
		import os

		from madhav.madhav.doctype import piece_stock_ledger_entry as pkg

		path = os.path.join(os.path.dirname(pkg.__file__), "piece_stock_ledger_entry.json")
		fields = {f["fieldname"]: f for f in json.load(open(path))["fields"]}
		for field in ("batch_no", "serial_and_batch_bundle", "voucher_no"):
			self.assertTrue(fields[field].get("search_index"), field)

	def test_same_answer_as_the_old_query(self):
		legacy = frappe.db.sql(
			"""select distinct sbe.batch_no from `tabPiece Stock Ledger Entry` psle
			join `tabSerial and Batch Entry` sbe on sbe.parent = psle.serial_and_batch_bundle
			where ifnull(psle.batch_no, '') = '' and psle.is_cancelled = 0 limit 100""", pluck=True)
		others = frappe.db.sql("select name from tabBatch order by creation desc limit 100", pluck=True)
		sample = list(dict.fromkeys(legacy + others))
		self.assertTrue(legacy, "no legacy blank-batch piece rows on this site")
		for b in sample:
			self.assertEqual(sle_events._has_legacy_null_batch_psle(b), bool(frappe.db.sql(OLD_QUERY, b)), b)
		self.assertFalse(sle_events._has_legacy_null_batch_psle(None))
