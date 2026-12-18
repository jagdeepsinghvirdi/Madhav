"""MAD-220 (15 Dec 2026): scrap valued at its sale rate on the Manufacture Stock Entry.

``TestValuation`` builds Manufacture entries in memory from real items and warehouses (nothing is
saved) and runs Madhav's Stock Entry validate. ``TestOnLocalData`` copies real Manufacture entries
of the site it runs on (the local production copy), saves and submits them, cancels and amends,
inside a savepoint that is rolled back; each test skips when the data has nothing fitting.
"""
import datetime
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, getdate

from madhav.doc_events import stock_entry as se_events
from madhav.madhav.utils import scrap_sale_rate as ssr

MOD = "madhav.madhav.utils.scrap_sale_rate"
COMPANY = ssr.COMPANY
RM, FG, SCRAP, SCRAP2, MELTING = "RM000178", "FG001813", "SC000002", "SC000001", "SC000006"
RM_WH, FG_WH, SCRAP_WH = "Raw Material RD - MUPL", "Finished Goods RD - MUPL", "Scrap RD - MUPL"
START = datetime.date(2026, 12, 1)


def _sale(rate, item=SCRAP):
	return frappe._dict(rate=rate, invoice="SINV-TEST", posting_date=datetime.date(2026, 11, 28), item_code=item)


def _settings(start=START, mapping=None):
	return patch(f"{MOD}.get_settings", return_value=(start, mapping or {}))


ROLLING, FABRICATION = "Rolling Division", "Fabrication/Galvanization"


def _manufacture(scrap=((SCRAP, 0.14),), rm_qty=2.87, rm_rate=54046.83, fg_qty=2.669, posting_date="2026-12-11",
	company=COMPANY, additional=0, purpose="Manufacture", branch=None, header_branch=None):
	"""``branch`` goes on every row (as the Finish Work Order posts it: rows only, header empty)."""
	se = frappe.new_doc("Stock Entry")
	se.update({"purpose": purpose, "stock_entry_type": purpose, "company": company, "posting_date": posting_date,
		"posting_time": "10:00:00", "set_posting_time": 1})
	if header_branch:
		se.branch = header_branch
	se.append("items", {"item_code": RM, "s_warehouse": RM_WH, "qty": rm_qty, "transfer_qty": rm_qty,
		"conversion_factor": 1, "uom": "Tonne", "stock_uom": "Tonne", "basic_rate": rm_rate})
	for item, qty in scrap:
		se.append("items", {"item_code": item, "t_warehouse": SCRAP_WH, "qty": qty, "transfer_qty": qty,
			"conversion_factor": 1, "uom": "Tonne", "stock_uom": "Tonne", "is_scrap_item": 1})
	se.append("items", {"item_code": FG, "t_warehouse": FG_WH, "qty": fg_qty, "transfer_qty": fg_qty,
		"conversion_factor": 1, "uom": "Tonne", "stock_uom": "Tonne", "is_finished_item": 1})
	if branch:
		for d in se.items:
			d.branch = branch
	if additional:
		account = frappe.db.get_value("Account", {"company": COMPANY, "is_group": 0, "root_type": "Expense"}, "name")
		se.append("additional_costs", {"expense_account": account, "description": "Labour", "amount": additional,
			"base_amount": additional, "exchange_rate": 1})
	return se


def _validate(se):
	"""Madhav's Stock Entry validate (doc_events), as the hook runs it after ERPNext's."""
	se_events.validate(se, "validate")
	return se


def _rows(se):
	return {(d.item_code, d.idx): d for d in se.items}


def _row(se, item):
	return next(d for d in se.items if d.item_code == item)


class TestPreviousMonth(unittest.TestCase):
	def test_boundaries(self):
		self.assertEqual(ssr.previous_month("2026-12-15"), (getdate("2026-11-01"), getdate("2026-11-30")))
		self.assertEqual(ssr.previous_month("2026-12-01"), (getdate("2026-11-01"), getdate("2026-11-30")))
		self.assertEqual(ssr.previous_month("2027-01-31"), (getdate("2026-12-01"), getdate("2026-12-31")))
		self.assertEqual(ssr.previous_month("2027-03-01"), (getdate("2027-02-01"), getdate("2027-02-28")))


class TestSettings(unittest.TestCase):
	def test_off_when_fields_not_installed_or_date_empty(self):
		meta = frappe._dict(has_field=lambda f: False)
		with patch.object(ssr.frappe, "get_meta", return_value=meta):
			self.assertEqual(ssr.get_settings(), (None, {}))
		meta = frappe._dict(has_field=lambda f: True)
		with patch.object(ssr.frappe, "get_meta", return_value=meta), \
			patch.object(ssr.frappe, "get_cached_doc", return_value=frappe._dict({ssr.START_FIELD: None})):
			self.assertEqual(ssr.get_settings(), (None, {}))

	def test_mapping_defaults_to_the_scrap_item(self):
		settings = frappe._dict({
			ssr.START_FIELD: "2026-12-01",
			ssr.TABLE_FIELD: [frappe._dict(scrap_item=SCRAP2, price_item=MELTING), frappe._dict(scrap_item=SCRAP, price_item=None)],
		})
		with patch.object(ssr.frappe, "get_meta", return_value=frappe._dict(has_field=lambda f: True)), \
			patch.object(ssr.frappe, "get_cached_doc", return_value=settings):
			self.assertEqual(ssr.get_settings(), (START, {SCRAP2: MELTING, SCRAP: SCRAP}))

	def test_fixture_fields_and_child_doctype(self):
		import json
		import os

		root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(ssr.__file__))))
		fields = {f["fieldname"]: f for f in json.load(open(os.path.join(root, "madhav", "fixtures", "custom_field.json")))
			if f["dt"] == "Manufacturing Settings"}
		self.assertEqual(fields[ssr.START_FIELD]["fieldtype"], "Date")
		self.assertEqual(fields[ssr.TABLE_FIELD]["fieldtype"], "Table")
		self.assertEqual(fields[ssr.TABLE_FIELD]["options"], "Scrap Sale Rate Item")
		self.assertEqual(fields["madhav_scrap_sale_rate_section"]["insert_after"], "overproduction_percentage_for_work_order")
		child = json.load(open(os.path.join(root, "madhav", "madhav", "doctype", "scrap_sale_rate_item", "scrap_sale_rate_item.json")))
		self.assertEqual(child["istable"], 1)
		self.assertEqual([f["fieldname"] for f in child["fields"] if f["fieldtype"] == "Link"], ["scrap_item", "price_item"])


class TestValuation(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self._log = frappe.local.message_log
		frappe.local.message_log = []
		self._mute = frappe.flags.mute_messages
		frappe.flags.mute_messages = False
		frappe.flags.pop("madhav_scrap_sale_rate_messages", None)

	def tearDown(self):
		frappe.local.message_log = self._log
		frappe.flags.mute_messages = self._mute

	def _today(self, **kw):
		"""Today's behaviour: the setting off."""
		with _settings(start=None):
			return _validate(_manufacture(**kw))

	def test_setting_off_keeps_the_split_by_weight(self):
		se = self._today()
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, _row(se, FG).basic_rate, places=6)
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, flt(2.87 * 54046.83, 2) / (2.669 + 0.14), places=4)

	def test_scrap_at_last_sale_rate_and_fg_takes_the_rest(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(38800.0)) as sale:
			se = _validate(_manufacture())
		sale.assert_called_once_with(SCRAP, COMPANY, "2026-12-11")
		rm_cost = flt(2.87 * 54046.83, 2)
		scrap, fg = _row(se, SCRAP), _row(se, FG)
		self.assertEqual(scrap.basic_rate, 38800.0)
		self.assertAlmostEqual(scrap.amount, 0.14 * 38800, places=2)
		self.assertAlmostEqual(scrap.valuation_rate, 38800.0, places=6)
		self.assertAlmostEqual(fg.amount, rm_cost - 0.14 * 38800, places=2)
		self.assertAlmostEqual(fg.valuation_rate, (rm_cost - 0.14 * 38800) / 2.669, places=2)
		# value in = value out
		self.assertAlmostEqual(se.total_incoming_value, se.total_outgoing_value, places=2)
		self.assertAlmostEqual(se.value_difference, 0, places=2)
		self.assertEqual(frappe.local.message_log, [])

	def test_finished_good_is_lower_than_the_inputs_by_the_scrap_value(self):
		today = self._today(additional=5000)
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(38800.0)):
			new = _validate(_manufacture(additional=5000))
		inputs = new.total_outgoing_value + new.total_additional_costs
		self.assertAlmostEqual(_row(new, FG).amount, inputs - 0.14 * 38800, places=2)
		# additional costs go on the finished good only, scrap stays at its sale value
		self.assertAlmostEqual(_row(new, FG).additional_cost, 5000, places=2)
		self.assertEqual(flt(_row(new, SCRAP).additional_cost), 0)
		self.assertAlmostEqual(new.total_incoming_value, inputs, places=2)
		self.assertAlmostEqual(today.total_incoming_value, new.total_incoming_value, places=2)
		# compared with today: what scrap no longer carries, the finished good does
		moved = _row(today, SCRAP).amount - _row(new, SCRAP).amount
		self.assertAlmostEqual(_row(new, FG).amount - _row(today, FG).amount, moved, places=2)

	def test_no_sale_last_month_keeps_todays_rate_with_a_message(self):
		today = self._today()
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=None):
			se = _validate(_manufacture())
		for item in (SCRAP, FG):
			self.assertAlmostEqual(_row(se, item).basic_rate, _row(today, item).basic_rate, places=6)
			self.assertAlmostEqual(_row(se, item).amount, _row(today, item).amount, places=2)
		self.assertEqual(len(frappe.local.message_log), 1)
		msg = frappe.local.message_log[0]
		self.assertIn(SCRAP, msg["message"])
		self.assertIn("Nov 2026", msg["message"])
		self.assertEqual(msg.get("indicator"), "orange")
		self.assertFalse(msg.get("raise_exception"))

	def test_message_once_per_request(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=None):
			se = _manufacture()
			_validate(se)
			_validate(se)
		self.assertEqual(len(frappe.local.message_log), 1)

	def test_mapping_uses_the_other_items_sale(self):
		with _settings(mapping={SCRAP2: MELTING}), \
			patch(f"{MOD}.last_sale_rate", side_effect=lambda item, *a: _sale(38800.0, item) if item == MELTING else None) as sale:
			se = _validate(_manufacture(scrap=((SCRAP2, 0.2),)))
		sale.assert_called_once_with(MELTING, COMPANY, "2026-12-11")
		self.assertEqual(_row(se, SCRAP2).basic_rate, 38800.0)

	def test_mixed_rows_priced_and_not(self):
		today = self._today(scrap=((SCRAP, 0.14), (SCRAP2, 0.1)))
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=lambda item, *a: _sale(38800.0) if item == SCRAP else None):
			se = _validate(_manufacture(scrap=((SCRAP, 0.14), (SCRAP2, 0.1))))
		self.assertEqual(_row(se, SCRAP).basic_rate, 38800.0)
		# the row without a sale keeps exactly today's rate
		self.assertAlmostEqual(_row(se, SCRAP2).basic_rate, _row(today, SCRAP2).basic_rate, places=6)
		self.assertAlmostEqual(se.total_incoming_value, se.total_outgoing_value, places=2)
		self.assertAlmostEqual(_row(se, FG).amount, se.total_outgoing_value - _row(se, SCRAP).amount - _row(se, SCRAP2).amount, places=2)
		self.assertIn(SCRAP2, frappe.local.message_log[0]["message"])

	def test_not_applied_before_start_other_company_or_purpose(self):
		for kw in ({"posting_date": add_days(START, -1)}, {"company": "Some Other Company"}):
			today = self._today(**kw)
			with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(38800.0)) as sale:
				se = _validate(_manufacture(**kw))
			sale.assert_not_called()
			self.assertAlmostEqual(_row(se, SCRAP).basic_rate, _row(today, SCRAP).basic_rate, places=6)
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(38800.0)) as sale:
			self.assertFalse(ssr.applies(_manufacture(purpose="Repack"), START))
		sale.assert_not_called()

	def test_start_date_itself_applies(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(38800.0)):
			se = _validate(_manufacture(posting_date=START))
		self.assertEqual(_row(se, SCRAP).basic_rate, 38800.0)

	def test_scrap_worth_more_than_the_inputs_keeps_todays_rates(self):
		today = self._today()
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(5_000_000.0)):
			se = _validate(_manufacture())
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, _row(today, SCRAP).basic_rate, places=6)
		self.assertAlmostEqual(_row(se, FG).basic_rate, _row(today, FG).basic_rate, places=6)
		self.assertIn("worth more", frappe.local.message_log[0]["message"])

	def test_manual_rate_on_scrap_is_left_alone(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=_sale(38800.0)) as sale:
			se = _manufacture()
			_row(se, SCRAP).set_basic_rate_manually = 1
			_row(se, SCRAP).basic_rate = 12345
			_validate(se)
		sale.assert_not_called()

	def test_no_scrap_rows_no_lookup(self):
		with _settings(), patch(f"{MOD}.last_sale_rate") as sale:
			se = _validate(_manufacture(scrap=()))
		sale.assert_not_called()
		self.assertAlmostEqual(_row(se, FG).amount, flt(2.87 * 54046.83, 2), places=2)

	def test_error_keeps_todays_rates(self):
		today = self._today()
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=RuntimeError("boom")), \
			patch.object(ssr.frappe, "log_error") as log:
			se = _validate(_manufacture())
		log.assert_called_once()
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, _row(today, SCRAP).basic_rate, places=6)
		self.assertAlmostEqual(_row(se, FG).basic_rate, _row(today, FG).basic_rate, places=6)


class TestBranch(unittest.TestCase):
	"""MAD-220/223 (team 17 Dec): "it should check the rate of that particular branch"."""

	def setUp(self):
		frappe.set_user("Administrator")
		self._log = frappe.local.message_log
		frappe.local.message_log = []
		self._mute = frappe.flags.mute_messages
		frappe.flags.mute_messages = False
		frappe.flags.pop("madhav_scrap_sale_rate_messages", None)

	def tearDown(self):
		frappe.local.message_log = self._log
		frappe.flags.mute_messages = self._mute

	@staticmethod
	def _by_branch(rates):
		"""last_sale_rate stand-in: {branch or None: rate}; a branch missing from it has no sale."""
		def fake(item, company, posting_date, branch=None):
			if branch not in rates:
				return None
			return frappe._dict(rate=rates[branch], invoice=f"SINV-{branch or 'ALL'}",
				posting_date=datetime.date(2026, 11, 28), item_code=item, branch=branch)
		return fake

	def test_rate_of_the_rows_branch(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=self._by_branch(
			{ROLLING: 35000.0, FABRICATION: 38000.0, None: 38000.0})) as sale:
			se = _validate(_manufacture(branch=ROLLING))
		self.assertEqual(_row(se, SCRAP).basic_rate, 35000.0)
		sale.assert_called_once_with(SCRAP, COMPANY, "2026-12-11", branch=ROLLING)
		self.assertAlmostEqual(se.total_incoming_value, se.total_outgoing_value, places=2)
		self.assertEqual(frappe.local.message_log, [])

	def test_header_branch_when_the_row_has_none(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=self._by_branch(
			{ROLLING: 35000.0, FABRICATION: 38000.0, None: 38000.0})):
			se = _validate(_manufacture(header_branch=FABRICATION))
		self.assertEqual(_row(se, SCRAP).basic_rate, 38000.0)

	def test_row_branch_wins_over_the_header(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=self._by_branch(
			{ROLLING: 35000.0, FABRICATION: 38000.0, None: 38000.0})):
			se = _validate(_manufacture(branch=ROLLING, header_branch=FABRICATION))
		self.assertEqual(_row(se, SCRAP).basic_rate, 35000.0)

	def test_branch_without_a_sale_falls_back_to_the_company_with_a_message(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=self._by_branch(
			{FABRICATION: 38000.0, None: 38239.09})) as sale:
			se = _validate(_manufacture(branch=ROLLING))
		self.assertEqual(_row(se, SCRAP).basic_rate, 38239.09)
		self.assertEqual([c.kwargs.get("branch") for c in sale.call_args_list], [ROLLING, None])
		self.assertEqual(len(frappe.local.message_log), 1)
		msg = frappe.local.message_log[0]
		self.assertIn(ROLLING, msg["message"])
		self.assertIn("whole company", msg["message"])
		self.assertIn("SINV-ALL", msg["message"])
		self.assertIn("Nov 2026", msg["message"])
		self.assertFalse(msg.get("raise_exception"))

	def test_no_sale_anywhere_keeps_todays_rate(self):
		with _settings(start=None):
			today = _validate(_manufacture(branch=ROLLING))
		frappe.local.message_log = []
		with _settings(), patch(f"{MOD}.last_sale_rate", return_value=None):
			se = _validate(_manufacture(branch=ROLLING))
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, _row(today, SCRAP).basic_rate, places=6)
		self.assertEqual(len(frappe.local.message_log), 1)
		self.assertIn("usual rate", frappe.local.message_log[0]["message"])

	def test_two_scrap_rows_two_branches(self):
		with _settings(), patch(f"{MOD}.last_sale_rate", side_effect=self._by_branch(
			{ROLLING: 35000.0, FABRICATION: 38000.0, None: 38000.0})):
			se = _manufacture(scrap=((SCRAP, 0.14), (SCRAP2, 0.05)), branch=ROLLING)
			_row(se, SCRAP2).branch = FABRICATION
			_validate(se)
		self.assertEqual(_row(se, SCRAP).basic_rate, 35000.0)
		self.assertEqual(_row(se, SCRAP2).basic_rate, 38000.0)
		self.assertAlmostEqual(se.total_incoming_value, se.total_outgoing_value, places=2)

	def test_mapping_with_branch(self):
		with _settings(mapping={SCRAP2: MELTING}), patch(f"{MOD}.last_sale_rate", side_effect=self._by_branch(
			{ROLLING: 33000.0, None: 36000.0})) as sale:
			se = _validate(_manufacture(scrap=((SCRAP2, 0.2),), branch=ROLLING))
		sale.assert_called_once_with(MELTING, COMPANY, "2026-12-11", branch=ROLLING)
		self.assertEqual(_row(se, SCRAP2).basic_rate, 33000.0)


def _expected_branch_rate(item, posting_date, branch):
	"""Independent of the code under test: last invoice of the previous month with a row of the
	item in the branch (row branch, else invoice branch); those rows' base net / stock qty."""
	first = getdate(posting_date).replace(day=1)
	prev_last = add_days(first, -1)
	inv = frappe.db.sql(
		"""select si.name from `tabSales Invoice` si join `tabSales Invoice Item` i on i.parent = si.name
		where si.docstatus = 1 and si.is_return = 0 and ifnull(si.is_debit_note, 0) = 0 and si.company = %(c)s
			and i.item_code = %(item)s and i.stock_qty > 0 and i.base_net_amount > 0
			and ifnull(i.branch, si.branch) = %(b)s and si.posting_date between %(f)s and %(t)s
		order by si.posting_date desc, si.posting_time desc, si.creation desc limit 1""",
		{"c": COMPANY, "item": item, "b": branch, "f": prev_last.replace(day=1), "t": prev_last},
	)
	if not inv:
		return None, None
	amount, qty = frappe.db.sql(
		"""select sum(i.base_net_amount), sum(i.stock_qty) from `tabSales Invoice Item` i
		join `tabSales Invoice` si on si.name = i.parent
		where i.parent = %s and i.item_code = %s and i.stock_qty > 0 and i.base_net_amount > 0
			and ifnull(i.branch, si.branch) = %s""",
		(inv[0][0], item, branch),
	)[0]
	return flt(amount) / flt(qty), inv[0][0]


class TestBranchOnLocalData(unittest.TestCase):
	"""last_sale_rate on the local production copy: SC000002 was sold by both branches in Aug 2026
	(Rolling 4 rows, Fabrication 27), at different rates."""

	def _month_with_both(self):
		row = frappe.db.sql(
			"""select date_format(si.posting_date, '%%Y-%%m-01') m
			from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
			where si.docstatus = 1 and si.is_return = 0 and si.company = %s and sii.item_code = %s
				and sii.stock_qty > 0 and sii.base_net_amount > 0
			group by 1 having count(distinct coalesce(sii.branch, si.branch)) > 1
			order by 1 desc limit 1""",
			(COMPANY, SCRAP),
		)
		if not row:
			self.skipTest("no month where both branches sold SC000002")
		return add_days(frappe.utils.add_months(getdate(row[0][0]), 1), 14)

	def test_each_branch_its_own_rate(self):
		posting = self._month_with_both()
		rates = {}
		for branch in (ROLLING, FABRICATION):
			sale = ssr.last_sale_rate(SCRAP, COMPANY, posting, branch=branch)
			expected, invoice = _expected_branch_rate(SCRAP, posting, branch)
			self.assertTrue(sale)
			self.assertEqual(sale.invoice, invoice)
			self.assertAlmostEqual(sale.rate, expected, places=4)
			self.assertEqual(sale.branch, branch)
			rates[branch] = sale.rate
		self.assertNotAlmostEqual(rates[ROLLING], rates[FABRICATION], places=0)
		# without a branch: the whole company's last sale, as before
		self.assertAlmostEqual(ssr.last_sale_rate(SCRAP, COMPANY, posting).rate, _expected_sale_rate(SCRAP, posting), places=4)

	def test_branch_without_a_sale_falls_back(self):
		# Rolling sold no SC000002 after Aug 2026; Fabrication sold it every month.
		last_rolling = frappe.db.sql(
			"""select max(si.posting_date) from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
			where si.docstatus = 1 and si.is_return = 0 and si.company = %s and sii.item_code = %s
				and coalesce(sii.branch, si.branch) = %s""",
			(COMPANY, SCRAP, ROLLING),
		)[0][0]
		if not last_rolling:
			self.skipTest("Rolling never sold SC000002")
		posting = add_days(frappe.utils.add_months(getdate(last_rolling).replace(day=1), 2), 9)
		if not _expected_sale_rate(SCRAP, posting):
			self.skipTest("no company sale in that month")
		self.assertIsNone(ssr.last_sale_rate(SCRAP, COMPANY, posting, branch=ROLLING))
		sale, fell_back = ssr.branch_sale_rate(SCRAP, COMPANY, posting, ROLLING)
		self.assertTrue(fell_back)
		self.assertAlmostEqual(sale.rate, _expected_sale_rate(SCRAP, posting), places=4)
		sale, fell_back = ssr.branch_sale_rate(SCRAP, COMPANY, posting, FABRICATION)
		self.assertFalse(fell_back)


def _expected_sale_rate(item, posting_date):
	"""Independent of the code under test: last invoice of the previous month, base net / stock qty."""
	first = getdate(posting_date).replace(day=1)
	prev_last = add_days(first, -1)
	rows = frappe.db.sql(
		"""select sum(sii.base_net_amount) / sum(sii.stock_qty)
		from `tabSales Invoice Item` sii
		where sii.item_code = %(item)s and sii.stock_qty > 0 and sii.base_net_amount > 0 and sii.parent = (
			select si.name from `tabSales Invoice` si join `tabSales Invoice Item` i on i.parent = si.name
			where si.docstatus = 1 and si.is_return = 0 and ifnull(si.is_debit_note, 0) = 0 and si.company = %(company)s
				and i.item_code = %(item)s and i.stock_qty > 0 and i.base_net_amount > 0
				and si.posting_date between %(f)s and %(t)s
			order by si.posting_date desc, si.posting_time desc, si.creation desc limit 1)""",
		{"item": item, "company": COMPANY, "f": prev_last.replace(day=1), "t": prev_last},
	)
	return flt(rows[0][0]) if rows and rows[0][0] else None


def _can_post_again(se):
	"""A copy posted at the entry's own time takes its raw-material batches a second time: each
	batch must hold that much more at every point from then on, or the copy is refused as a
	negative batch. (Since the 16 Dec clean-ups the newest entries' batches are used up, e.g.
	MUBT-14757 of MUST26-11389.) Its Work Order must also have room for the copy's output
	(MFG-WO-2026-05276 is done: 17.06 made of 17)."""
	if se.work_order:
		wo = frappe.db.get_value("Work Order", se.work_order, ["qty", "produced_qty"], as_dict=True)
		pct = flt(frappe.db.get_single_value("Manufacturing Settings", "overproduction_percentage_for_work_order"))
		if not wo or flt(wo.produced_qty) + flt(se.fg_completed_qty) > flt(wo.qty) * (1 + pct / 100) + 1e-6:
			return False
	ts = frappe.db.get_value("Stock Ledger Entry", {"voucher_no": se.name, "is_cancelled": 0}, "min(posting_datetime)")
	for d in se.items:
		if not (d.s_warehouse and d.serial_and_batch_bundle):
			continue
		for e in frappe.get_all("Serial and Batch Entry", {"parent": d.serial_and_batch_bundle}, ["batch_no", "qty"]):
			running, low = 0.0, None
			for r in frappe.db.sql(
				"""select sbe.qty, sle.posting_datetime from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				where sbe.batch_no = %s and sle.warehouse = %s and sle.is_cancelled = 0
				order by sle.posting_datetime, sle.creation""",
				(e.batch_no, d.s_warehouse), as_dict=True,
			):
				running += flt(r.qty)
				if r.posting_datetime >= ts:
					low = running if low is None else min(low, running)
			if low is None or low < abs(flt(e.qty)) - 1e-6:
				return False
	return True


def _source_entry(scrap_items, max_scrap_rows=None):
	"""Latest submitted Manufacture entry of the company with exactly these scrap items, whose
	raw-material batches can be taken again."""
	names = frappe.db.sql_list(
		"""select se.name from `tabStock Entry` se
		where se.purpose = 'Manufacture' and se.docstatus = 1 and se.company = %s
		order by se.posting_date desc, se.creation desc limit 200""",
		COMPANY,
	)
	for name in names:
		items = sorted(frappe.get_all("Stock Entry Detail", {"parent": name, "is_scrap_item": 1}, pluck="item_code"))
		if items == sorted(scrap_items):
			se = frappe.get_doc("Stock Entry", name)
			if _can_post_again(se):
				return se
	return None


def _copy(src, drop_scrap=False):
	se = frappe.copy_doc(src)
	se.docstatus = 0
	se.set_posting_time = 1
	se.posting_date, se.posting_time = src.posting_date, src.posting_time
	if drop_scrap:
		se.items = [d for d in se.items if not d.is_scrap_item]
	for d in se.items:
		d.docstatus = 0
		d.serial_and_batch_bundle = None
		d.use_serial_batch_fields = 1
		if d.is_finished_item:
			d.batch_no = None
	return se


def _sle(voucher):
	return {
		r.item_code: r
		for r in frappe.get_all("Stock Ledger Entry", {"voucher_no": voucher, "is_cancelled": 0},
			["item_code", "actual_qty", "incoming_rate", "stock_value_difference"])
	}


def _balanced(test, se):
	se.reload()
	test.assertAlmostEqual(se.total_incoming_value, se.total_outgoing_value, places=2)
	sles = frappe.get_all("Stock Ledger Entry", {"voucher_no": se.name, "is_cancelled": 0}, pluck="stock_value_difference")
	test.assertTrue(sles)
	test.assertAlmostEqual(sum(sles), 0, places=2)
	gl = frappe.db.sql("select sum(debit), sum(credit) from `tabGL Entry` where voucher_no = %s and is_cancelled = 0", se.name)[0]
	test.assertAlmostEqual(flt(gl[0]), flt(gl[1]), places=2)


class TestOnLocalData(unittest.TestCase):
	def setUp(self):
		import madhav.hooks  # noqa: F401  (the web workers load the patches)

		frappe.set_user("Administrator")
		frappe.db.savepoint("scrap_sale_rate")
		self._mute = frappe.flags.mute_messages
		frappe.flags.mute_messages = False
		self._log = frappe.local.message_log
		frappe.local.message_log = []
		frappe.flags.pop("madhav_scrap_sale_rate_messages", None)

	def tearDown(self):
		frappe.db.rollback(save_point="scrap_sale_rate")
		# ERPNext's per-request caches (get_serial_from_sabb, is_repack_entry, ...) are keyed by
		# names the rollback hands out again (MUST26-11466, SABB-...): a web request starts
		# with them empty, so the next test does too. Without this, a copy posted after
		# test_cancel_and_amend took its raw material at 0.
		cache = getattr(frappe.local, "request_cache", None)
		if cache is not None:
			cache.clear()
		frappe.flags.mute_messages = self._mute
		frappe.local.message_log = self._log

	def _post(self, se, start=None, mapping=None):
		start = start or getdate(se.posting_date)
		with _settings(start=start, mapping=mapping):
			se.insert()
			se.submit()
		return se

	def test_real_entry_scrap_at_last_sale_and_ledger_balances(self):
		src = _source_entry([SCRAP])
		if not src:
			self.skipTest("no Manufacture entry with one FG cutting scrap row")
		rate = _expected_sale_rate(SCRAP, src.posting_date)
		if not rate:
			self.skipTest("no sale of the scrap in the month before the entry")
		# MAD-220/223: the branch's own sale when there is one (live: Rolling sold no SC000002
		# after Aug 2026, so a Rolling entry takes the company's, with a message)
		branch = _row(src, SCRAP).branch or src.branch
		branch_rate = branch and _expected_branch_rate(SCRAP, src.posting_date, branch)[0]
		rate = branch_rate or rate
		se = self._post(_copy(src))
		_balanced(self, se)
		sle = _sle(se.name)
		scrap_row, fg_row = _row(se, SCRAP), next(d for d in se.items if d.is_finished_item)
		rm_value = -sum(r.stock_value_difference for r in sle.values() if r.actual_qty < 0)
		self.assertAlmostEqual(scrap_row.basic_rate, rate, places=4)
		self.assertAlmostEqual(sle[SCRAP].incoming_rate, rate, places=4)
		self.assertAlmostEqual(sle[SCRAP].stock_value_difference, flt(scrap_row.transfer_qty * rate, 2), places=2)
		# the finished good is lower than the inputs by the scrap value
		self.assertAlmostEqual(sle[fg_row.item_code].stock_value_difference, rm_value - flt(scrap_row.transfer_qty * rate, 2), places=2)
		# the same copy today (setting off): scrap at the finished good's rate, as posted
		# (2 places: the two rates are rounded separately, MUST26-11437 46165.907095 / 46165.906950)
		self.assertAlmostEqual(_row(src, SCRAP).basic_rate, next(d for d in src.items if d.is_finished_item).basic_rate, places=2)
		if branch and not branch_rate:
			self.assertEqual(len(frappe.local.message_log), 1)
			self.assertIn("whole company", frappe.local.message_log[0]["message"])
			self.assertIn(branch, frappe.local.message_log[0]["message"])
		else:
			self.assertEqual(frappe.local.message_log, [])

	def test_real_entry_with_a_scrap_not_sold_last_month(self):
		"""MUST26-11162 kind: FG cutting scrap (sold in Nov) and RM cutting scrap (not sold in Nov)."""
		src = _source_entry([SCRAP2, SCRAP])
		if not src:
			self.skipTest("no Manufacture entry with RM and FG cutting scrap")
		if _expected_sale_rate(SCRAP2, src.posting_date) or not _expected_sale_rate(SCRAP, src.posting_date):
			self.skipTest("sales of the month before don't fit")
		shown = []
		with patch(f"{MOD}._message", side_effect=lambda doc, text: shown.append(text)):
			se = self._post(_copy(src))
		_balanced(self, se)
		old_rate = _row(src, SCRAP2).basic_rate
		self.assertAlmostEqual(_row(se, SCRAP2).basic_rate, old_rate, places=4)  # today's rate
		branch = _row(src, SCRAP).branch or src.branch
		branch_rate = branch and _expected_branch_rate(SCRAP, src.posting_date, branch)[0]
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, branch_rate or _expected_sale_rate(SCRAP, src.posting_date), places=4)
		self.assertTrue(shown)
		kept = " ".join(t for t in shown if "usual rate" in t)
		self.assertIn(SCRAP2, kept)
		self.assertNotIn(SCRAP + "<", kept)
		if branch and not branch_rate:
			self.assertIn(SCRAP + "<", " ".join(t for t in shown if "whole company" in t))

	def test_real_entry_mapped_to_melting_scrap(self):
		src = _source_entry([SCRAP2, SCRAP])
		rate = src and _expected_sale_rate(MELTING, src.posting_date)
		if not rate:
			self.skipTest("no fitting entry or no Melting Scrap sale")
		branch = _row(src, SCRAP2).branch or src.branch
		rate = (branch and _expected_branch_rate(MELTING, src.posting_date, branch)[0]) or rate
		se = self._post(_copy(src), mapping={SCRAP2: MELTING})
		_balanced(self, se)
		self.assertAlmostEqual(_row(se, SCRAP2).basic_rate, rate, places=4)

	def test_setting_off_or_entry_before_start_unchanged(self):
		src = _source_entry([SCRAP])
		if not src:
			self.skipTest("no Manufacture entry with one FG cutting scrap row")
		se = self._post(_copy(src), start=add_days(src.posting_date, 1))
		self.assertAlmostEqual(_row(se, SCRAP).basic_rate, _row(src, SCRAP).basic_rate, places=4)
		# 2 places: the finished good's rate is worked out again (a rupee rate per tonne;
		# 46165.907095 against 46165.906950 posted on MUST26-11437)
		self.assertAlmostEqual(next(d for d in se.items if d.is_finished_item).basic_rate,
			next(d for d in src.items if d.is_finished_item).basic_rate, places=2)
		_balanced(self, se)

	def test_cancel_and_amend(self):
		src = _source_entry([SCRAP])
		rate = src and _expected_sale_rate(SCRAP, src.posting_date)
		if not rate:
			self.skipTest("no fitting entry")
		branch = _row(src, SCRAP).branch or src.branch
		rate = (branch and _expected_branch_rate(SCRAP, src.posting_date, branch)[0]) or rate
		se = self._post(_copy(src))
		# Cancel clears the rows' batch; the amendment takes the same batches again (as _copy
		# does), not a batch ERPNext would pick at that back date and a later entry used up.
		used = {d.idx: d.batch_no for d in se.items if not d.is_finished_item}
		with _settings(start=getdate(se.posting_date)):
			se.cancel()
		self.assertEqual(frappe.get_all("Stock Ledger Entry", {"voucher_no": se.name, "is_cancelled": 0}), [])
		amended = frappe.copy_doc(se)
		amended.amended_from = se.name
		amended.docstatus = 0
		for d in amended.items:
			d.docstatus = 0
			d.serial_and_batch_bundle = None
			d.use_serial_batch_fields = 1
			if d.is_finished_item:
				d.batch_no = None
			else:
				d.batch_no = used.get(d.idx)
		self._post(amended, start=getdate(se.posting_date))
		self.assertAlmostEqual(_row(amended, SCRAP).basic_rate, rate, places=4)
		_balanced(self, amended)

	def test_posted_entry_is_not_revalued(self):
		src = _source_entry([SCRAP])
		if not src:
			self.skipTest("no Manufacture entry with one FG cutting scrap row")
		before = {d.name: d.basic_rate for d in src.items}
		with _settings(start=add_days(src.posting_date, -40)), patch(f"{MOD}.last_sale_rate", return_value=_sale(1.0)) as sale:
			ssr.apply_scrap_sale_rate(src)
		sale.assert_not_called()
		self.assertEqual({d.name: d.basic_rate for d in src.items}, before)

	def test_work_order_without_scrap(self):
		src = _source_entry([SCRAP])
		if not src:
			self.skipTest("no Manufacture entry")
		with patch(f"{MOD}.last_sale_rate") as sale:
			se = self._post(_copy(src, drop_scrap=True))
		sale.assert_not_called()
		_balanced(self, se)
		fg = next(d for d in se.items if d.is_finished_item)
		self.assertAlmostEqual(fg.amount, se.total_outgoing_value, places=2)
