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


def _pending(line):
	return flt(line.stock_qty) - flt(line.delivered_qty) * (flt(line.conversion_factor) or 1)


def _reserved_now(line_name):
	return flt(frappe.db.sql(
		"""select sum(reserved_qty - delivered_qty) from `tabStock Reservation Entry`
		where voucher_type='Sales Order' and voucher_detail_no=%s and docstatus=1""",
		line_name,
	)[0][0])


def open_order_line(min_open=2, skip=0, qc=False, fixed_length=False):
	"""An open order line (batch item that makes its batches, one line for its
	item and length) with at least min_open t still to deliver and not reserved.

	qc: a line with Quality Required (True) or without (False): an upload row
	on a QC line goes to Quality Inspection (MAD-147, test_stock_upload_qc).
	fixed_length: not an F/L or T/L line, whose Reserve takes nothing by itself
	(MAD-181); the newest QC line on the 16 Dec copy is F/L."""
	qc_filter = "and ifnull(soi.quality_required, 0) = %s" % (1 if qc else 0) \
		if frappe.db.has_column("Sales Order Item", "quality_required") else ""
	lines = frappe.db.sql(
		f"""select soi.name, soi.parent so, soi.idx, soi.item_code, soi.length_size, soi.qty, soi.stock_qty,
			soi.delivered_qty, soi.conversion_factor, so.customer, soi.assorted_length
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		join tabItem i on i.name = soi.item_code
		where so.docstatus = 1 and so.status = 'To Deliver and Bill' and i.has_batch_no = 1
			and i.create_new_batch = 1 and soi.length_size > 0 and soi.stock_qty between 5 and 200
			and (select count(*) from `tabSales Order Item` x where x.parent = soi.parent
				and x.item_code = soi.item_code and abs(x.length_size - soi.length_size) < 0.005) = 1
			{qc_filter}
		order by so.transaction_date desc, soi.idx""",
		as_dict=True,
	)
	from madhav.madhav.utils.assorted_length import is_assorted

	found = 0
	for line in lines:
		if fixed_length and is_assorted(line.assorted_length):
			continue
		line.open_qty = flt(_pending(line) - _reserved_now(line.name), 3)
		if line.open_qty >= min_open:
			if found == skip:
				return line
			found += 1
	return None


def line_row(line, qty, **extra):
	return dict(dict(sales_order=line.so, customer=line.customer, item_code=line.item_code,
		length=line.length_size, qty=qty), **extra)


class TestRowBeyondTheOrderLine(FrappeTestCase):
	"""Team answer Q1 (feedback 7, 3 Dec 2026): a Stock Upload row is reserved
	whole on its order line even when its qty and pieces are more than the line
	still needs. Before, the part past the line and the order's 20 % went to
	For Mill."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.line = open_order_line()
		if not self.line:
			self.skipTest("no open order line on this site")
		self.limit = flt(get_so_line_allowance_now(self.line))
		self.reserved_before = _reserved_now(self.line.name)

	def tearDown(self):
		frappe.db.rollback()

	def sre(self, row):
		return frappe.get_doc("Stock Reservation Entry", row.stock_reservation_entry)

	def test_row_equal_to_the_line_is_reserved_without_a_note(self):
		d = new_upload([line_row(self.line, self.line.open_qty)])
		d.insert()
		r = d.items[0]
		self.assertEqual((r.sales_order_item, flt(r.reserve_qty, 3), r.for_mill_qty), (self.line.name, self.line.open_qty, 0))
		self.assertNotIn("over", r.result)
		self.assertNotIn("20 %", r.result)

	def test_row_bigger_than_line_and_order_allowance_is_reserved_whole(self):
		qty = flt(self.limit + 5, 3)  # past the line AND the order's 20 %
		d = new_upload([line_row(self.line, qty, pieces=37)])
		d.insert()
		r = d.items[0]
		self.assertEqual((flt(r.reserve_qty, 3), r.reserve_pieces, r.for_mill_qty, r.for_mill_pieces), (qty, 37, 0, 0), r.result)
		over = flt(qty - self.line.open_qty, 3)
		self.assertIn(f"{over} t over what the line still needs ({self.line.open_qty} t)", r.result)
		self.assertIn(f"{flt(qty - self.limit, 3)} t of it is past the order's 20 %", r.result)

		d.submit()
		d.reload()
		r = d.items[0]
		s = self.sre(r)
		self.assertEqual((s.docstatus, flt(s.reserved_qty, 3), s.voucher_detail_no), (1, qty, self.line.name))
		self.assertEqual((s.sb_entries[0].batch_no, int(s.sb_entries[0].pieces)), (r.batch_no, 37))
		self.assertFalse(r.for_mill_batch_no)
		self.assertEqual(flt(frappe.db.get_value("Batch", r.batch_no, "batch_qty"), 3), qty)

	def test_several_rows_for_one_line_add_up_beyond_it(self):
		# The team's example: 10 rows of the line's length, together more than the order.
		each = flt(self.line.open_qty / 4 + 1, 3)
		d = new_upload([line_row(self.line, each, pieces=5) for _ in range(6)])
		d.insert()
		self.assertTrue(all(r.sales_order_item == self.line.name and flt(r.reserve_qty, 3) == each
			and not r.for_mill_qty for r in d.items), [r.result for r in d.items])
		self.assertNotIn("over", d.items[0].result)  # the first fits
		self.assertIn(f"{each} t over", d.items[5].result)  # the last is all past the line
		self.assertEqual(flt(d.reserve_qty, 3), flt(each * 6, 3))

		d.submit()
		d.reload()
		self.assertEqual([flt(self.sre(r).reserved_qty, 3) for r in d.items], [each] * 6)
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Order Item", self.line.name, "stock_reserved_qty")),
			_reserved_now(self.line.name), places=3)

	def test_submit_popup_lists_only_rows_past_the_orders_20_percent(self):
		if self.limit < self.line.open_qty + 0.5:
			self.skipTest("the order's 20 % is used up")
		within = flt(self.line.open_qty + 0.5, 3)  # over the line, inside the order's 20 %
		# The second row must end past the order's 20 % whatever the line's data
		# (4 t was not enough on 4 Dec data: that line's allowance had room left).
		past = max(4, flt(self.limit - within + 1, 3))
		d = new_upload([line_row(self.line, within), line_row(self.line, past)])
		d.plan_rows()
		a, b = d.items
		self.assertIn("over what the line still needs", a.result)
		self.assertNotIn("20 %", a.result)
		self.assertIn("past the order's 20 %", b.result)
		with patch.object(su.frappe, "msgprint") as msgprint:
			d._summary_message()
		msgprint.assert_called_once()
		html, title = msgprint.call_args[0][0], msgprint.call_args[1]["title"]
		self.assertIn("20 %", title)
		self.assertIn("<tr><td>2</td>", html)
		self.assertNotIn("<tr><td>1</td>", html)

	def test_partly_delivered_line_counts_what_is_left(self):
		frappe.db.set_value("Sales Order Item", self.line.name, "delivered_qty",
			flt(self.line.delivered_qty) + 1 / (flt(self.line.conversion_factor) or 1))
		left = flt(self.line.open_qty - 1, 3)
		d = new_upload([line_row(self.line, left + 2)])
		d.insert()
		r = d.items[0]
		self.assertEqual(flt(r.reserve_qty, 3), flt(left + 2, 3))
		self.assertIn(f"2.0 t over what the line still needs ({left} t)", r.result)

	def test_partly_reserved_line_counts_the_reservation(self):
		first = new_upload([line_row(self.line, 1.5)])
		first.insert()
		first.submit()
		d = new_upload([line_row(self.line, self.line.open_qty)])
		d.insert()
		r = d.items[0]
		self.assertEqual(flt(r.reserve_qty, 3), self.line.open_qty)
		self.assertIn(f"1.5 t over what the line still needs ({flt(self.line.open_qty - 1.5, 3)} t)", r.result)
		d.submit()
		d.reload()
		self.assertEqual(flt(self.sre(d.items[0]).reserved_qty, 3), self.line.open_qty)

	def test_cancel_takes_everything_back(self):
		qty = flt(self.limit + 3, 3)
		d = new_upload([line_row(self.line, qty, pieces=12), line_row(self.line, 2, pieces=4)])
		d.insert()
		d.submit()
		d.reload()
		sres = [r.stock_reservation_entry for r in d.items]
		batches = [r.batch_no for r in d.items]
		d.cancel()
		self.assertEqual([frappe.db.get_value("Stock Reservation Entry", s, "docstatus") for s in sres], [2, 2])
		self.assertEqual(frappe.db.get_value("Stock Entry", d.stock_entry, "docstatus"), 2)
		self.assertTrue(all(abs(flt(frappe.db.get_value("Batch", b, "batch_qty"))) < 1e-6 for b in batches))
		self.assertAlmostEqual(_reserved_now(self.line.name), self.reserved_before, places=3)
		self.assertAlmostEqual(flt(get_so_line_allowance_now(self.line)), self.limit, places=3)

	def test_different_length_still_goes_to_for_mill(self):
		d = new_upload([line_row(self.line, 3, length=flt(self.line.length_size) + 0.5)])
		d.insert()
		r = d.items[0]
		self.assertEqual((r.reserve_qty, r.for_mill_qty), (0, 3))
		self.assertIn("no line", r.result)

	def test_fully_delivered_line_keeps_the_order_allowance(self):
		# Nothing left to deliver: only the order's shared 20 % is left, as in the
		# reservation tool; the rest goes to For Mill as before.
		frappe.db.set_value("Sales Order Item", self.line.name, "delivered_qty", self.line.qty)
		room = flt(get_so_line_allowance_now(self.line))
		d = new_upload([line_row(self.line, flt(room + 4, 3), pieces=0)])
		d.insert()
		r = d.items[0]
		self.assertAlmostEqual(flt(r.reserve_qty), room, places=3)
		self.assertAlmostEqual(flt(r.for_mill_qty), 4, places=3)


class TestDeliveringTheExtra(FrappeTestCase):
	"""A Delivery Note from the order (Reserved Stock) delivers the whole row
	reserved past the line."""

	def tearDown(self):
		frappe.db.rollback()

	def deliver(self, line):
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		frappe.flags.args = None
		dn = make_delivery_note_custom(line.so, kwargs={"for_reserved_stock": True, "selected_sre": [line.name]})
		dn.posting_date, dn.set_posting_time = frappe.utils.today(), 0
		dn.items = [i for i in dn.items if i.so_detail == line.name]
		for i in dn.items:
			i.branch = i.branch or "Rolling Division"
			if int(i.custom_deliver_as_qty or 0):
				i.invoice_qty = i.qty
		dn.insert()
		return dn

	def check(self, line, qty):
		from madhav.doc_events.delivery_note import _over_delivery_within_order_allowance

		d = new_upload([line_row(line, qty, pieces=20)])
		d.insert()
		d.submit()
		d.reload()
		r = d.items[0]
		self.assertEqual(flt(r.reserve_qty, 3), flt(qty, 3), r.result)
		dn = self.deliver(line)
		within = _over_delivery_within_order_allowance(dn)
		dn.submit()
		took = flt(frappe.db.sql(
			"""select sum(abs(sbe.qty)) from `tabSerial and Batch Entry` sbe join `tabDelivery Note Item` i
			on i.serial_and_batch_bundle = sbe.parent where i.parent = %s and sbe.batch_no = %s""",
			(dn.name, r.batch_no))[0][0])
		self.assertAlmostEqual(took, flt(qty, 3), places=3)  # the whole uploaded row went out
		sre = frappe.get_doc("Stock Reservation Entry", r.stock_reservation_entry)
		self.assertEqual(sre.status, "Delivered")
		delivered = flt(frappe.db.get_value("Sales Order Item", line.name, "delivered_qty"))
		self.assertGreater(delivered, flt(line.qty))  # delivered past the line
		return within

	def test_extra_within_the_orders_20_percent(self):
		line = open_order_line()
		if not line:
			self.skipTest("no open order line on this site")
		limit = flt(get_so_line_allowance_now(line))
		if limit < line.open_qty + 0.5:
			self.skipTest("the order's 20 % is used up")
		# Past the line, within the order's 20 %: the note relaxes ERPNext's line check for anyone.
		self.assertTrue(self.check(line, flt(min(limit, line.open_qty + 1), 3)))

	def test_extra_past_the_orders_20_percent(self):
		line = open_order_line()
		if not line:
			self.skipTest("no open order line on this site")
		# Past the order's 20 % too: ERPNext's own over-delivery check applies, which
		# the role in Stock Settings "Role Allowed to Over Deliver/Receive" passes
		# (Administrator has it). Users without that role are refused, as today.
		self.assertFalse(self.check(line, flt(get_so_line_allowance_now(line) + 2, 3)))


class TestOnlyTheUploadRowGoesPastTheOrder(FrappeTestCase):
	"""The reservation checks let a reservation past the order's limits through
	only for the upload row that planned it."""

	def tearDown(self):
		frappe.db.rollback()

	def test_planned_qty_needs_the_matching_submitted_row(self):
		with patch.object(su.frappe.db, "get_value", return_value=frappe._dict(
				parent="STU-1", sales_order_item="L1", reserve_qty=12.5, docstatus=1)):
			self.assertEqual(su.planned_row_reserve_qty("Stock Upload", "STU-1", "R1", "L1"), 12.5)
			self.assertEqual(su.planned_row_reserve_qty("Stock Upload", "STU-2", "R1", "L1"), 0)  # other upload
			self.assertEqual(su.planned_row_reserve_qty("Stock Upload", "STU-1", "R1", "L2"), 0)  # other line
			self.assertEqual(su.planned_row_reserve_qty("Batch Wise Reservation Tool", "STU-1", "R1", "L1"), 0)
		with patch.object(su.frappe.db, "get_value", return_value=frappe._dict(
				parent="STU-1", sales_order_item="L1", reserve_qty=12.5, docstatus=2)):
			self.assertEqual(su.planned_row_reserve_qty("Stock Upload", "STU-1", "R1", "L1"), 0)  # cancelled

	def test_raising_the_reservation_past_the_plan_is_refused(self):
		line = open_order_line()
		if not line:
			self.skipTest("no open order line on this site")
		qty = flt(get_so_line_allowance_now(line) + 2, 3)
		# 5 t free of the same item in the same warehouse, so stock does not stop a bigger reservation.
		d = new_upload([line_row(line, qty), dict(item_code=line.item_code, length=line.length_size, qty=5)])
		d.insert()
		d.submit()
		d.reload()
		sre = frappe.get_doc("Stock Reservation Entry", d.items[0].stock_reservation_entry)
		self.assertEqual(su.planned_row_reserve_qty(sre.from_voucher_type, sre.from_voucher_no,
			sre.from_voucher_detail_no, sre.voucher_detail_no), qty)
		with self.assertRaises(frappe.ValidationError):
			sre.validate_with_allowed_qty(qty + 1)
		sre.validate_with_allowed_qty(qty)  # what the upload planned passes


def get_so_line_allowance_now(line):
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import get_so_line_allowance

	return get_so_line_allowance(line.so, line.name)
