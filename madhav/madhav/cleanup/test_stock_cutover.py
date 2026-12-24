"""21 Dec stock count cut-over (team feedback 19): issue out everything, upload the count, clear what is pending.
Runs on the local copy of live (real items and accounts) in a warehouse made for the test; every test rolls back."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate, nowtime

from madhav.madhav.cleanup import stock_cutover as sc

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
COGS = "Cost of Goods Sold - MUPL"
FG_ITEM = "FG002699"  # A 90X90X10: batch item, makes its own batches
SCRAP = "SC000003"  # MIS ROLL: no batches


def _warehouse():
	parent = frappe.db.get_value("Warehouse", "Rework - MUPL", "parent_warehouse")
	name = "Cutover Test - MUPL"
	if not frappe.db.exists("Warehouse", name):
		frappe.get_doc({"doctype": "Warehouse", "warehouse_name": "Cutover Test", "company": COMPANY,
			"parent_warehouse": parent}).insert(ignore_permissions=True)
	return name


def _receive(warehouse, rows):
	"""A Material Receipt into the test warehouse: rows of (item, qty, pieces, length)."""
	se = sc._entry("Material Receipt", COGS, (nowdate(), nowtime()), "test")
	for item, qty, pieces, length in rows:
		se.append("items", {"item_code": item, "qty": qty, "t_warehouse": warehouse, "basic_rate": 50000,
			"pieces": pieces, "average_length": length, "cost_center": sc.COST_CENTER, "branch": sc.BRANCH,
			"use_serial_batch_fields": 1, "expense_account": COGS})
	se.insert(ignore_permissions=True)
	se.submit()
	return se


def _bin(item, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": warehouse}, "actual_qty"), 3)


def _new_upload(warehouse, difference_account=None):
	d = frappe.new_doc("Stock Upload")
	d.company, d.posting_date, d.branch = COMPANY, nowdate(), sc.BRANCH
	d.cost_center = sc.COST_CENTER
	d.difference_account = difference_account
	d.append("items", {"item_code": FG_ITEM, "qty": 1.5, "pieces": 20, "length": 6, "warehouse": warehouse,
		"rate": 50000})
	d.insert(ignore_permissions=True)
	d._submit()
	return d


class TestStockUploadDifferenceAccount(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_receipt_is_booked_to_the_chosen_account(self):
		wh = _warehouse()
		d = _new_upload(wh, COGS)
		se = frappe.get_doc("Stock Entry", d.stock_entry)
		self.assertEqual({r.expense_account for r in se.items}, {COGS})
		credit = flt(frappe.db.sql("""select sum(credit - debit) from `tabGL Entry` where voucher_no = %s
			and account = %s and is_cancelled = 0""", (se.name, COGS))[0][0])
		self.assertAlmostEqual(credit, 1.5 * 50000, places=0)

	def test_without_it_the_stock_adjustment_account(self):
		wh = _warehouse()
		d = _new_upload(wh)
		se = frappe.get_doc("Stock Entry", d.stock_entry)
		adj = frappe.get_cached_value("Company", COMPANY, "stock_adjustment_account")
		self.assertEqual({r.expense_account for r in se.items}, {adj})


class TestIssueOut(FrappeTestCase):
	def setUp(self):
		self.wh = _warehouse()
		self.patch = patch.object(sc, "WAREHOUSES", (self.wh,))
		self.patch.start()

	def tearDown(self):
		self.patch.stop()
		frappe.db.rollback()

	def test_everything_goes_out_with_its_bars(self):
		_receive(self.wh, [(FG_ITEM, 2.0, 30, 6), (FG_ITEM, 1.25, 15, 7), (SCRAP, 3.0, 0, 0)])
		self.assertEqual(_bin(FG_ITEM, self.wh), 3.25)
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		self.assertEqual(_bin(FG_ITEM, self.wh), 0)
		self.assertEqual(_bin(SCRAP, self.wh), 0)
		bars = flt(frappe.db.sql("""select sum(actual_qty) from `tabPiece Stock Ledger Entry` where warehouse = %s
			and item_code = %s and is_cancelled = 0""", (self.wh, FG_ITEM))[0][0])
		self.assertEqual(bars, 0)
		done = state["issue"][self.wh]
		self.assertEqual((done["rows"], done["t out"]), (3, 6.25))
		for name in done["docs"]:
			se = frappe.get_doc("Stock Entry", name)
			self.assertEqual((se.purpose, {r.expense_account for r in se.items}), ("Material Issue", {COGS}))

	def test_run_again_issues_nothing_more(self):
		_receive(self.wh, [(FG_ITEM, 2.0, 30, 6)])
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		docs = list(state["issue"][self.wh]["docs"])
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		self.assertEqual(state["issue"][self.wh]["docs"], docs)

	def test_non_batch_item_below_zero_is_brought_to_zero(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		se = sc._entry("Material Issue", COGS, (nowdate(), nowtime()), "test")
		se.append("items", {"item_code": SCRAP, "qty": 2, "s_warehouse": self.wh, "cost_center": sc.COST_CENTER,
			"branch": sc.BRANCH, "expense_account": COGS, "basic_rate": 50000})
		se.insert(ignore_permissions=True)
		se.submit()
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		self.assertEqual(_bin(SCRAP, self.wh), -2)
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False)
		self.assertEqual(_bin(SCRAP, self.wh), 0)
		self.assertEqual(state["issue"][self.wh]["brought up to 0"], [[SCRAP, None, 2.0]])

	def test_batch_item_whose_balance_differs_from_its_batches_is_listed(self):
		_receive(self.wh, [(FG_ITEM, 1.0, 10, 6)])
		self.assertEqual(sc.balance_mismatches(), [])
		frappe.db.set_value("Bin", {"item_code": FG_ITEM, "warehouse": self.wh}, "actual_qty", 5)
		self.assertEqual([(r.item_code, flt(r.actual_qty), flt(r.batches)) for r in sc.balance_mismatches()],
			[(FG_ITEM, 5.0, 1.0)])

	def test_no_repost_unless_asked(self):
		with patch.object(sc, "repost_mismatches") as rp, patch.object(sc, "close_pending", return_value={}), \
				patch.object(sc, "release_reservations", return_value={}), patch.object(sc, "issue_out"), \
				patch.object(sc, "upload"), patch.object(sc, "rates", return_value={}):
			sc.run(COGS, commit=False, only=["pending", "repost", "release"])
			rp.assert_not_called()
			sc.run(COGS, commit=False, only=["repost"], repost=True)
			rp.assert_called_once()


class TestRates(FrappeTestCase):
	def test_file_rate_or_the_erp_rate(self):
		row = sc.count()["fg"][0]
		key = f"{row['item_code']}|{row['warehouse']}"
		self.assertEqual(sc.rates("file")[key], row["rate"])
		erp = sc.item_rate(row["item_code"], row["warehouse"])
		self.assertEqual(sc.rates("erp")[key], flt(erp or row["rate"], 2))

	def test_raw_material_always_takes_the_erp_rate(self):
		row = sc.count()["rm"][0]
		key = f"{row['item_code']}|{row['warehouse']}"
		self.assertGreater(sc.rates("file")[key], 0)
		self.assertEqual(sc.rates("file")[key], flt(sc.item_rate(row["item_code"], row["warehouse"]), 2))


class TestPendingAndChoices(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_open_work_orders_and_plans_are_closed(self):
		if not sc.open_work_orders() and not sc.open_plans():
			self.skipTest("nothing open on this copy")
		out = sc.close_pending(commit=False)
		self.assertEqual(out["work orders failed"], {})
		self.assertEqual((sc.open_work_orders(), sc.open_plans()), ([], []))

	def test_wrong_choices_are_refused(self):
		with self.assertRaises(frappe.ValidationError):
			sc.run(COGS, fg_rate="sale", commit=False)
		with self.assertRaises(frappe.ValidationError):
			sc.run("No Such Account - MUPL", commit=False)

	def test_count_file_is_the_teams(self):
		c = sc.count()
		self.assertEqual((len(c["fg"]), round(sum(r["qty"] for r in c["fg"]), 3)), (1132, 2944.987))
		self.assertEqual((len(c["rm"]), round(sum(r["qty"] for r in c["rm"]), 3)), (26, 6963.71))
		self.assertEqual({r["item_code"]: r["qty"] for r in c["scrap"]}, {"SC000006": 48.0, "SC000003": 10.75})


# ---------------------------------------------------------------- trading (22 Dec): same job, scope "trading"

TRADING_BATCH = "FS000451"  # A 70X70X5 HT TESTED: trading, batches, not sold by weight only
TRADING_WEIGHT_ONLY = "FS000668"  # F 50X8 MS TESTED: trading, batches, Sold by Weight Only (MAD-252)
TRADING_LOOSE = "FS001984"  # TMT BAR 6MM: trading, no batches


def _trading_scope(warehouse):
	"""The trading scope on the test warehouse."""
	return dict(sc.get_scope("trading"), warehouses=(warehouse,))


def _count_file(rows):
	"""A Stock Upload format count file (csv) with these rows: (item, length, pcs, qty, warehouse, sales order)."""
	import csv
	import tempfile

	f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
	w = csv.writer(f)
	w.writerow(["Trading stock count"])
	w.writerow(["Customer ID", "Customer PO Number", "Sales Order", "Item Code", "Length", "Pcs", "Quantity (MT)",
		"Warehouse", "Rate"])
	for item, length, pcs, qty, wh, so in rows:
		w.writerow(["", "", so or "", item, length or "", pcs or "", qty, wh or "", 52000])
	f.close()
	return f.name


def _open_weight_only_line():
	"""An open order line of a weight-only batch item with qty still to deliver."""
	return frappe.db.sql(
		"""select soi.parent sales_order, soi.name, soi.item_code, soi.length_size from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent join tabItem i on i.name = soi.item_code
		where so.docstatus = 1 and so.status not in ('Closed', 'Completed', 'On Hold', 'Cancelled')
			and i.sold_by_weight_only = 1 and i.has_batch_no = 1 and i.create_new_batch = 1 and i.disabled = 0
			and soi.stock_qty - greatest(soi.delivered_qty, ifnull(soi.stock_reserved_qty, 0)) > 1 and ifnull(soi.length_size, 0) > 0
			and not exists (select 1 from `tabSales Order Item` o where o.parent = soi.parent and o.item_code = soi.item_code and o.name != soi.name)
		order by so.name desc limit 1""", as_dict=True)


class TestTradingScope(FrappeTestCase):
	def setUp(self):
		self.wh = _warehouse()
		self.scope = _trading_scope(self.wh)

	def tearDown(self):
		frappe.db.rollback()

	def test_trading_scope(self):
		s = sc.get_scope("trading")
		self.assertEqual((s.warehouses, s.cost_center, s.branch), (("Finished Goods - MUPL",), "Rolling Division - MUPL",
			"Rolling Division"))
		self.assertIn("TRADING", s.item_groups)
		self.assertIn("FS SHAPE & SECTION", s.item_groups)  # a group under TRADING
		self.assertNotEqual(s.state_file, sc.get_scope().state_file)
		self.assertNotEqual(s.job_id, sc.get_scope().job_id)
		with self.assertRaises(frappe.ValidationError):
			sc.get_scope("godown")

	def test_only_trading_items_go_out_the_rest_is_left_and_listed(self):
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6), (TRADING_LOOSE, 1.5, 0, 0), (FG_ITEM, 1.25, 15, 7)])
		state = {}
		sc.issue_out(state, COGS, (nowdate(), nowtime()), commit=False, scope=self.scope)
		self.assertEqual((_bin(TRADING_BATCH, self.wh), _bin(TRADING_LOOSE, self.wh)), (0, 0))
		self.assertEqual(_bin(FG_ITEM, self.wh), 1.25)
		self.assertEqual([r["item_code"] for r in sc.left_out(self.scope)], [FG_ITEM])
		done = state["issue"][self.wh]
		self.assertEqual((done["rows"], done["t out"]), (2, 3.5))
		se = frappe.get_doc("Stock Entry", done["docs"][0])
		self.assertEqual({(r.expense_account, r.cost_center) for r in se.items}, {(COGS, "Rolling Division - MUPL")})
		self.assertIn("Trading stock count", se.remarks)

	def test_only_reservations_on_trading_items_are_released(self):
		fake = [frappe._dict(name="SRE-1", item_code=TRADING_BATCH), frappe._dict(name="SRE-2", item_code=FG_ITEM)]
		with patch.object(sc.steps, "open_sres", return_value=fake):
			self.assertEqual([r.name for r in sc.open_reservations(self.scope)], ["SRE-1"])
			self.assertEqual([r.name for r in sc.open_reservations(dict(self.scope, item_groups=None))],
				["SRE-1", "SRE-2"])

	def test_count_file_rows_are_checked(self):
		path = _count_file([
			(TRADING_WEIGHT_ONLY, None, None, 2.5, None, None),  # tonnes only: fine for a weight-only item
			(TRADING_BATCH, None, None, 1.0, self.wh, None),  # no length / pieces: warned
			(TRADING_LOOSE, None, None, 0.75, self.wh, None),  # no batches: Material Receipt
			(FG_ITEM, 6, 10, 1.0, self.wh, None),  # not trading
			(TRADING_BATCH, 6, 10, 1.0, "Raw Material RD - MUPL", None),  # not this warehouse
		])
		rows, errors, warnings = sc.prepare_count(sc.read_count(path), self.scope, {})
		self.assertEqual([r["item_code"] for r in rows], [TRADING_WEIGHT_ONLY, TRADING_BATCH, TRADING_LOOSE])
		self.assertEqual(rows[0]["warehouse"], self.wh)  # blank: the scope's warehouse
		self.assertEqual([r["batch"] for r in rows], [True, True, False])
		self.assertEqual(len(errors), 2)
		self.assertTrue(errors[0].startswith("row 4:") and "item group" in errors[0])
		self.assertTrue(errors[1].startswith("row 5:") and "warehouse" in errors[1])
		self.assertEqual(len(warnings), 1)
		self.assertTrue(warnings[0].startswith("row 2:"))
		for r in rows:  # the ERP's rate, else the file's
			self.assertEqual(r["rate"], flt(sc.item_rate(r["item_code"], self.wh), 2) or 52000)

	def test_a_count_with_errors_stops_before_anything_goes_out(self):
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6)])
		path = _count_file([(FG_ITEM, 6, 10, 1.0, self.wh, None)])
		with self.assertRaises(frappe.ValidationError):
			sc.run(COGS, commit=False, scope=self.scope, count_file=path)
		self.assertEqual(_bin(TRADING_BATCH, self.wh), 2.0)

	def test_without_the_count_it_issues_out_and_waits(self):
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6)])
		state = sc.run(COGS, commit=False, scope=self.scope)
		self.assertEqual(_bin(TRADING_BATCH, self.wh), 0)
		self.assertFalse(state.get("done"))
		self.assertNotIn("upload", state)
		self.assertNotIn("pending", state)  # no plans or Work Orders closed for trading

	def test_whole_run_with_the_count(self):
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6), (TRADING_LOOSE, 1.5, 0, 0)])
		path = _count_file([
			(TRADING_BATCH, 6, 12, 1.2, None, None),
			(TRADING_WEIGHT_ONLY, None, None, 2.5, None, None),
			(TRADING_LOOSE, None, None, 0.75, None, None),
		])
		state = sc.run(COGS, commit=False, scope=self.scope, count_file=path)
		self.assertTrue(state["done"])
		self.assertEqual((_bin(TRADING_BATCH, self.wh), _bin(TRADING_WEIGHT_ONLY, self.wh), _bin(TRADING_LOOSE, self.wh)),
			(1.2, 2.5, 0.75))
		self.assertTrue(state["check"][self.wh]["ok"], state["check"])
		part = state["upload"]["parts"][0]
		self.assertEqual((part["t"], part["error rows"]), (3.7, 0))
		self.assertEqual(state["upload"]["non-batch"]["t"], 0.75)
		up = frappe.get_doc("Stock Upload", part["stock upload"])
		self.assertEqual((up.difference_account, up.cost_center, up.branch), (COGS, "Rolling Division - MUPL",
			"Rolling Division"))
		# the job's own GL: out at the ERP's value, in at the count's (ERP rate, else the file's)
		value_out = state["before"][self.wh][1]
		value_in = sum(r["qty"] * r["rate"] for r in state["count"]["rows"])
		self.assertAlmostEqual(state["gl of the job"][COGS], value_out - value_in, places=0)
		self.assertAlmostEqual(state["gl of the job"]["Stock In Hand - MUPL"], value_in - value_out, places=0)


class TestTradingCountOf20Dec(FrappeTestCase):
	"""Team feedback 22 (22 Dec 2026): closing stock of 20 Dec, part of it in Finished Goods RD; what was received
	after it stays."""

	def setUp(self):
		self.wh = _warehouse()
		self.scope = _trading_scope(self.wh)

	def tearDown(self):
		frappe.db.rollback()

	def test_rows_in_finished_goods_rd_come_on_top_of_what_is_there(self):
		rd = "Finished Goods RD - MUPL"
		before = _bin(TRADING_BATCH, rd)
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6)])
		path = _count_file([(TRADING_BATCH, 6, 12, 1.2, rd, None), (TRADING_BATCH, 6, 3, 0.3, sc.FOR_MILL, None)])
		state = sc.run(COGS, commit=False, scope=self.scope, count_file=path)
		self.assertEqual((_bin(TRADING_BATCH, self.wh), flt(_bin(TRADING_BATCH, rd) - before, 3)), (0, 1.2))
		self.assertTrue(all(c["ok"] for c in state["check"].values()), state["check"])

	def test_batches_received_after_the_count_stay(self):
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6)])
		later = _receive(self.wh, [(TRADING_BATCH, 1.0, 10, 6)])
		batch = frappe.db.get_value("Batch", {"reference_name": later.name})
		with patch.object(sc, "kept_batches", return_value={batch: "2026-12-21"}, create=True):
			state = sc.run(COGS, commit=False, scope=self.scope,
				count_file=_count_file([(TRADING_BATCH, 6, 12, 1.2, None, None)]))
		self.assertEqual(state["issue"][self.wh]["t out"], 2.0)
		self.assertEqual(_bin(TRADING_BATCH, self.wh), 2.2)  # 1.0 received later + 1.2 counted
		self.assertTrue(state["check"][self.wh]["ok"], state["check"])

	def test_which_batches_are_kept(self):
		"""Real receipts of 21-22 Dec (RDPROS26-00524 to 00528); a receipt made on 22 Dec but dated 29 Nov is not."""
		if not frappe.db.exists("Purchase Receipt", {"name": "RDPROS26-00524", "docstatus": 1}):
			self.skipTest("receipts of 21 Dec not on this site")
		keep = set(sc.kept_batches("trading"))
		of = lambda pr: {b for b, in frappe.db.sql("""select e.batch_no from `tabSerial and Batch Entry` e
			join `tabStock Ledger Entry` s on s.serial_and_batch_bundle = e.parent where s.voucher_no = %s""", pr)}
		self.assertTrue(of("RDPROS26-00524") and of("RDPROS26-00524") <= keep)
		self.assertTrue(of("RDPROS26-00420") and not of("RDPROS26-00420") & keep)
		self.assertEqual(sc.kept_batches("rolling"), {})

	def test_the_files_own_rate_when_asked(self):
		_receive(self.wh, [(TRADING_BATCH, 2.0, 20, 6)])
		path = _count_file([(TRADING_BATCH, 6, 12, 1.2, None, None)])
		rows = sc.prepare_count(sc.read_count(path), self.scope, {f"{TRADING_BATCH}|{self.wh}": 61000}, "file")[0]
		self.assertEqual((rows[0]["rate"], rows[0]["rate_from"]), (52000, "file"))
		rows = sc.prepare_count(sc.read_count(path), self.scope, {f"{TRADING_BATCH}|{self.wh}": 61000})[0]
		self.assertEqual((rows[0]["rate"], rows[0]["rate_from"]), (61000, "erp"))


class TestStockUploadWeightOnly(FrappeTestCase):
	"""Round / flat items sold by weight only (MAD-252) may come with tonnes only and are reserved on the order's
	line for the item whatever its length."""

	def tearDown(self):
		frappe.db.rollback()

	def test_row_without_length_is_reserved_on_the_line(self):
		line = _open_weight_only_line()
		if not line:
			self.skipTest("no open order line of a weight-only item on this copy")
		line = line[0]
		wh = _warehouse()
		d = frappe.new_doc("Stock Upload")
		d.company, d.posting_date, d.branch, d.cost_center = COMPANY, nowdate(), sc.BRANCH, sc.COST_CENTER
		d.difference_account = COGS
		d.append("items", {"item_code": line.item_code, "qty": 0.5, "warehouse": wh, "rate": 52000,
			"sales_order": line.sales_order})
		d.insert(ignore_permissions=True)
		self.assertEqual(d.items[0].sales_order_item, line.name, d.items[0].result)
		self.assertEqual(flt(d.items[0].reserve_qty), 0.5)
		d._submit()
		sre = frappe.db.get_value("Stock Upload Item", d.items[0].name, "stock_reservation_entry")
		self.assertTrue(sre)
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", sre, ["voucher_detail_no", "reserved_qty"]),
			(line.name, 0.5))

	def test_other_items_keep_the_length_rule(self):
		line = _open_weight_only_line()
		if not line:
			self.skipTest("no open order line of a weight-only item on this copy")
		line = line[0]
		with patch("madhav.madhav.utils.weight_only.is_weight_only", return_value=False):
			d = frappe.new_doc("Stock Upload")
			d.company, d.posting_date, d.branch, d.cost_center = COMPANY, nowdate(), sc.BRANCH, sc.COST_CENTER
			d.append("items", {"item_code": line.item_code, "qty": 0.5, "warehouse": _warehouse(), "rate": 52000,
				"sales_order": line.sales_order})
			d.plan_rows()
		self.assertFalse(d.items[0].sales_order_item)
		self.assertIn("no line", d.items[0].result)
