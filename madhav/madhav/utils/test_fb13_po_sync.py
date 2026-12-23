# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 13 (14 Dec 2026).

MAD-175: a PO number change on the Sales Order showed in the Work Orders, but submitted
Finish Work Orders and Stock Transfers kept the old number. Their rows now follow, with a
Version on each document.

MAD-202: the PO Sheet (and SO Consolidated Status) PO No filter is a multi-select, like Sales
Order. Typed text (FG Pending To Roll, saved links) still matches as before.

Real data on the local copy; every test rolls back.
"""

import json
import os

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.utils.order_reference_sync import _transfer_row_order, sync_order_references

NEW_PO = "PO-MAD175-FB13"


def versions(doctype, names, since):
	rows = frappe.get_all(
		"Version",
		filters={"ref_doctype": doctype, "docname": ["in", list(names) or [""]], "creation": [">=", since]},
		fields=["docname", "data"],
	)
	return {r.docname: json.loads(r.data) for r in rows}


def now():
	t = frappe.db.sql("select now(6)")[0][0]
	frappe.db.sql("select sleep(0.01)")
	return t


class TestPoNumberOnFinishWorkOrders(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def fwo_row(self):
		row = frappe.db.sql(
			# A row with an order (since 16 Dec the newest row has an empty
			# sales_order, '' and not null) that is still a submitted order.
			"""select p.name, p.parent, p.sales_order, p.po_no from `tabPending Work Orders` p
			join `tabFinish Work Order` f on f.name = p.parent
			join `tabSales Order` so on so.name = p.sales_order
			where f.docstatus = 1 and ifnull(p.sales_order, '') != '' and p.parenttype = 'Finish Work Order'
				and so.docstatus = 1
			order by f.creation desc limit 1""",
			as_dict=True,
		)
		if not row:
			self.skipTest("no submitted Finish Work Order with an order")
		return row[0]

	def test_submitted_fwo_row_takes_the_new_po_with_history(self):
		row = self.fwo_row()
		frappe.db.set_value("Sales Order", row.sales_order, "po_no", NEW_PO, update_modified=False)
		since = now()
		changed = sync_order_references(row.sales_order)
		self.assertGreaterEqual(changed["finish_work_order_rows_po"], 1)
		self.assertEqual(frappe.db.get_value("Pending Work Orders", row.name, "po_no"), NEW_PO)
		v = versions("Finish Work Order", [row.parent], since).get(row.parent)
		self.assertIsNotNone(v)
		self.assertIn(["po_no", row.po_no, NEW_PO], [c for r in v["row_changed"] for c in r[3]])
		self.assertEqual(v["updater_reference"]["docname"], row.sales_order)

	def test_as_sales_does_it_from_the_order_form(self):
		row = self.fwo_row()
		so = frappe.get_doc("Sales Order", row.sales_order)
		so.po_no = NEW_PO
		so.flags.ignore_permissions = True
		so.flags.ignore_validate_update_after_submit = True
		so.save()
		self.assertEqual(frappe.db.get_value("Pending Work Orders", row.name, "po_no"), NEW_PO)

	def test_rows_of_other_orders_and_cancelled_fwos_untouched(self):
		row = self.fwo_row()
		other = frappe.db.sql(
			"""select p.name, p.po_no from `tabPending Work Orders` p join `tabFinish Work Order` f on f.name = p.parent
			where f.docstatus = 1 and p.sales_order is not null and p.sales_order != %s limit 1""",
			row.sales_order, as_dict=True)
		cancelled = frappe.db.sql(
			"""select p.name, p.po_no from `tabPending Work Orders` p join `tabFinish Work Order` f on f.name = p.parent
			where f.docstatus = 2 and p.sales_order = %s limit 1""", row.sales_order, as_dict=True)
		frappe.db.set_value("Sales Order", row.sales_order, "po_no", NEW_PO, update_modified=False)
		sync_order_references(row.sales_order)
		for r in other + cancelled:
			self.assertEqual(frappe.db.get_value("Pending Work Orders", r.name, "po_no"), r.po_no)

	def test_second_run_changes_nothing(self):
		row = self.fwo_row()
		frappe.db.set_value("Sales Order", row.sales_order, "po_no", NEW_PO, update_modified=False)
		sync_order_references(row.sales_order)
		since = now()
		changed = sync_order_references(row.sales_order)
		self.assertEqual(changed["finish_work_order_rows_po"], 0)
		self.assertEqual(changed["stock_transfer_rows_po"], 0)
		self.assertEqual(versions("Finish Work Order", [row.parent], since), {})


class TestPoNumberOnStockTransfers(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def transfer_rows(self, limit=200):
		return frappe.db.sql(
			"""select sti.name, sti.parent, sti.idx, sti.customer_po_no as po_no, sti.batch, sti.customer,
				sti.source_document_type, sti.source_document_name, st.sales_order as parent_order
			from `tabStock Transfer Item` sti join `tabStock Transfer` st on st.name = sti.parent
			where st.docstatus = 1 and sti.customer is not null
			order by st.creation desc limit %s""", limit, as_dict=True)

	def test_submitted_transfer_row_takes_the_new_po_with_history(self):
		row = next((r for r in self.transfer_rows() if _transfer_row_order(r)), None)
		if not row:
			self.skipTest("no submitted Stock Transfer row with an order")
		so = _transfer_row_order(row)
		frappe.db.set_value("Sales Order", so, "po_no", NEW_PO, update_modified=False)
		since = now()
		changed = sync_order_references(so)
		self.assertGreaterEqual(changed["stock_transfer_rows_po"], 1)
		self.assertEqual(frappe.db.get_value("Stock Transfer Item", row.name, "customer_po_no"), NEW_PO)
		v = versions("Stock Transfer", [row.parent], since).get(row.parent)
		self.assertIsNotNone(v)
		self.assertIn(["customer_po_no", row.po_no, NEW_PO], [c for r in v["row_changed"] for c in r[3]])

	def test_same_customer_other_order_untouched(self):
		rows = self.transfer_rows(1000)
		pair = None
		for a in rows:
			oa = _transfer_row_order(a)
			if not oa:
				continue
			b = next((r for r in rows if r.customer == a.customer and _transfer_row_order(r) not in (None, oa)), None)
			if b:
				pair = (a, oa, b)
				break
		if not pair:
			self.skipTest("no customer with transfers for two orders")
		a, oa, b = pair
		frappe.db.set_value("Sales Order", oa, "po_no", NEW_PO, update_modified=False)
		sync_order_references(oa)
		self.assertEqual(frappe.db.get_value("Stock Transfer Item", a.name, "customer_po_no"), NEW_PO)
		self.assertEqual(frappe.db.get_value("Stock Transfer Item", b.name, "customer_po_no"), b.po_no)

	def test_row_order_follows_its_source(self):
		for r in self.transfer_rows(300):
			so = _transfer_row_order(r)
			if r.source_document_type == "Stock Reservation Entry" and r.source_document_name:
				self.assertEqual(so, frappe.db.get_value("Stock Reservation Entry", r.source_document_name, "voucher_no"))
			elif r.source_document_type == "Stock Entry" and r.source_document_name and not r.parent_order:
				wo = frappe.db.get_value("Stock Entry", r.source_document_name, "work_order")
				if wo and so:
					from madhav.madhav.utils.qc_line import get_pending_hold

					if not get_pending_hold(r.source_document_name, r.batch):
						self.assertEqual(so, frappe.db.get_value("Work Order", wo, "sales_order"))


class TestPoNumberFilter(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_shapes_the_filter_can_come_in(self):
		self.assertEqual(po_sheet.po_numbers(None), (None, None))
		self.assertEqual(po_sheet.po_numbers(""), (None, None))
		self.assertEqual(po_sheet.po_numbers([]), (None, None))
		self.assertEqual(po_sheet.po_numbers("4500"), (None, "4500"))  # FG Pending To Roll, old links
		self.assertEqual(po_sheet.po_numbers(["A", "B", ""]), (["A", "B"], None))
		self.assertEqual(po_sheet.po_numbers('["A", "B"]'), (["A", "B"], None))

	def two_po_numbers(self):
		pos = frappe.db.sql(
			"""select so.po_no from `tabSales Order` so
			where so.docstatus = 1 and so.status not in ('Closed', 'Completed') and ifnull(so.po_no, '') != ''
				and exists (select 1 from `tabSales Order Item` soi join `tabItem` i on i.name = soi.item_code
					where soi.parent = so.name and i.is_manufacture = 1)
			group by so.po_no order by max(so.transaction_date) desc limit 2""", pluck=True)
		if len(pos) < 2:
			self.skipTest("not enough open orders with a PO number")
		return pos

	def test_two_po_numbers_give_the_orders_of_both_and_nothing_else(self):
		a, b = self.two_po_numbers()
		rows = po_sheet.get_data({"type": "Manufacturing", "po_no": [a, b]})
		self.assertTrue(rows)
		self.assertEqual({r["po_no"] for r in rows}, {a, b})
		as_text = po_sheet.get_data({"type": "Manufacturing", "po_no": frappe.as_json([a, b])})
		self.assertEqual(len(as_text), len(rows))

	def test_typed_text_still_matches_part_of_the_number(self):
		a, _ = self.two_po_numbers()
		a = a.strip()  # some orders' numbers start with a space
		part = a[: max(3, len(a) // 2)]
		rows = po_sheet.get_data({"type": "Manufacturing", "po_no": part})
		self.assertTrue(rows)
		self.assertTrue(all(part.lower() in (r["po_no"] or "").lower() for r in rows))

	def test_options_list_po_numbers_once(self):
		a, _ = self.two_po_numbers()
		opts = po_sheet.po_number_options(a)
		values = [o["value"] for o in opts]
		self.assertIn(a, values)
		self.assertEqual(len(values), len(set(values)))
		self.assertTrue(po_sheet.po_number_options(""))

	def test_po_no_is_a_multi_select_in_both_reports(self):
		reports = os.path.dirname(os.path.dirname(po_sheet.__file__))
		for report in ("po_sheet", "so_consolidated_status"):
			with open(os.path.join(reports, report, report + ".js")) as f:
				js = f.read()
			block = js[js.index('fieldname: "po_no"'):]
			block = block[:block.index("},")]
			self.assertIn('fieldtype: "MultiSelectList"', block, report)
			self.assertIn("po_number_options", block, report)
