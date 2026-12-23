"""MAD-247: Purchase Receipt against Blanket Orders, ingot rate + processing charge (22 Dec 2026).

On the local copy of production: real trading items, suppliers and an open trading order line; the
Blanket Orders, receipts and the charge table are made in each test and rolled back."""

import json
import unittest

import frappe
from frappe.utils import add_days, cint, flt, nowdate

from madhav.madhav.utils import blanket_receipt as br
from madhav.madhav.utils import mr_receipt
from madhav.madhav.utils.blanket_order import set_blanket_order_status
from madhav.madhav.utils.test_mr_receipt import (
	COMPANY,
	_reset_hooks,
	make_mr,
	open_trading_lines,
	receipt_header,
	setUpModule,  # noqa: F401 (hooks from this code)
	tearDownModule,  # noqa: F401
)
from madhav.madhav.utils.test_trading_charge import JB, fill_rules

INGOT_ITEM = "FG002306"  # "A  40 To 100", the item the trading team orders the ingot rate on


def trading_item(item_name):
	return frappe.db.get_value(
		"Item", {"item_name": item_name, "item_group": "TRADING", "disabled": 0, "has_batch_no": 1}
	)


class BlanketReceiptCase(unittest.TestCase):
	def setUp(self):
		_reset_hooks()
		frappe.set_user("Administrator")
		frappe.clear_messages()
		self.header = receipt_header()
		self.ms = trading_item("A 50X50X5 MS TESTED IR")
		self.ht = trading_item("A 100X100X8 HT TESTED")
		self.unknown = trading_item("A 150X150X16 HT TESTED")
		if not (self.header and self.ms and self.ht and self.unknown and frappe.db.exists("Item", INGOT_ITEM)):
			self.skipTest("trading items or receipts missing on this copy")
		self.warehouse = "Finished Goods - MUPL"
		fill_rules()

	def tearDown(self):
		frappe.db.rollback()

	def order(self, rate, qty=100, item=INGOT_ITEM, supplier=JB, days=0):
		bo = frappe.get_doc(
			{
				"doctype": "Blanket Order", "blanket_order_type": "Purchasing", "supplier": supplier,
				"company": COMPANY, "from_date": add_days(nowdate(), days), "to_date": add_days(nowdate(), 60),
				"items": [{"item_code": item, "qty": qty, "rate": rate}],
			}
		).insert()
		bo.submit()
		return bo

	def receipt(self, *rows):
		pr = frappe.new_doc("Purchase Receipt")
		pr.update({
			"company": COMPANY, "supplier": JB, "naming_series": self.header.naming_series,
			"branch": self.header.branch, "cost_center": self.header.cost_center, "posting_date": nowdate(),
			"supplier_delivery_note": "MAD247-" + frappe.generate_hash(length=8),
		})
		for item_code, qty, rate in rows:
			pr.append("items", {
				"item_code": item_code, "item_name": frappe.db.get_value("Item", item_code, "item_name"),
				"qty": qty, "received_qty": qty, "stock_qty": qty, "rate": rate, "uom": "Tonne",
				"stock_uom": "Tonne", "conversion_factor": 1, "pieces": 10, "average_length": 6,
				"warehouse": self.warehouse, "branch": pr.branch, "cost_center": pr.cost_center,
			})
		return pr

	def apply(self, pr, orders, choices=None):
		lines = [bo.items[0].name for bo in orders]
		for i, d in enumerate(pr.items):
			d.name = d.name or f"new-{i}"
		return br.apply(json.dumps(pr.as_dict(), default=str), json.dumps(lines), json.dumps(choices or {}))

	def ordered(self, bo):
		return flt(frappe.db.get_value("Blanket Order Item", bo.items[0].name, "ordered_qty"))

	def messages(self):
		return " ".join(str(m) for m in frappe.get_message_log())


class TestRates(BlanketReceiptCase):
	def test_rate_is_ingot_rate_plus_charge_and_both_show_on_the_row(self):
		bo = self.order(43900)
		pr = self.apply(self.receipt((self.ms, 5, 0), (self.ht, 4, 0)), [bo])
		pr.insert()
		pr.reload()
		ms, ht = pr.items
		self.assertEqual((ms.madhav_ingot_rate, ms.madhav_processing_charge, ms.rate), (43900, 5300, 49200))
		self.assertEqual((ht.madhav_ingot_rate, ht.madhav_processing_charge, ht.rate), (43900, 10450, 54350))
		self.assertEqual((ms.amount, pr.total), (246000, 246000 + 217400))
		self.assertEqual({ms.madhav_blanket_order, ht.madhav_blanket_order}, {bo.name})
		for text in ("43,900.00", bo.name, "5,300.00", "E250A", "40 TO 90", "49,200.00"):
			self.assertIn(text, ms.madhav_rate_note)

	def test_two_blanket_orders_on_one_receipt(self):
		first, second = self.order(43900, qty=6, days=-5), self.order(44600, qty=50)
		pr = self.receipt((self.ms, 5, 0), (self.ms, 4, 0))
		pr = self.apply(pr, [first, second])
		# the oldest order first; what it has left is not enough for the second row
		self.assertEqual([d.madhav_blanket_order for d in pr.items], [first.name, second.name])
		self.assertEqual([d.rate for d in pr.items], [49200, 49900])
		# the user's own choice is kept
		names = [d.name for d in pr.items]
		pr = self.apply(pr, [first, second], {names[0]: second.items[0].name, names[1]: first.items[0].name})
		self.assertEqual([d.rate for d in pr.items], [49900, 49200])
		pr.insert()
		pr.submit()
		self.assertEqual((self.ordered(first), self.ordered(second)), (4, 5))

	def test_no_charge_leaves_the_rate_and_says_which_row_and_why(self):
		bo = self.order(43900)
		pr = self.apply(self.receipt((self.ms, 5, 0), (self.unknown, 3, 51234)), [bo])
		frappe.clear_messages()
		pr.insert()
		row = pr.items[1]
		self.assertEqual((row.rate, row.madhav_processing_charge, row.madhav_ingot_rate), (51234, 0, 43900))
		self.assertEqual(row.madhav_blanket_order, bo.name)
		self.assertIn("No processing charge added", row.madhav_rate_note)
		self.assertIn("Row 2", self.messages())
		self.assertIn("is not in the supplier", self.messages())
		self.assertEqual(pr.items[0].rate, 49200)

	def test_rate_follows_the_item_and_a_typed_rate_is_kept(self):
		bo = self.order(43900)
		pr = self.apply(self.receipt((self.ms, 5, 0)), [bo])
		pr.insert()
		pr.items[0].rate = 50000
		pr.save()
		self.assertEqual(pr.items[0].rate, 50000)
		self.assertIn("typed by hand", pr.items[0].madhav_rate_note)
		# another item: made again
		pr.items[0].item_code = self.ht
		pr.items[0].item_name = "A 100X100X8 HT TESTED"
		pr.save()
		self.assertEqual(pr.items[0].rate, 54350)
		self.assertNotIn("typed by hand", pr.items[0].madhav_rate_note)
		# choosing the Blanket Order again puts its rate back
		pr.items[0].rate = 50000
		pr = self.apply(pr, [bo])
		self.assertEqual(pr.items[0].rate, 54350)

	def test_taking_the_blanket_order_off_leaves_the_rate(self):
		bo = self.order(43900)
		pr = self.apply(self.receipt((self.ms, 5, 0)), [bo])
		pr = self.apply(pr, [bo], {pr.items[0].name: ""})
		self.assertFalse(any(pr.items[0].get(f) for f in br.FIELDS))
		self.assertEqual(pr.items[0].rate, 49200)

	def test_purchase_order_rows_and_plain_receipts_are_untouched(self):
		bo = self.order(43900)
		pr = self.receipt((self.ms, 5, 47000), (self.ms, 4, 0))
		pr.items[0].purchase_order = "RDPOOS26-00001"
		pr.items[0].purchase_order_item = "some-line"
		before = {k: v for k, v in pr.items[0].as_dict().items() if k != "name"}
		pr = self.apply(pr, [bo])
		self.assertEqual((pr.items[0].rate, pr.items[1].rate), (47000, 49200))
		self.assertFalse(any(pr.items[0].get(f) for f in br.FIELDS))
		for field in ("purchase_order", "purchase_order_item", "qty", "warehouse", "item_code"):
			self.assertEqual(pr.items[0].get(field), before[field])
		plan = br.preview(json.dumps(pr.as_dict(), default=str), json.dumps([bo.items[0].name]))
		self.assertEqual(([r["idx"] for r in plan["rows"]], plan["order_rows"]), ([2], 1))
		# a receipt without a Blanket Order is saved as before
		plain = self.receipt((self.ms, 5, 47000))
		plain.insert()
		self.assertEqual(plain.items[0].rate, 47000)
		self.assertFalse(any(plain.items[0].get(f) for f in br.FIELDS))

	def test_a_changed_charge_is_for_blanket_orders_made_from_its_date(self):
		from madhav.madhav.doctype.trading_processing_charge.trading_processing_charge import change_charge

		found = br.find_charge(JB, self.ms, nowdate())
		old, new = self.order(43900), self.order(43900)
		frappe.db.set_value("Blanket Order", old.name, "creation", add_days(nowdate(), -3) + " 10:00:00")
		before = frappe.db.get_value("Trading Processing Charge", found.rule, "valid_from")
		self.assertRaises(frappe.ValidationError, change_charge, found.rule, 6000, before)
		change_charge(found.rule, 6000, add_days(nowdate(), -1), "6000")
		pr = self.apply(self.receipt((self.ms, 5, 0), (self.ms, 5, 0)), [old, new],
			{"new-0": old.items[0].name, "new-1": new.items[0].name})
		self.assertEqual([d.rate for d in pr.items], [43900 + found.charge, 49900])
		pr.insert()  # the same after Save
		self.assertEqual([d.rate for d in pr.items], [43900 + found.charge, 49900])

	def test_an_order_older_than_the_first_charge_takes_the_first(self):
		bo = self.order(43900)
		frappe.db.set_value("Blanket Order", bo.name, "creation", "2025-01-05 10:00:00")
		pr = self.apply(self.receipt((self.ms, 5, 0)), [bo])
		self.assertEqual(pr.items[0].rate, 43900 + br.find_charge(JB, self.ms, nowdate()).charge)

	def test_rows_from_a_material_request(self):
		line = next(
			(x for x in open_trading_lines(0) if br.find_charge(JB, x.item_code, nowdate()).charge), None
		)
		if not line:
			self.skipTest("no open trading line of a size JB Rolling has a charge for")
		mr = make_mr(line)
		bo = self.order(43900, qty=5000)
		pr = self.receipt()
		pr = mr_receipt.make_purchase_receipt(json.dumps([mr.items[0].name]), pr.as_dict())
		pr = self.apply(pr, [bo])
		charge = br.find_charge(JB, line.item_code, nowdate()).charge
		pr.insert()
		pr.submit()
		row = pr.items[0]
		self.assertEqual((row.rate, row.madhav_blanket_order), (43900 + charge, bo.name))
		self.assertEqual((row.material_request_item, row.sales_order_item, row.warehouse),
			(mr.items[0].name, line.line, line.warehouse))
		self.assertAlmostEqual(self.ordered(bo), flt(row.stock_qty), 3)
		self.assertTrue(frappe.db.exists("Stock Reservation Entry", {"from_voucher_no": pr.name, "docstatus": 1}))


class TestDialog(BlanketReceiptCase):
	def lines(self, **kw):
		return {x.parent: x for x in br.open_lines(JB, COMPANY, nowdate(), **kw)}

	def test_open_orders_with_rate_and_balance(self):
		bo, held, closed = self.order(43900, qty=30), self.order(1, qty=9), self.order(2, qty=9)
		other = self.order(3, supplier="RAW00057")
		set_blanket_order_status(held.name, "On Hold")
		set_blanket_order_status(closed.name, "Closed")
		lines = self.lines()
		self.assertIn(bo.name, lines)
		self.assertEqual((lines[bo.name].rate, lines[bo.name].balance), (43900, 30))
		for name in (held.name, closed.name, other.name):
			self.assertNotIn(name, lines)
		# draft receipts show, an order used up is not offered unless the receipt already uses it
		pr = self.apply(self.receipt((self.ms, 30, 0)), [bo])
		pr.insert()
		self.assertEqual(self.lines()[bo.name].draft_qty, 30)
		self.assertEqual(self.lines(exclude_receipt=pr.name)[bo.name].draft_qty, 0)
		pr.submit()
		self.assertNotIn(bo.name, self.lines())
		self.assertIn(bo.name, self.lines(keep=json.dumps([bo.items[0].name])))

	def test_an_order_for_a_real_size_adds_its_row(self):
		sized, ingot = self.order(43900, qty=12, item=self.ms), self.order(44600, qty=50)
		pr = self.receipt()
		pr.append("items", {})  # a new receipt opens with one blank row
		pr = self.apply(pr, [sized, ingot])
		self.assertEqual([(d.item_code, d.qty, d.rate) for d in pr.items], [(self.ms, 12, 49200)])

	def test_nothing_is_applied_on_a_return(self):
		pr = self.receipt((self.ms, 5, 0))
		pr.is_return = 1
		with self.assertRaises(frappe.ValidationError):
			self.apply(pr, [self.order(43900)])


class TestHeldOrders(BlanketReceiptCase):
	def test_held_or_closed_order_is_refused_until_reopened(self):
		bo = self.order(43900)
		pr = self.apply(self.receipt((self.ms, 5, 0)), [bo])
		pr.insert()
		for status in ("On Hold", "Closed"):
			set_blanket_order_status(bo.name, status)
			with self.assertRaisesRegex(frappe.ValidationError, status):
				frappe.get_doc("Purchase Receipt", pr.name).save()
			with self.assertRaisesRegex(frappe.ValidationError, status):
				frappe.get_doc("Purchase Receipt", pr.name).submit()
		set_blanket_order_status(bo.name, "Open")
		pr = frappe.get_doc("Purchase Receipt", pr.name)
		pr.submit()
		self.assertEqual(self.ordered(bo), 5)

	def test_another_suppliers_order_is_refused(self):
		bo = self.order(43900)
		pr = self.apply(self.receipt((self.ms, 5, 0)), [bo])
		pr.supplier = "RAW00057"
		with self.assertRaisesRegex(frappe.ValidationError, "is of"):
			pr.insert()


class TestCounting(BlanketReceiptCase):
	def submitted(self, bo, qty=5):
		pr = self.apply(self.receipt((self.ms, qty, 0)), [bo])
		pr.insert()
		self.assertEqual(self.ordered(bo), 0, "a draft does not count")
		pr.submit()
		return frappe.get_doc("Purchase Receipt", pr.name)

	def test_submit_then_cancel(self):
		bo = self.order(43900)
		pr = self.submitted(bo)
		self.assertEqual(self.ordered(bo), 5)
		pr.cancel()
		self.assertEqual(self.ordered(bo), 0)

	def test_a_return_gives_its_qty_back_and_keeps_the_rate(self):
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_return

		bo = self.order(43900)
		pr = self.submitted(bo)
		back = make_purchase_return(pr.name)
		back.supplier_delivery_note = "MAD247-R-" + frappe.generate_hash(length=8)
		back.items[0].qty = back.items[0].received_qty = back.items[0].stock_qty = -2
		back.items[0].pieces = -4
		# a return is possible after the order is closed
		set_blanket_order_status(bo.name, "Closed")
		back.insert()
		back.submit()
		self.assertEqual((back.items[0].rate, back.items[0].madhav_blanket_order), (49200, bo.name))
		self.assertEqual(self.ordered(bo), 3)
		back.reload()
		back.cancel()
		self.assertEqual(self.ordered(bo), 5)

	def test_purchase_orders_and_receipts_are_counted_together(self):
		bo = self.order(43900)
		self.submitted(bo)
		po = frappe.get_all(
			"Purchase Order Item", {"docstatus": 1, "parenttype": "Purchase Order"}, ["name", "parent"],
			order_by="creation desc", limit=1,
		)[0]
		frappe.db.set_value("Purchase Order", po.parent, "status", "To Receive", update_modified=False)
		frappe.db.set_value(
			"Purchase Order Item", po.name,
			{"blanket_order": bo.name, "blanket_order_item": bo.items[0].name, "stock_qty": 7},
			update_modified=False,
		)
		frappe.get_doc("Blanket Order", bo.name).update_ordered_qty()
		self.assertEqual(self.ordered(bo), 12)

	def test_more_than_the_balance_is_said_not_refused(self):
		bo = self.order(43900, qty=4)
		pr = self.apply(self.receipt((self.ms, 5, 0)), [bo])
		frappe.clear_messages()
		pr.insert()
		self.assertIn("balance 4", self.messages())
		pr.submit()
		self.assertEqual(self.ordered(bo), 5)
		self.assertEqual(cint(pr.docstatus), 1)
