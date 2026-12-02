# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Stock Upload (team requirement, 30 Nov 2026). Scenario checks on real data:
tools/stock_upload_check.py in the project notes."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.doctype.stock_upload import stock_upload as su

TEAM_SHEET = [
	["Name - Stock Report-Sales", None, None],
	["CUSTOMER ID", "CUSTOMER NAME", "CUSTOMER PO NUMBER", "SALE ORDER ID", "ITEM CODE", "ITEM NAME", "LENGTH",
		"Assorted Length", "PCS ", "QUANTITY/MT", "WARE HOUSE", "Section Weight", "Rate"],
	["STP00012", "Action Construction", 12345, "MU-SO26-00600", "FG002699", "A 90X90X10", 6.75, None, 110, 10,
		"Finished Goods RD - MUPL", "12.1", 56000],
	[None, None, None, None, None, None, None, None, None, None],
	[None, None, None, None, None, None, None, "TOTAL", 110, 10],
	["", "", "", "", "FG003792", "MC 200X75", "", "F/L", "61", "15", "Quality Inspection RD - MUPL", "", "52000"],
]


class TestParseRows(FrappeTestCase):
	def test_reads_the_team_stock_report_headings(self):
		rows = su.parse_rows(TEAM_SHEET)
		self.assertEqual(len(rows), 2)  # title, blank and TOTAL rows skipped
		a, b = rows
		self.assertEqual((a["customer"], a["po_no"], a["sales_order"], a["item_code"]),
			("STP00012", "12345", "MU-SO26-00600", "FG002699"))
		self.assertEqual((a["length"], a["pieces"], a["qty"], a["warehouse"], a["section_weight"], a["rate"]),
			(6.75, 110, 10.0, "Finished Goods RD - MUPL", 12.1, 56000.0))
		self.assertEqual((b.get("sales_order"), b["assorted_length"], b["pieces"], b["qty"], b["length"]),
			(None, "F/L", 61, 15.0, 0.0))

	def test_our_own_report_headings_work_too(self):
		rows = su.parse_rows([["Sales Order", "Item Code", "Pcs", "Quantity (MT)", "Warehouse"],
			["SO-1", "FG1", 4, 1.5, "FG"]])
		self.assertEqual((rows[0]["sales_order"], rows[0]["qty"], rows[0]["pieces"]), ("SO-1", 1.5, 4))

	def test_file_without_headings_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			su.parse_rows([["a", "b"], [1, 2]])


class TestWholeBars(FrappeTestCase):
	def test_only_whole_bars_are_reserved(self):
		# 40 bars, 10 t: 0.25 t a bar. 7.6 t fits 30 bars = 7.5 t.
		self.assertEqual(su.whole_bars(10, 40, 7.6), (7.5, 30))

	def test_all_fits_or_nothing_fits(self):
		self.assertEqual(su.whole_bars(10, 40, 12), (10, 40))
		self.assertEqual(su.whole_bars(10, 40, 0), (0, 0))
		self.assertEqual(su.whole_bars(10, 40, 0.2), (0.0, 0))  # less than one bar

	def test_without_pieces_weight_is_split(self):
		self.assertEqual(su.whole_bars(10, 0, 7.6), (7.6, 0))


class TestStagedOverflow(FrappeTestCase):
	def test_rows_past_the_ordered_qty_use_the_order_allowance(self):
		doc = frappe.new_doc("Stock Upload")
		with patch.object(su.frappe.db, "get_value", return_value=(10.0, "SO-1")), \
			patch.object(su.frappe.db, "sql", return_value=[[8.0]]):
			# 8 t already reserved on a 10 t line; this upload stages 3.5 t more: 1.5 t past the line.
			self.assertEqual(doc._staged_overflow("SO-1", {"L1": 3.5}), 1.5)
			self.assertEqual(doc._staged_overflow("SO-2", {"L1": 3.5}), 0)  # another order's line
		self.assertEqual(doc._staged_overflow("SO-1", {}), 0)


class TestCancelFromTheForm(FrappeTestCase):
	def test_own_reservations_do_not_block_cancel(self):
		# Cancel All on the form cancelled the reservation first, which its link to
		# the still-submitted upload refused (demo, 30 Nov 2026).
		doc = frappe.new_doc("Stock Upload")
		doc.before_cancel()
		self.assertIn("Stock Reservation Entry", doc.ignore_linked_doctypes)

	def test_form_leaves_reservations_out_of_cancel_all(self):
		import os

		js = open(os.path.join(os.path.dirname(su.__file__), "stock_upload.js")).read()
		self.assertIn('ignore_doctypes_on_cancel_all = ["Stock Reservation Entry", "Stock Entry"]', js)


COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FG = "Finished Goods RD - MUPL"
FM = "For Mill (EXTRA) - MUPL"


def new_upload(rows):
	d = frappe.new_doc("Stock Upload")
	d.company, d.posting_date, d.branch = COMPANY, frappe.utils.today(), "Rolling Division"
	d.cost_center, d.for_mill_warehouse = "Rolling Division - MUPL", FM
	for r in rows:
		d.append("items", dict({"warehouse": FG, "rate": 50000, "pieces": 10, "section_weight": 30}, **r))
	return d


class TestLengthKeepsThreeDecimals(FrappeTestCase):
	"""Full-size test (2 Dec 2026): 19 % of order lines have a 3-decimal length.
	The row kept 2, so a row the preview reserved went to For Mill on Submit."""

	def tearDown(self):
		frappe.db.rollback()

	def test_parse_keeps_three_decimals(self):
		rows = su.parse_rows([["Item Code", "Length", "Quantity (MT)", "Pcs"], ["FG1", 11.725, 1, 4]])
		self.assertEqual(rows[0]["length"], 11.725)
		self.assertEqual(frappe.get_meta("Stock Upload Item").get_field("length").precision, "3")

	def test_saved_row_still_reserves_on_a_three_decimal_line(self):
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import get_so_line_allowance

		lines = frappe.db.sql(
			"""select soi.name, soi.parent so, soi.item_code, soi.length_size, so.customer
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			join tabItem i on i.name = soi.item_code
			where so.docstatus = 1 and so.status = 'To Deliver and Bill' and i.has_batch_no = 1
				and i.create_new_batch = 1 and round(soi.length_size, 2) != soi.length_size
				and abs(round(soi.length_size, 2) - soi.length_size) >= 0.004
				and (select count(*) from `tabSales Order Item` x where x.parent = soi.parent
					and x.item_code = soi.item_code and abs(x.length_size - soi.length_size) < 0.01) = 1
			order by so.transaction_date desc""",
			as_dict=True,
		)
		line = next((l for l in lines if get_so_line_allowance(l.so, l.name) >= 1), None)
		if not line:
			self.skipTest("no open line with a 3-decimal length and room on this site")
		d = new_upload([dict(sales_order=line.so, customer=line.customer, item_code=line.item_code,
			length=line.length_size, qty=0.5)])
		d.insert()
		d.reload()
		self.assertAlmostEqual(d.items[0].length, flt(line.length_size), places=3)
		self.assertEqual(d.items[0].sales_order_item, line.name, d.items[0].result)


class TestBackgroundSubmit(FrappeTestCase):
	"""Above QUEUE_ABOVE_ROWS rows, Submit and Cancel run as a background job."""

	def doc(self, n, errors=False):
		d = new_upload([dict(item_code="FG1", qty=1) for _ in range(n)])
		d.name, d.creation = "STU-TEST", frappe.utils.now()
		d.plan_rows = lambda: setattr(d, "error_rows", 1 if errors else 0)
		return d

	def test_large_upload_is_queued(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1)
		with patch.object(su.StockUpload, "queue_action") as queue, patch.object(su.StockUpload, "_submit") as now:
			d.submit()
		queue.assert_called_once_with("submit", queue="long", timeout=su.JOB_TIMEOUT)
		now.assert_not_called()

	def test_small_upload_submits_at_once(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS)
		with patch.object(su.StockUpload, "queue_action") as queue, patch.object(su.StockUpload, "_submit") as now:
			d.submit()
		now.assert_called_once()
		queue.assert_not_called()

	def test_errors_show_before_queueing(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1, errors=True)
		d.items[0].result = "Error: unknown item"
		with patch.object(su.StockUpload, "queue_action") as queue:
			with self.assertRaises(frappe.ValidationError):
				d.submit()
		queue.assert_not_called()

	def test_large_cancel_is_queued(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1)
		with patch.object(su.StockUpload, "queue_action") as queue, patch.object(su.StockUpload, "_cancel") as now:
			d.cancel()
		queue.assert_called_once_with("cancel", queue="long", timeout=su.JOB_TIMEOUT)
		now.assert_not_called()

	def test_queued_submit_sends_back_a_draft(self):
		# Demo, 2 Dec 2026 (STU-26-00002): Frappe's Submit sets docstatus 1 on the
		# copy the form gets back, so the form showed "Submitted", a Cancel
		# button and "Cancelling in the background" while the job had not run.
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1)
		d.docstatus = 1  # as frappe.desk.form.save.savedocs sets it before submit()
		with patch.object(su.StockUpload, "queue_action"):
			d.submit()
		self.assertEqual(d.docstatus, 0)
		self.assertTrue(d.get_onload().get("queued"))

	def test_queued_cancel_shows_as_queued(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1)
		d.docstatus = 1
		with patch.object(su.StockUpload, "queue_action"):
			d.cancel()
		self.assertEqual(d.docstatus, 1)
		self.assertTrue(d.get_onload().get("queued"))

	def test_missing_cost_center_shows_before_queueing(self):
		# Demo, 2 Dec 2026: the job failed with "Cost Center is mandatory for
		# Item FG001375"; neither the company nor the items give one.
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1)
		d.cost_center = None
		with patch.object(su.frappe, "get_cached_value", return_value=None), \
			patch.object(su.StockUpload, "queue_action") as queue:
			with self.assertRaises(frappe.ValidationError):
				d.submit()
		queue.assert_not_called()

	def test_missing_cost_center_small_upload(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS)
		d.cost_center, d._action = None, "submit"
		with patch.object(su.frappe, "get_cached_value", return_value=None):
			with self.assertRaises(frappe.ValidationError):
				d.validate()
		d.cost_center = "Rolling Division - MUPL"
		d.validate()  # with it, Submit goes on

	def test_company_cost_center_is_enough(self):
		d = self.doc(su.QUEUE_ABOVE_ROWS)
		d.cost_center, d._action = None, "submit"
		with patch.object(su.frappe, "get_cached_value", return_value="Main - MUPL"):
			d.validate()

	def test_amended_draft_drops_the_cancelled_submit_links(self):
		# Local, 2 Dec 2026: Amend on a cancelled upload copied its Material
		# Receipt and batches, and Save refused the cancelled Stock Entry.
		d = self.doc(3)
		d.stock_entry, d.amended_from = "RDST26-00630", "STU-26-00002"
		for r in d.items:
			r.batch_no, r.for_mill_batch_no, r.stock_reservation_entry = "MUBT-1", "MUBT-2", "MAT-SRE-1"
		d.validate()
		self.assertIsNone(d.stock_entry)
		self.assertFalse(any(r.batch_no or r.for_mill_batch_no or r.stock_reservation_entry for r in d.items))

	def test_submitted_upload_keeps_its_links(self):
		d = self.doc(3)
		d.docstatus, d.stock_entry = 1, "RDST26-00630"
		d.items[0].batch_no = "MUBT-1"
		d.validate()
		self.assertEqual((d.stock_entry, d.items[0].batch_no), ("RDST26-00630", "MUBT-1"))

	def test_running_job_still_shows_as_queued(self):
		# Local, 2 Dec 2026: Frappe's job unlocks the upload when it starts; a
		# reload while it ran showed Draft with a Submit button and no banner.
		d = self.doc(su.QUEUE_ABOVE_ROWS + 1)
		self.addCleanup(frappe.cache.delete_value, d._job_key())
		with patch.object(su.StockUpload, "queue_action"):
			d.submit()
		with patch.object(su.StockUpload, "is_locked", new=False), \
			patch.object(su.StockUpload, "_last_failed_job", return_value=None):
			d.run_method("onload")
		self.assertTrue(d.get_onload().get("queued"))

	def test_job_marker_ends_with_the_job(self):
		d = self.doc(1)
		key = d._job_key()
		self.addCleanup(frappe.cache.delete_value, key)
		frappe.cache.set_value(key, "submit")
		with self.assertRaises(ZeroDivisionError):
			d._run_job(lambda: 1 / 0)
		self.assertIsNone(frappe.cache.get_value(key))  # failed: gone at once

		frappe.cache.set_value(key, "submit")
		d._run_job(lambda: None)
		self.assertEqual(frappe.cache.get_value(key), "submit")  # until the commit
		frappe.db.after_commit.run()
		self.assertIsNone(frappe.cache.get_value(key))

	def test_file_above_the_limit_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.doc(su.MAX_ROWS + 1).validate()
		self.assertLess(su.JOB_TIMEOUT, 3 * 60 * 60)  # Frappe's document lock expires after 3 h


class TestFailedJobShowsOnTheForm(FrappeTestCase):
	"""A failed background Submit / Cancel left only an "Action Failed" comment;
	the form gave no sign of it (demo, 2 Dec 2026, STU-26-00002)."""

	def tearDown(self):
		frappe.db.rollback()

	def test_failure_shows_until_the_upload_is_changed(self):
		d = new_upload([dict(item_code="FG000001", qty=1, length=10)])
		d.insert()
		d.run_method("onload")
		self.assertIsNone(d.get_onload().get("failed"))

		# What frappe.model.document.execute_action leaves when the job fails.
		d.add_comment("Comment", "Action Failed<br><br>Stock Entry RDST26-00641: Cost Center is mandatory for Item FG001375")
		d = frappe.get_doc("Stock Upload", d.name)
		d.run_method("onload")
		self.assertEqual(d.get_onload().get("failed"), "Stock Entry RDST26-00641: Cost Center is mandatory for Item FG001375")

		# The team corrects the upload and saves: the old failure no longer shows.
		d.cost_center = "Rolling Division - MUPL"
		d.save()
		d = frappe.get_doc("Stock Upload", d.name)
		d.run_method("onload")
		self.assertIsNone(d.get_onload().get("failed"))

	def test_no_failure_shown_while_queued(self):
		d = new_upload([dict(item_code="FG000001", qty=1, length=10)])
		d.insert()
		d.add_comment("Comment", "Action Failed<br><br>something")
		with patch.object(su.StockUpload, "is_locked", new=True):
			d.run_method("onload")
		self.assertTrue(d.get_onload().get("queued"))
		self.assertIsNone(d.get_onload().get("failed"))
