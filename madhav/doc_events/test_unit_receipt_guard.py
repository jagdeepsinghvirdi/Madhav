"""MAD-219 (team answer 15 Dec 2026): no Material Receipt into Raw Material U2 / RFG U3."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import unit_receipt_guard as g

MOD = "madhav.doc_events.unit_receipt_guard"


def _se(purpose, *targets):
	doc = frappe.new_doc("Stock Entry")
	doc.purpose = purpose
	doc.stock_entry_type = purpose
	doc.company = "MADHAV UDYOG PRIVATE LIMITED"
	for t in targets:
		doc.append("items", {"item_code": "RM000001", "qty": 1, "t_warehouse": t,
			"s_warehouse": None if purpose == "Material Receipt" else "RFG U3 - MUPL"})
	return doc


class TestUnitReceiptGuard(FrappeTestCase):
	def test_receipt_into_raw_material_u2_is_refused(self):
		with patch(f"{MOD}.frappe.get_roles", return_value=["Stock User"]):
			with self.assertRaises(frappe.ValidationError) as e:
				g.refuse_unit_material_receipt(_se("Material Receipt", "Raw Material U2 - MUPL"))
		self.assertIn("Material Transfer", str(e.exception))

	def test_receipt_into_rfg_u3_is_refused(self):
		with patch(f"{MOD}.frappe.get_roles", return_value=["Stock User"]):
			with self.assertRaises(frappe.ValidationError):
				g.refuse_unit_material_receipt(_se("Material Receipt", "STORE-U3 - MUPL", "RFG U3 - MUPL"))

	def test_finance_head_may_go_ahead(self):
		with patch(f"{MOD}.frappe.get_roles", return_value=["Finance Head"]):
			g.refuse_unit_material_receipt(_se("Material Receipt", "RFG U3 - MUPL"))

	def test_transfer_and_other_receipts_are_left_alone(self):
		with patch(f"{MOD}.frappe.get_roles", return_value=["Stock User"]):
			g.refuse_unit_material_receipt(_se("Material Transfer", "Raw Material U2 - MUPL"))
			g.refuse_unit_material_receipt(_se("Material Receipt", "STORE-U3 - MUPL"))

	def test_hooked_on_stock_entry_submit(self):
		hooks = frappe.get_hooks("doc_events", app_name="madhav")["Stock Entry"]["before_submit"]
		self.assertIn(f"{MOD}.refuse_unit_material_receipt", hooks)
