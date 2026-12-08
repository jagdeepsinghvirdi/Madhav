# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Go-live leftovers as patches (8 Dec 2026), on the local copy of live data, rolled back:
- the two RDST write-off drafts are deleted (team answer, 1 Dec);
- the 70 billet batches with no stock ledger are switched off (team answer Q4, 4 Dec);
- the order rate lock is switched on: Stop, Finance Head may change (Q9-5, 5 Dec).
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.patches.v1_0 import delete_rdst_write_off_drafts as drafts
from madhav.patches.v1_0 import disable_billet_batches_without_ledger as billets
from madhav.patches.v1_0 import selling_rate_lock as rate_lock


def _clear_selling_cache():
	frappe.clear_cache(doctype="Selling Settings")
	frappe.clear_document_cache("Selling Settings", "Selling Settings")


class TestGoLiveLeftoverPatches(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		_clear_selling_cache()
		frappe.set_user("Administrator")

	def test_drafts_deleted_once(self):
		present = [n for n in drafts.DRAFTS if frappe.db.get_value("Stock Entry", n, "docstatus") == 0]
		if not present:
			self.skipTest("drafts not on this site")
		drafts.execute()
		for n in drafts.DRAFTS:
			self.assertFalse(frappe.db.exists("Stock Entry", n))
		drafts.execute()  # again: nothing to do, no error

	def test_submitted_entry_is_not_deleted(self):
		present = [n for n in drafts.DRAFTS if frappe.db.exists("Stock Entry", n)]
		if not present:
			self.skipTest("drafts not on this site")
		frappe.db.set_value("Stock Entry", present[0], "docstatus", 1, update_modified=False)
		drafts.execute()
		self.assertTrue(frappe.db.exists("Stock Entry", present[0]))

	def test_billet_batches_switched_off(self):
		present = [b for b in billets.BATCHES if frappe.db.exists("Batch", b)]
		if not present:
			self.skipTest("billet batches not on this site")
		self.assertEqual(len(billets.BATCHES), 70)
		billets.execute()
		rows = frappe.get_all("Batch", {"name": ["in", present]}, ["name", "disabled", "batch_qty"])
		self.assertTrue(all(r.disabled == 1 and not r.batch_qty for r in rows), rows[:3])
		billets.execute()  # again: no error

	def test_billet_batch_with_ledger_is_kept(self):
		present = [b for b in billets.BATCHES if frappe.db.exists("Batch", b)]
		if not present:
			self.skipTest("billet batches not on this site")
		frappe.db.set_value("Batch", present[0], "disabled", 0, update_modified=False)
		with patch.object(billets, "has_ledger", side_effect=lambda b: b == present[0]):
			billets.execute()
		self.assertEqual(frappe.db.get_value("Batch", present[0], "disabled"), 0)
		self.assertEqual(frappe.db.get_value("Batch", present[-1], "disabled"), 1)

	def test_rate_lock_refuses_clerk_allows_finance_head(self):
		frappe.db.set_single_value("Selling Settings", "maintain_same_sales_rate", 0)
		_clear_selling_cache()
		rate_lock.execute()
		_clear_selling_cache()
		self.assertEqual(
			frappe.db.get_value("Selling Settings", None,
				["maintain_same_sales_rate", "maintain_same_rate_action", "role_to_override_stop_action"]),
			["1", "Stop", "Finance Head"],
		)
		heads = frappe.db.sql_list("""select hr.parent from `tabHas Role` hr join tabUser u on u.name = hr.parent
			where hr.role = 'Finance Head' and hr.parenttype = 'User' and u.enabled = 1 and u.name != 'Administrator'""")
		row = frappe.db.sql("""select p.name, p.owner from `tabDelivery Note` p
			join `tabDelivery Note Item` i on i.parent = p.name join `tabSales Order Item` r on r.name = i.so_detail
			where p.docstatus = 1 and p.is_return = 0 and abs(i.rate - r.rate) < 0.01 and p.owner not in %s
			order by p.posting_date desc limit 1""", (tuple(heads) or ("-",),))
		if not row or not heads:
			self.skipTest("no note from an order, or no Finance Head user")
		dn = frappe.copy_doc(frappe.get_doc("Delivery Note", row[0][0]))
		refs = [["Sales Order", "against_sales_order", "so_detail"]]
		line = next(d for d in dn.items if d.so_detail)

		frappe.set_user(row[0][1])
		dn.validate_rate_with_reference_doc(refs)  # same rate: fine
		line.rate += 10
		with self.assertRaises(frappe.ValidationError):
			dn.validate_rate_with_reference_doc(refs)
		frappe.set_user(heads[0])
		dn.validate_rate_with_reference_doc(refs)  # Finance Head may change it

	def test_rate_lock_left_alone_when_already_on(self):
		frappe.db.set_single_value("Selling Settings", {"maintain_same_sales_rate": 1, "maintain_same_rate_action": "Warn"})
		_clear_selling_cache()
		rate_lock.execute()
		self.assertEqual(frappe.db.get_single_value("Selling Settings", "maintain_same_rate_action"), "Warn")
