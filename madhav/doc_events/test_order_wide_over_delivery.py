"""Team (Observation 6, answer 4.2, 1 Dec 2026): a Delivery Note may deliver a
line beyond its qty while the order's total extra stays within 20 % of the
whole order, for every user, not only Stock Managers. Scenario checks on real
data: tools/fb6_reserve_delivered_line.py in the project notes."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, today

from madhav.doc_events import delivery_note as dn

ORDER = [  # 100 t order: A 50 t delivered 55, B 50 t delivered 20
	frappe._dict(name="A", qty=50, delivered_qty=55, conversion_factor=1),
	frappe._dict(name="B", qty=50, delivered_qty=20, conversion_factor=1),
]


def note(*rows):
	return frappe._dict(items=[frappe._dict(against_sales_order="SO-1", so_detail=l, qty=q, conversion_factor=1)
		for l, q in rows])


class TestOrderWideAllowance(FrappeTestCase):
	def check(self, doc, pct=20, lines=ORDER):
		with patch.object(dn.frappe.db, "get_single_value", return_value=pct), \
			patch.object(dn.frappe.db, "sql", return_value=lines):
			return dn._over_delivery_within_order_allowance(doc)

	def test_extra_within_the_order_20_percent(self):
		# A goes to 70: 20 t over its line, exactly the order's 20 t.
		self.assertTrue(self.check(note(("A", 15))))

	def test_extra_beyond_the_order_20_percent(self):
		self.assertFalse(self.check(note(("A", 15.1))))

	def test_an_under_delivered_line_does_not_make_room(self):
		# B is 30 t short, but A's 25 t extra is still above the 20 t allowance.
		self.assertFalse(self.check(note(("A", 20))))

	def test_extra_on_two_lines_counts_together(self):
		self.assertTrue(self.check(note(("A", 5), ("B", 40))))   # 10 + 10
		self.assertFalse(self.check(note(("A", 5), ("B", 41))))  # 10 + 11

	def test_no_allowance_or_no_order_line(self):
		self.assertFalse(self.check(note(("A", 1)), pct=0))
		self.assertFalse(self.check(frappe._dict(items=[frappe._dict(qty=1, conversion_factor=1)])))


class TestDeliverExtraWithoutStockManager(FrappeTestCase):
	"""Old code: ERPNext's 10 % per-line limit refused this note for users without
	Stock Manager (billingmuplg3@, yadwinder@)."""

	def tearDown(self):
		frappe.db.rollback()

	def test_note_over_its_line_within_the_order_20_percent(self):
		from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt
		from madhav.madhav.doctype.batch_wise_reservation_tool.test_batch_wise_reservation_tool import (
			COMPANY, FG_WAREHOUSES, delivered_lines)

		case = None
		for line in delivered_lines():
			if cint(frappe.db.get_value("Sales Order", line.so, "deliver_as_qty")):
				continue  # Deliver as Qty notes are relaxed by the Invoice Qty rule already
			allowance = bwrt.get_so_line_allowance(line.so, line.line)
			for wh in FG_WAREHOUSES:
				for b in bwrt.fetch_available_batches(line.item_code, wh):
					if 0.1 <= flt(b["available_qty"]) <= min(allowance, 5) and cint(b["pieces"]) > 0:
						case = (line, wh, b)
						break
				if case:
					break
			if case:
				break
		if not case:
			self.skipTest("no free batch for a fully delivered line without Deliver as Qty")
		line, wh, b = case

		t = frappe.new_doc("Batch Wise Reservation Tool")
		t.company, t.posting_date, t.sales_order, t.warehouse = COMPANY, today(), line.so, wh
		t.insert()
		bwrt.add_to_reservation_batches(t.name, line.so, line.line, line.item_code, line.item_code, b["batch"],
			flt(b["available_qty"], 3), sales_order_item_qty=line.qty, pieces=b["pieces"], warehouse=wh)
		t.reload()
		t.submit()

		frappe.db.set_single_value("Stock Settings", "role_allowed_to_over_deliver_receive", None)
		frappe.clear_cache()
		frappe.flags.args = None
		d = dn.make_delivery_note_custom(line.so, kwargs={"for_reserved_stock": True, "selected_sre": [line.line]})
		d.posting_date, d.set_posting_time = today(), 0
		d.items = [i for i in d.items if i.so_detail == line.line]
		for r in d.items:
			r.branch = r.branch or "Rolling Division"
		d.insert()
		d.submit()
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Order Item", line.line, "delivered_qty")),
			flt(line.delivered_qty) + flt(b["available_qty"], 3), places=3)
