"""MAD-247: the processing charge of trading material (team's table, 22 Dec 2026).

The master is filled by the patch from the team's table inside each test and rolled back, so rows
the team has changed since do not matter here."""

import unittest

import frappe

from madhav.madhav.utils import trading_charge as tc
from madhav.patches.v1_0 import mad247_trading_processing_charge as patch

JB, MODERN, NEELKANTH, ECO, DASMESH = "RAW00110", "RAW00057", "RAW00058", "RAW00127", "RAW00042"
DATE = "2026-12-22"

# every row of the table, written out by hand: supplier, item name, charge
TABLE = [
	(JB, "A 40X40X5 MS TESTED IR", 5300),
	(JB, "A 90X90X8 MS TESTED IR", 5300),
	(JB, "A 65X65X6 HT TESTED", 5300 + 4950),
	(JB, "A 100X100X8 MS TESTED IR", 5500),
	(JB, "A 100X100X8 HT TESTED", 5500 + 4950),
	(JB, "A 110X110X10 MS TESTED IR", 5700),
	(JB, "A 110X110X10 HT TESTED", 5700 + 4950),
	(JB, "UA 45X30X5 MS TESTED IR", 5300 + 1500),
	(JB, "UA 45X30X4 HT TESTED", 5300 + 1500 + 4950),
	(MODERN, "A 40X40X5 MS TESTED IR", 5300),
	(MODERN, "A 65X65X6 MS TESTED IR", 5300),
	(MODERN, "A 45X45X5 HT TESTED", 5300 + 4500),
	(MODERN, "A 40X40X5 HT TESTED", 5300 + 4500),
	(MODERN, "A 35X35X4 MS TESTED IR", 5300 + 1000),
	(MODERN, "A 35X35X5 MS TESTED IR", 5300 + 1000),
	(MODERN, "A 35X35X5 HT TESTED", 5300 + 1000 + 4500),
	(MODERN, "A 40X40X4 MS TESTED IR", 5300 + 800),
	(MODERN, "A 50X50X3 MS TESTED IR", 5300 + 800),
	(MODERN, "A 40X40X4 HT TESTED", 5300 + 800 + 4500),
	(MODERN, "A 50X50X3 HT TESTED", 5300 + 800 + 4500),
	(NEELKANTH, "A 45X45X5 MS TESTED IR", 5000),
	(NEELKANTH, "A 75X75X6 HT TESTED", 5000 + 4500),
	(NEELKANTH, "MC 75X40 MS TESTED IR", 5500),
	(NEELKANTH, "MC 100X50 MS TESTED IR", 5500),
	(NEELKANTH, "MC 100X50 HT TESTED", 5500 + 4500),
	(NEELKANTH, "MC 100X50 MS TESTED COPPER", 5500 + 6500),
	(ECO, "A 45X45X5 MS TESTED IR", 4700),
	(ECO, "A 50X50X6 MS TESTED IR", 4700),
	(ECO, "MC 75X40 MS TESTED IR", 5200),
	(ECO, "MC 75X40 MS TESTED COPPER", 5500),
	(DASMESH, "MC 100X50 MS TESTED IR", 5500),
]


def fill_rules():
	"""The team's table as the patch fills it, in place of what is on the site."""
	frappe.db.delete(tc.DOCTYPE)
	return patch.fill_table()


class ChargeCase(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.added, self.left_out = fill_rules()

	def tearDown(self):
		frappe.db.rollback()

	def find(self, supplier, item_name, date=DATE):
		return tc.find_charge(supplier, None, date, item_name=item_name)

	def rule(self, **values):
		return frappe.get_doc(
			{"doctype": tc.DOCTYPE, "supplier": JB, "grade": "E250A", "section": "Angle", **values}
		)


class TestTable(ChargeCase):
	def test_every_row_of_the_table(self):
		self.assertEqual(self.left_out, [])
		self.assertEqual(len(self.added), 23)
		used = set()
		for supplier, item_name, charge in TABLE:
			with self.subTest(supplier=supplier, item=item_name):
				found = self.find(supplier, item_name)
				self.assertEqual(found.charge, charge, found.reason)
				used.add(found.rule)
		self.assertEqual(used, set(self.added), "each of the 23 rows is reached")

	def test_freight_term(self):
		terms = {s: self.find(s, i).freight_term for s, i, _c in TABLE}
		self.assertEqual(terms, {JB: "FOR", MODERN: "EX", NEELKANTH: "EX", ECO: "EX", DASMESH: "EX"})

	def test_the_patch_again_adds_nothing_and_keeps_the_teams_changes(self):
		name = self.added[0]
		frappe.db.set_value(tc.DOCTYPE, name, "charge", 5400)
		frappe.delete_doc(tc.DOCTYPE, self.added[1])
		self.assertEqual(patch.fill_table(), ([], []))
		self.assertEqual(frappe.db.count(tc.DOCTYPE), 22)
		self.assertEqual(frappe.db.get_value(tc.DOCTYPE, name, "charge"), 5400)

	def test_a_supplier_with_another_name_is_left_out(self):
		frappe.db.delete(tc.DOCTYPE)
		frappe.db.set_value("Supplier", MODERN, "supplier_name", "Somebody Else")
		added, left_out = patch.fill_table()
		self.assertEqual((len(added), left_out), (17, ["MODERN"]))


class TestChoice(ChargeCase):
	def test_the_more_specific_size_wins_over_the_range(self):
		self.rule(sizes="45X45", charge=6000).insert()
		self.rule(sizes="45X5", charge=7000).insert()
		self.assertEqual(self.find(JB, "A 50X50X5 MS TESTED IR").charge, 5300)  # range
		self.assertEqual(self.find(JB, "A 45X45X4 MS TESTED IR").charge, 6000)  # size
		self.assertEqual(self.find(JB, "A 45X45X5 MS TESTED IR").charge, 7000)  # size and thickness

	def test_later_valid_from_wins_from_its_date(self):
		self.rule(sizes="40 TO 90", charge=5600, valid_from="2027-01-01").insert()
		self.assertEqual(self.find(JB, "A 50X50X5 MS TESTED IR", "2026-12-31").charge, 5300)
		self.assertEqual(self.find(JB, "A 50X50X5 MS TESTED IR", "2027-01-01").charge, 5600)

	def test_before_valid_from_and_disabled_rules_do_not_count(self):
		found = self.find(JB, "A 50X50X5 MS TESTED IR", "2026-10-31")
		self.assertIsNone(found.charge)
		self.assertIn("valid on this date", found.reason)
		frappe.db.set_value(tc.DOCTYPE, self.find(JB, "A 50X50X5 MS TESTED IR").rule, "disabled", 1)
		self.assertIsNone(self.find(JB, "A 50X50X5 MS TESTED IR").charge)

	def test_two_equal_rules_with_different_charges_give_none(self):
		self.rule(sizes="50 TO 60", charge=9000, valid_from=patch.VALID_FROM).insert()
		found = self.find(JB, "A 55X55X5 MS TESTED IR")
		self.assertIsNone(found.charge)
		self.assertIn("two charges", found.reason)


class TestNothingIsGuessed(ChargeCase):
	def none(self, supplier, item_name, words):
		found = self.find(supplier, item_name)
		self.assertIsNone(found.charge, item_name)
		self.assertIn(words, found.reason)

	def test_unknown_size(self):
		self.none(JB, "A 130X130X10 MS TESTED IR", "size 130X130X10")
		self.none(JB, "A 35X35X5 MS TESTED IR", "size 35X35X5")
		self.none(MODERN, "A 40X40X6 MS TESTED IR", "size 40X40X6")
		self.none(ECO, "A 65X65X6 MS TESTED IR", "size 65X65X6")
		# another unequal angle is not one of the equal sizes 40 to 90
		self.none(JB, "UA 75X50X6 MS TESTED IR", "size 75X50X6")
		self.none(NEELKANTH, "MC 125X65 MS TESTED IR", "size 125")

	def test_unknown_grade(self):
		for item_name in (
			"A 50X50X5", "A 50X50X5 TESTED IR", "A 50X50X5 HT E450 BR", "A 50X50X5 HT ASTM GR-50",
			"A 50X50X5 HT COPPER",
		):
			with self.subTest(item_name):
				self.none(JB, item_name, "grade does not read")
		self.none(ECO, "MC 75X40 HT TESTED", "no charge for E350A Channel")
		self.none(JB, "A 50X50X5 MS TESTED COPPER", "no charge for MS COPPER Angle")

	def test_unknown_section_and_supplier(self):
		self.none(NEELKANTH, "F 50X8 MS TESTED", "do not read")
		self.none(JB, "A  40 To 100", "do not read")
		self.none(DASMESH, "A 110X110X10 MS TESTED IR", "no charge for Angle")
		self.none("RAW00059", "A 50X50X5 MS TESTED IR", "no Trading Processing Charge")


class TestMaster(ChargeCase):
	def test_sizes_that_do_not_read_are_refused(self):
		for sizes in ("35X4, 5MM", "SMALL", "90 TO 40", ","):
			with self.subTest(sizes), self.assertRaises(frappe.ValidationError):
				self.rule(sizes=sizes, charge=100).insert()

	def test_sizes_as_the_team_writes_them(self):
		def read(text):
			return [(p.low, p.high, p.leg, p.thickness) for p in tc.read_sizes(text)]

		self.assertEqual(read("ISA 40X5,45 TO 65"), [(40, 40, None, 5), (45, 65, None, None)])
		self.assertEqual(read("ISA 40X4 & 50X3"), [(40, 40, None, 4), (50, 50, None, 3)])
		self.assertEqual(read("ISMC 75,100"), [(75, 75, None, None), (100, 100, None, None)])
		self.assertEqual(read("A-45X30"), [(45, 45, 30, None)])
		self.assertEqual(read("ISA 45-50"), [(45, 50, None, None)])

	def test_the_same_rule_twice_and_a_zero_charge_are_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.rule(sizes="100", charge=1, valid_from=patch.VALID_FROM).insert()
		with self.assertRaises(frappe.ValidationError):
			self.rule(sizes="120", charge=0).insert()
		self.rule(sizes="100", charge=1, valid_from="2027-02-01").insert()


class TestProposal(unittest.TestCase):
	def test_which_order_line_suits_an_item(self):
		angle, channel = "A 50X50X5 MS TESTED IR", "MC 75X40 MS TESTED IR"
		self.assertEqual(tc.fits_order_line("A  40 To 100", angle), 2)
		self.assertEqual(tc.fits_order_line("A  40 To 100", channel), 1)  # the team's ingot-rate item
		self.assertEqual(tc.fits_order_line("A 50X50X6 HT", angle), 2)
		self.assertEqual(tc.fits_order_line("A 65X65X6 MS", angle), 0)
		self.assertEqual(tc.fits_order_line("MS INGOT", angle), 1)
		self.assertEqual(tc.fits_order_line("A  40 To 100", "BILLET 130X130"), 0)
