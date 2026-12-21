"""Team feedback 20 (20 Dec 2026): what must stay off when round4 goes live.
* MAD-244: the separate raw-material Verify step is dropped: the patches leave it off,
  and the field defaults to off.
* MAD-229: own units as internal customer/supplier wait for the team's CA: deploying the
  patch only adds the date field (empty = off) and sets no party up."""
import json
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.utils import rm_verification as rv
from madhav.patches.v1_0 import mad229_own_units_internal as p229
from madhav.patches.v1_0 import mad244_check_off
from madhav.patches.v1_0 import mad244_raw_material_check as p244


class TestFb20Switches(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_verify_off_after_patches(self):
		with patch.object(p244, "create_custom_fields"), patch.object(p244, "ensure_role"), patch.object(
			p244, "ensure_verifier"
		) as verifier, patch.object(p244, "ensure_default_groups"), patch.object(p244, "ensure_read_access"), patch.object(
			p244.frappe, "reload_doc"
		), patch.object(p244.frappe.db, "set_single_value") as set_single:
			p244.execute()
		verifier.assert_not_called()
		for call in set_single.call_args_list:
			self.assertNotEqual(call.args[1:], (rv.ON_FIELD, 1))

	def test_check_off_patch_unticks(self):
		with patch.object(mad244_check_off.frappe, "get_meta") as meta, patch.object(
			mad244_check_off.frappe.db, "set_single_value"
		) as set_single:
			meta.return_value.has_field.return_value = True
			mad244_check_off.execute()
		set_single.assert_called_once_with("Buying Settings", rv.ON_FIELD, 0)

	def test_verify_field_defaults_off(self):
		path = os.path.join(os.path.dirname(p244.__file__), "..", "..", "fixtures", "custom_field.json")
		field = next(f for f in json.load(open(path)) if f["name"] == "Buying Settings-madhav_rm_check_on")
		self.assertEqual(field["default"], "0")
		patch_field = next(f for f in p244.CUSTOM_FIELDS["Buying Settings"] if f["fieldname"] == rv.ON_FIELD)
		self.assertEqual(patch_field["default"], "0")

	def test_own_units_patch_sets_nothing_up(self):
		with patch.object(p229, "add_date_field") as add_field, patch.object(p229, "set_up") as set_up, patch.object(
			p229.frappe.db, "set_single_value"
		) as set_single:
			p229.execute()
		add_field.assert_called_once()
		set_up.assert_not_called()
		set_single.assert_not_called()

	def test_own_units_switch_on_still_available(self):
		with patch.object(p229, "set_up") as set_up, patch.object(p229.frappe.db, "set_single_value") as set_single, patch.object(
			p229.frappe.db, "sql", return_value=[]
		), patch.object(p229.frappe.db, "commit"), patch.object(p229.frappe.db, "exists", return_value=True), patch.object(p229.frappe, "clear_cache"):
			p229.switch_on("2027-01-01")
		set_up.assert_called_once_with(p229.COMPANY)
		set_single.assert_called_once_with("Accounts Settings", p229.DATE_FIELD, "2027-01-01")


class TestSwitchOnByHand(FrappeTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_only_system_manager(self):
		from madhav.madhav.utils import own_units

		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			own_units.switch_on_internal_units()

	def test_runs_the_set_up(self):
		from madhav.madhav.utils import own_units

		with patch.object(p229, "switch_on") as on:
			own_units.switch_on_internal_units("2026-12-21")
		on.assert_called_once_with("2026-12-21")
class TestReceiptRemarkNotHooked(FrappeTestCase):
	def test_receipt_split_remark_not_hooked(self):
		from madhav import hooks

		events = hooks.doc_events.get("Payment Entry", {})
		hooked = [m for v in events.values() for m in (v if isinstance(v, list) else [v])]
		self.assertNotIn("madhav.doc_events.payment_entry.set_receipt_split_remark", hooked)
