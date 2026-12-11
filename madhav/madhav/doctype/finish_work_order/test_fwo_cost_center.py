# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-062 (8 Dec 2026): a Finish Work Order with a blank Cost Center failed deep in
the Stock Entry with "Cost Center is mandatory for Item RM000085" (WO
MFG-WO-2026-05117, erp@, 21 Nov). The company has no default cost center, and every
Finish Work Order since September is posted to Rolling Division - MUPL / Rolling
Division, so those fill in when blank, and Submit says plainly what is missing.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.doctype.finish_work_order import finish_work_order as fwo_module

COST_CENTER = "Rolling Division - MUPL"
BRANCH = "Rolling Division"


class TestFinishWorkOrderCostCenter(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Cost Center", COST_CENTER) or not frappe.db.exists("Branch", BRANCH):
			self.skipTest("Rolling Division cost center / branch not on this site")

	def test_new_form_defaults(self):
		meta = frappe.get_meta("Finish Work Order")
		self.assertEqual(meta.get_field("cost_center").default, COST_CENTER)
		self.assertEqual(meta.get_field("branch").default, BRANCH)

	def test_blank_header_is_filled(self):
		doc = frappe.new_doc("Finish Work Order")
		doc.cost_center = None
		doc.branch = None
		doc.set_default_cost_center()
		self.assertEqual(doc.cost_center, COST_CENTER)
		self.assertEqual(doc.branch, BRANCH)

	def test_typed_values_are_kept(self):
		other = frappe.db.get_value(
			"Cost Center", {"is_group": 0, "name": ["!=", COST_CENTER]}, "name"
		)
		if not other:
			self.skipTest("no second cost center")
		doc = frappe.new_doc("Finish Work Order")
		doc.cost_center = other
		doc.branch = BRANCH
		doc.set_default_cost_center()
		self.assertEqual(doc.cost_center, other)

	def test_validate_fills_blank_header(self):
		"""Save (validate) fills the header, so the Stock Entry rows get a cost center."""
		doc = frappe.new_doc("Finish Work Order")
		doc.cost_center = None
		doc.branch = None
		doc.flags.fwo_silent_autosave = True  # stop after the row calculations
		doc.validate()
		self.assertEqual(doc.cost_center, COST_CENTER)

	def test_submit_without_any_cost_center_says_so(self):
		doc = frappe.new_doc("Finish Work Order")
		doc.cost_center = None
		with patch.object(fwo_module, "DEFAULT_FWO_COST_CENTER", "No Such Cost Center - X"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				doc.before_submit()
		self.assertIn("Cost Center", str(ctx.exception))
		self.assertNotIn("RM000085", str(ctx.exception))
