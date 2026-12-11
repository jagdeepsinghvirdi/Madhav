# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet: team feedback 12 (10 Dec 2026), MAD-202.

The team: "selection of multiple sales orders required on the same pattern as
the option of multiple parties selection and multiple item selection". The
Sales Order filter of the PO Sheet (and of SO Consolidated Status, which the
PO Sheet opens with its own filters) takes several orders. The fb10 3.3
behaviour stays: Show Batch Wise keeps the column filters.
"""

import os

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.so_consolidated_status import so_consolidated_status

REPORTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestOrderNames(FrappeTestCase):
	def test_shapes_the_filter_can_come_in(self):
		self.assertEqual(po_sheet.order_names(None), [])
		self.assertEqual(po_sheet.order_names(""), [])
		self.assertEqual(po_sheet.order_names([]), [])
		self.assertEqual(po_sheet.order_names("SO-1"), ["SO-1"])  # FG Pending To Roll, old links
		self.assertEqual(po_sheet.order_names(["SO-1", "SO-2", ""]), ["SO-1", "SO-2"])
		self.assertEqual(po_sheet.order_names('["SO-1", "SO-2"]'), ["SO-1", "SO-2"])


class TestSeveralOrders(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def orders(self, n=2):
		names = frappe.db.sql(
			"""select so.name from `tabSales Order` so
			where so.docstatus = 1 and so.status not in ('Closed', 'Completed')
				and exists (select 1 from `tabSales Order Item` soi join `tabItem` i on i.name = soi.item_code
					where soi.parent = so.name and i.is_manufacture = 1)
			order by so.transaction_date desc, so.name limit %s""", n, pluck=True)
		if len(names) < n:
			self.skipTest("not enough open orders with a line we roll")
		return names

	def test_two_orders_give_the_lines_of_both_and_nothing_else(self):
		a, b = self.orders()
		one = lambda so: po_sheet.get_data({"type": "Manufacturing", "sales_order": so})
		rows = po_sheet.get_data({"type": "Manufacturing", "sales_order": [a, b]})
		self.assertEqual({r["sales_order"] for r in rows}, {a, b})
		self.assertEqual(
			sorted(r["sales_order_item"] for r in rows),
			sorted(r["sales_order_item"] for r in one(a) + one(b)))
		# As the browser sends it (JSON text) and with one order: the same as before.
		self.assertEqual(len(po_sheet.get_data({"type": "Manufacturing", "sales_order": frappe.as_json([a, b])})), len(rows))
		self.assertEqual({r["sales_order"] for r in one(a)}, {a})

	def test_with_party_item_and_batch_wise(self):
		a, b = self.orders()
		rows = po_sheet.get_data({"type": "Manufacturing", "sales_order": [a, b]})
		party = rows[0]["customer"]
		item = rows[0]["item_code"]
		filtered = po_sheet.get_data({"type": "Manufacturing", "sales_order": [a, b], "party_name": [party],
			"item_code": [item]})
		self.assertTrue(filtered)
		self.assertTrue(all(r["sales_order"] in (a, b) and r["customer"] == party and r["item_code"] == item
			for r in filtered))
		batch_wise = po_sheet.get_data({"type": "Manufacturing", "sales_order": [a, b], "show_batch_wise": 1})
		self.assertEqual({r["sales_order"] for r in batch_wise}, {a, b})

	def test_so_consolidated_status_takes_several_orders(self):
		a, b = self.orders()
		orders = so_consolidated_status.execute({"type": "Manufacturing", "sales_order": [a, b]})[1]
		self.assertEqual({o.sales_order for o in orders}, {a, b})
		self.assertEqual([o.sales_order for o in so_consolidated_status.execute({"sales_order": a})[1]], [a])


class TestFilterDefinitions(FrappeTestCase):
	"""The filters as the browser builds them (no unit test runs the report's JS)."""

	def read(self, report):
		with open(os.path.join(REPORTS, report, report + ".js")) as f:
			return f.read()

	def test_sales_order_is_a_multi_select_like_party_and_item(self):
		for report in ("po_sheet", "so_consolidated_status"):
			js = self.read(report)
			block = js[js.index('fieldname: "sales_order"'):]
			block = block[:block.index("},")]
			self.assertIn('fieldtype: "MultiSelectList"', block, report)
			self.assertIn('get_link_options("Sales Order", txt)', block, report)

	def test_show_batch_wise_still_keeps_the_column_filters(self):
		js = self.read("po_sheet")
		self.assertIn("madhav_po_sheet_remember_column_filters(report);", js)
		self.assertIn("madhav_po_sheet_restore_column_filters(datatable);", js)
		# The Open button passes the picked orders on, a list like Party Name and Item.
		self.assertIn('const keep = ["type", "sales_order"', js)
