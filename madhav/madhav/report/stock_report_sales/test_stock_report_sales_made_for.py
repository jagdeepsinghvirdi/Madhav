"""Stock Report-Sales: free stock made for an order shows that order (team
feedback 7, Q7, 3 Dec 2026). Example on demo: MU-SO26-00637, PEN-WO-00551,
bar MUBT-15498 (0.755 t) released after the order was fully delivered: it was
listed with no customer, so it "disappeared" from the order."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.madhav.report.stock_report_sales import stock_report_sales as srs

FG = "Finished Goods RD - MUPL"


class TestFreeStockMadeForAnOrder(FrappeTestCase):
	def _run(self, filters, made_for=None):
		stock = {("FG1", "B1", FG): 10.0, ("FG1", "B2", FG): 0.755}
		reservations = [frappe._dict(sales_order="SO-1", so_detail="L1", warehouse=FG, batch_no="B1",
			left_qty=4.0, left_pieces=16)]
		lines = [frappe._dict(name="L1", length_size=9.5, assorted_length=None, delivery_date=None,
			customer="C1", customer_name="Bravo", po_no="PO-1")]
		batches = [frappe._dict(name="B1", average_length=9.4, pieces=40, batch_qty=10),
			frappe._dict(name="B2", average_length=12.0, pieces=1, batch_qty=0.755)]
		heads = {"SO-637": frappe._dict(name="SO-637", customer="C2", customer_name="Alpha", po_no="PO-637",
			delivery_date="2026-12-10")}

		def get_all(doctype, *a, **k):
			if doctype == "Batch":
				return batches
			if doctype == "Item":
				return [("FG1", "A 60X60X4")]
			raise AssertionError(doctype)

		with patch.object(srs, "batch_stock", return_value=stock), \
			patch.object(srs, "batch_pieces", return_value={("B1", FG): 40, ("B2", FG): 1}), \
			patch.object(srs, "open_reservations", return_value=reservations), \
			patch.object(srs, "made_for_orders", return_value=made_for or {}, create=True), \
			patch.object(srs, "made_for_details", return_value=(heads if made_for else {}, {}), create=True), \
			patch.object(srs.frappe, "get_all", side_effect=get_all), \
			patch.object(srs.frappe.db, "sql", return_value=lines):
			return srs.get_data(frappe._dict(filters))

	def rows(self, data):
		return [(r.customer_name, r.sales_order, r.pcs, r.qty, r.get("reserved", 0)) for r in data]

	def test_free_bar_shows_the_order_it_was_made_for(self):
		# Old code: (None, None, 1, 0.755) - no customer, no order.
		data = self._run({}, made_for={"B2": ("SO-637", None)})
		self.assertIn(("Alpha", "SO-637", 1, 0.755, 0), self.rows(data))
		self.assertIn(("Bravo", "SO-1", 16, 4.0, 1), self.rows(data))

	def test_order_and_customer_filters_include_it(self):
		made_for = {"B2": ("SO-637", None)}
		self.assertEqual(self.rows(self._run({"sales_order": "SO-637"}, made_for)), [("Alpha", "SO-637", 1, 0.755, 0)])
		self.assertEqual(self.rows(self._run({"customer": ["C2"]}, made_for)), [("Alpha", "SO-637", 1, 0.755, 0)])
		self.assertEqual(self.rows(self._run({"customer": ["C1"]}, made_for)), [("Bravo", "SO-1", 16, 4.0, 1)])

	def test_stock_made_for_no_order_stays_blank(self):
		data = self._run({})
		self.assertIn((None, None, 1, 0.755, 0), self.rows(data))

	def test_reserved_column(self):
		self.assertIn("reserved", [c["fieldname"] for c in srs.get_columns(frappe._dict())])


class TestMadeForOrdersOnRealData(FrappeTestCase):
	def test_batch_to_work_order_to_order(self):
		rows = frappe.db.sql("""
			select b.name, wo.sales_order, wo.sales_order_item, so.status
			from tabBatch b join `tabStock Entry` se on se.name=b.reference_name and b.reference_doctype='Stock Entry'
			join `tabWork Order` wo on wo.name=se.work_order join `tabSales Order` so on so.name=wo.sales_order
			where so.docstatus=1 order by b.creation desc limit 200""", as_dict=True)
		if not rows:
			self.skipTest("no batch made by a Work Order")
		got = srs.made_for_orders([r.name for r in rows])
		for r in rows:
			if r.status == "Closed":
				self.assertNotIn(r.name, got)
			else:
				self.assertEqual(got.get(r.name), (r.sales_order, r.sales_order_item))

	def test_closed_order_is_left_out(self):
		row = frappe.db.sql("""
			select b.name from tabBatch b join `tabStock Entry` se on se.name=b.reference_name
				and b.reference_doctype='Stock Entry'
			join `tabWork Order` wo on wo.name=se.work_order join `tabSales Order` so on so.name=wo.sales_order
			where so.docstatus=1 and so.status!='Closed' limit 1""")
		if not row:
			self.skipTest("no batch made for an open order")
		so = srs.made_for_orders([row[0][0]])[row[0][0]][0]
		frappe.db.set_value("Sales Order", so, "status", "Closed", update_modified=False)
		try:
			self.assertEqual(srs.made_for_orders([row[0][0]]), {})
		finally:
			frappe.db.rollback()

	def test_report_shows_free_made_for_stock_against_its_order(self):
		data = srs.get_data(frappe._dict())
		made_for_free = [r for r in data if r.sales_order and not r.reserved]
		if not made_for_free:
			self.skipTest("no free stock made for an open order")
		self.assertTrue(all(r.customer for r in made_for_free))
		total = sum(r.qty for r in data)
		stock = sum(srs.batch_stock().values())
		self.assertAlmostEqual(total, stock, delta=0.01)


def unplanned_bar():
	"""(batch, order) for a bar made on a Finish Work Order row made unplanned
	(its order only in Old Sales Order), still in stock and not reserved, its
	order open. The team's MUBT-14717 left with MU-SO26-00498, which was closed
	on 8 Dec 2026 (the bar went to For Mill), so one is found on the site."""
	rows = frappe.db.sql(
		"""select b.name batch, pwo.old_sales_order so from tabBatch b
		join `tabStock Entry` se on se.name = b.reference_name and b.reference_doctype = 'Stock Entry'
		left join `tabWork Order` wo on wo.name = se.work_order
		join `tabPending Work Orders` pwo on pwo.stock_entry_reference = se.name
			and pwo.parenttype = 'Finish Work Order'
		join `tabSales Order` so on so.name = pwo.old_sales_order
		where ifnull(wo.sales_order, '') = '' and ifnull(pwo.sales_order, '') = ''
			and so.docstatus = 1 and so.status != 'Closed'
			and not exists (select 1 from `tabSerial and Batch Entry` sbe
				join `tabStock Reservation Entry` sre on sre.name = sbe.parent
				where sbe.batch_no = b.name and sre.docstatus = 1
					and sre.status not in ('Delivered', 'Cancelled'))
		order by b.creation desc limit 30""",
		as_dict=True,
	)
	if not rows:
		return None
	# For Mill stock shows no order (MAD-253), so a bar there is not an example
	in_stock = {batch for (_item, batch, wh), qty in srs.batch_stock().items() if qty > 0.0005 and not wh.startswith("For Mill")}
	for r in rows:
		if r.batch in in_stock:
			return r
	return None


class TestVariationBarShowsItsOrder(FrappeTestCase):
	"""Team feedback 9 (4 Dec 2026), point 2: MUBT-14717, one 8.6 m bar made for
	MU-SO26-00498 on PEN-WO-00472 (row made unplanned: the order is in Old Sales
	Order). The PO Sheet counted it for the order; Stock Report-Sales showed it as
	free stock (528 pcs against the PO Sheet's 529)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.case = unplanned_bar()

	def setUp(self):
		if not self.case:
			self.skipTest("no free bar of an unplanned Finish row for an open order on this site")

	def test_old_sales_order_links_the_bar(self):
		self.assertEqual(srs.made_for_orders([self.case.batch]).get(self.case.batch, (None,))[0], self.case.so)

	def test_report_lists_it_under_the_order(self):
		data = srs.execute({"sales_order": self.case.so, "show_batch_no": 1})[1]
		rows = [r for r in data if r.get("batch_no") == self.case.batch]
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["sales_order"], self.case.so)
		self.assertFalse(rows[0]["reserved"])
