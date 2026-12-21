# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Extra production through Advance Madhav Stelco's orders (MAD-254, team, 21 Dec 2026).

"Whenever a Production Plan is raised for Advance Madhav Stelco: the material
should not be reserved against the party; Quality Control (QC) should not be
required/triggered; the produced stock should automatically route to the For
Mill (EXTRA) - MUPL warehouse as free, unallocated inventory."

Real data on the local copy; every test rolls back. The setting is written
straight into the Singles table inside the test's transaction, so nothing is
cached or kept.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt, nowdate

from madhav.madhav.doctype.finish_work_order.finish_work_order import FinishWorkOrder
from madhav.madhav.utils import extra_production as ep

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
STELCO = "STP00617"  # Advance Madhav Stelco
FOR_MILL = "For Mill (EXTRA) - MUPL"
REJECTED = "Rejected - MUPL"
BWRT = "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	# Hooks of this checkout, not the cached ones of the running site.
	frappe.conf.developer_mode = 1
	_reset_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def set_customer(customer):
	"""Manufacturing Settings > Extra Production Customer, inside the transaction."""
	frappe.db.sql("delete from `tabSingles` where `doctype` = %s and `field` = %s", (ep.SETTINGS, ep.CUSTOMER_FIELD))
	if customer:
		frappe.db.sql(
			"insert into `tabSingles` (`doctype`, `field`, `value`) values (%s, %s, %s)",
			(ep.SETTINGS, ep.CUSTOMER_FIELD, customer),
		)


class Reached(Exception):
	"""The reservation went on to reserve."""


class Case(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Customer", STELCO) or not frappe.db.exists("Warehouse", FOR_MILL):
			self.skipTest("Advance Madhav Stelco or For Mill (EXTRA) is not on this site")
		self.qi = frappe.db.get_value("Company", COMPANY, "default_quality_inspection_warehouse")
		set_customer(STELCO)

	def tearDown(self):
		frappe.db.rollback()

	def stelco_work_order(self):
		wo = frappe.db.sql(
			"""select wo.name, wo.sales_order, wo.sales_order_item, wo.fg_warehouse from `tabWork Order` wo
			join `tabSales Order` so on so.name = wo.sales_order
			where so.customer = %s and wo.docstatus = 1 and ifnull(wo.sales_order_item, '') != ''
				and ifnull(wo.fg_warehouse, '') != ''
			order by wo.creation desc limit 1""",
			STELCO,
			as_dict=True,
		)
		if not wo:
			self.skipTest("no Work Order for an Advance Madhav Stelco order")
		return wo[0]

	def other_work_order(self):
		wo = frappe.db.sql(
			"""select wo.name, wo.sales_order, wo.sales_order_item, wo.fg_warehouse from `tabWork Order` wo
			join `tabSales Order` so on so.name = wo.sales_order
			where so.customer != %s and so.company = %s and wo.docstatus = 1
				and ifnull(wo.sales_order_item, '') != '' and ifnull(wo.fg_warehouse, '') != ''
			order by wo.creation desc limit 1""",
			(STELCO, COMPANY),
			as_dict=True,
		)
		if not wo:
			self.skipTest("no Work Order for another customer")
		return wo[0]

	def fwo(self, wo, **row):
		doc = frappe.new_doc("Finish Work Order")
		doc.company = COMPANY
		values = {"work_order": wo.name, "sales_order": wo.sales_order, "target_warehouse": wo.fg_warehouse}
		values.update(row)
		doc.append("pending_work_orders", values)
		return doc


class TestSetting(Case):
	def test_reads_the_customer(self):
		self.assertEqual(ep.extra_production_customer(), STELCO)
		set_customer(None)
		self.assertIsNone(ep.extra_production_customer())

	def test_stelco_order_is_extra_production(self):
		so = frappe.db.get_value("Sales Order", {"customer": STELCO, "docstatus": 1})
		other = frappe.db.get_value("Sales Order", {"customer": ["!=", STELCO], "docstatus": 1})
		self.assertTrue(ep.is_extra_production_order(so))
		self.assertFalse(ep.is_extra_production_order(other))
		self.assertFalse(ep.is_extra_production_order(None))
		set_customer(None)
		self.assertFalse(ep.is_extra_production_order(so))


class TestFinishWorkOrderWarehouse(Case):
	"""Save / Submit put For Mill (EXTRA) on the row and take QC off."""

	def test_stelco_row_goes_to_for_mill(self):
		doc = self.fwo(self.stelco_work_order())
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, FOR_MILL)
		self.assertEqual(cint(doc.pending_work_orders[0].quality_required), 0)

	def test_stelco_line_with_qc_ticked_has_no_qc(self):
		wo = self.stelco_work_order()
		frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", 1)
		doc = self.fwo(wo)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(cint(doc.pending_work_orders[0].quality_required), 0)
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, FOR_MILL)

	def test_stelco_row_saved_on_quality_inspection_moves_to_for_mill(self):
		doc = self.fwo(self.stelco_work_order(), target_warehouse=self.qi)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, FOR_MILL)

	def test_blank_warehouse_goes_to_for_mill(self):
		doc = self.fwo(self.stelco_work_order(), target_warehouse=None)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, FOR_MILL)

	def test_warehouse_the_user_picked_stays(self):
		doc = self.fwo(self.stelco_work_order(), target_warehouse=REJECTED)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, REJECTED)

	def test_unplanned_row_unchanged(self):
		wo = self.stelco_work_order()
		doc = self.fwo(wo, sales_order="", old_sales_order=wo.sales_order, make_it_unplanned=1)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, wo.fg_warehouse)

	def test_other_customer_unchanged(self):
		wo = self.other_work_order()
		frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", 0)
		doc = self.fwo(wo)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, wo.fg_warehouse)
		frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", 1)
		doc = self.fwo(wo)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, self.qi)
		self.assertEqual(cint(doc.pending_work_orders[0].quality_required), 1)

	def test_setting_empty_is_off(self):
		set_customer(None)
		wo = self.stelco_work_order()
		frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", 1)
		doc = self.fwo(wo)
		doc.apply_quality_inspection_warehouses()
		self.assertEqual(doc.pending_work_orders[0].target_warehouse, self.qi)


class TestNoReservation(Case):
	def reserve(self, wo, warehouse):
		line = frappe.db.get_value(
			"Sales Order Item", wo.sales_order_item, ["item_code", "length_size", "warehouse"], as_dict=True
		)
		with patch(f"{BWRT}.get_auto_reserve_available_qty", side_effect=Reached), patch(
			f"{BWRT}.validate_length_for_so_reservation"
		), patch("frappe.msgprint"), patch("madhav.madhav.utils.close_sales_order.skip_reservation_for_closed_order", return_value=False):
			return FinishWorkOrder.__new__(FinishWorkOrder).create_fg_stock_reservation(
				item_code=line.item_code, warehouse=warehouse or line.warehouse, qty=1, so_qty=1, name="R",
				stock_uom="Tonne", work_order=wo.name, sales_order=wo.sales_order,
				sales_order_item=wo.sales_order_item, batch_no=None, length=flt(line.length_size),
			)

	def test_stelco_production_is_not_reserved(self):
		# Even when the user keeps the order's own warehouse on the row.
		self.assertIsNone(self.reserve(self.stelco_work_order(), None))

	def test_other_customer_still_reserved(self):
		with self.assertRaises(Reached):
			self.reserve(self.other_work_order(), None)

	def test_setting_empty_reserves_stelco_as_before(self):
		set_customer(None)
		with self.assertRaises(Reached):
			self.reserve(self.stelco_work_order(), None)


class TestFetch(Case):
	"""Fetch shows For Mill (EXTRA) and no QC on the Stelco rows."""

	def open_work_order(self):
		wo = frappe.db.sql(
			"""select wo.name, wo.sales_order, wo.sales_order_item, wo.fg_warehouse from `tabWork Order` wo
			join `tabSales Order` so on so.name = wo.sales_order
			where wo.docstatus = 1 and wo.status in ('Not Started', 'In Process') and wo.company = %s
				and so.status in ('To Deliver and Bill', 'To Deliver') and so.customer != %s
				and ifnull(wo.sales_order_item, '') != ''
			order by wo.creation desc limit 1""",
			(COMPANY, STELCO),
			as_dict=True,
		)
		if not wo:
			self.skipTest("no open Work Order")
		return wo[0]

	def fetch(self, wo):
		from madhav.api import populate_pending_work_orders

		rows = populate_pending_work_orders({"company": COMPANY, "wo_number": wo.name})
		self.assertEqual(len(rows), 1)
		return rows[0]

	def test_stelco_row_fetched_on_for_mill_without_qc(self):
		wo = self.open_work_order()
		frappe.db.set_value("Sales Order", wo.sales_order, "customer", STELCO, update_modified=False)
		frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", 1)
		row = self.fetch(wo)
		self.assertEqual(row.fg_warehouse, FOR_MILL)
		self.assertEqual(cint(row.quality_required), 0)

	def test_other_row_fetched_as_before(self):
		wo = self.open_work_order()
		frappe.db.set_value("Sales Order Item", wo.sales_order_item, "quality_required", 1)
		row = self.fetch(wo)
		self.assertEqual(row.fg_warehouse, wo.fg_warehouse)
		self.assertEqual(cint(row.quality_required), 1)


class TestPatch(Case):
	def test_sets_stelco_when_empty_and_keeps_a_choice(self):
		from madhav.patches.v1_0 import mad254_extra_production_customer as patch_mod

		set_customer(None)
		self.assertEqual(patch_mod.set_default_customer(), STELCO)
		self.assertEqual(ep.extra_production_customer(), STELCO)
		other = frappe.db.get_value("Customer", {"name": ["!=", STELCO]})
		set_customer(other)
		self.assertIsNone(patch_mod.set_default_customer())
		self.assertEqual(ep.extra_production_customer(), other)


# ----------------------------------------------------------------------
# End to end: Production Plan -> Work Order -> Finish Work Order
# ----------------------------------------------------------------------

def _no_commit(*args, **kwargs):
	raise AssertionError("commit inside a rolled-back scenario")


def open_line(customer=None, not_customer=None):
	"""An open made line of an open order, planned qty still to give, no assorted length."""
	cond, params = "", {"company": COMPANY}
	if customer:
		cond += " and so.customer = %(customer)s"
		params["customer"] = customer
	if not_customer:
		cond += " and so.customer != %(not_customer)s"
		params["not_customer"] = not_customer
	return frappe.db.sql(
		f"""select soi.parent so, soi.name line, soi.item_code, soi.warehouse
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		join tabItem i on i.name = soi.item_code
		where so.docstatus = 1 and so.company = %(company)s and so.status in ('To Deliver and Bill', 'To Deliver')
			and soi.is_manufacture = 1 and ifnull(soi.assorted_length, '') = '' and soi.length_size > 3
			and i.has_batch_no = 1 and i.weight_per_meter > 0 and soi.delivered_qty = 0
			and ifnull(soi.quality_required, 0) = 0
			and exists (select 1 from tabBOM b where b.item = soi.item_code and b.is_default = 1 and b.docstatus = 1)
			{cond}
		order by so.creation desc limit 40""",
		params,
		as_dict=True,
	)


def rm_batch(bom_no, needed):
	# The BOM can hold a dummy raw material; the mill books billets (RM000085)
	# on the Finish Work Order (as test_fb12_fwo_correction does).
	for rm in frappe.get_all("BOM Item", filters={"parent": bom_no}, pluck="item_code") + ["RM000085"]:
		b = frappe.db.sql(
			"""select sbe.batch_no, sle.warehouse, sum(sbe.qty) qty from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.item_code = %s and sle.is_cancelled = 0 and sle.warehouse like 'Raw Material%%'
			group by sbe.batch_no, sle.warehouse having qty > %s order by qty desc limit 1""",
			(rm, needed),
			as_dict=True,
		)
		if b:
			return frappe._dict(item_code=rm, **b[0])
	return None


class EndToEnd(FrappeTestCase):
	"""Plan one order line, make its Work Order, fetch it on a Finish Work
	Order as the form does and submit it."""

	def setUp(self):
		if not frappe.db.exists("Customer", STELCO) or not frappe.db.exists("Warehouse", FOR_MILL):
			self.skipTest("Advance Madhav Stelco or For Mill (EXTRA) is not on this site")
		self.qi = frappe.db.get_value("Company", COMPANY, "default_quality_inspection_warehouse")
		set_customer(STELCO)
		self._commit = patch.object(frappe.db, "commit", _no_commit)
		self._commit.start()

	def tearDown(self):
		self._commit.stop()
		frappe.db.rollback()

	def plan(self, line):
		"""As the planner does: Get Items (the form then fills each row from the
		order line), Submit, Create > Work Order (made and submitted with the
		plan's length and pieces)."""
		from madhav.api import get_so_item_pcs, update_latest_wo_from_pp

		pp = frappe.new_doc("Production Plan")
		pp.company, pp.posting_date, pp.get_items_from = COMPANY, nowdate(), "Sales Order"
		pp.append("sales_orders", {"sales_order": line.so})
		pp.get_items()
		pp.po_items = [r for r in pp.po_items if r.sales_order_item == line.line]
		if not pp.po_items:
			return None
		for row in pp.po_items:  # production_plan.js, fetch_so_item_pcs
			r = frappe._dict(get_so_item_pcs(row.sales_order, row.item_code, row.sales_order_item) or {})
			row.length_size_m = r.length_size or 0
			row.po_no = r.po_no or ""
			row.assorted_length = r.assorted_length or ""
			row.customer = r.customer or ""
		pp.insert()
		pp.submit()
		pp.make_work_order()
		result = update_latest_wo_from_pp(pp.name)
		if (result or {}).get("failed"):
			return None
		return frappe.get_doc("Work Order", {"production_plan": pp.name})

	def produce(self, lines, qc=False):
		from madhav.api import populate_pending_work_orders

		for line in lines:
			if qc:
				frappe.db.set_value("Sales Order Item", line.line, "quality_required", 1)
			wo = self.plan(line)
			if not wo:
				continue
			fetched = populate_pending_work_orders({"company": COMPANY, "wo_number": wo.name})
			if len(fetched) != 1:
				continue
			w = fetched[0]
			pieces = min(cint(w.pending_pcs) or 5, 5)
			qty = flt(pieces * flt(w.length) * flt(w.weight_per_meter) / 1000, 3)
			rm = rm_batch(wo.bom_no, qty * 1.2)
			if not rm or qty <= 0:
				continue
			fwo = frappe.new_doc("Finish Work Order")
			fwo.company, fwo.posting_date = COMPANY, nowdate()
			# The fields Fetch fills in (finish_work_order.js, fetch_work_orders).
			fwo.append("pending_work_orders", {
				"work_order": w.name, "party": w.customer, "party_name": w.customer_name,
				"customer_name": w.customer_name, "quality_required": w.quality_required,
				"sales_order_qty": w.qty, "target_warehouse": w.fg_warehouse, "item": w.production_item,
				"item_name": w.item_name, "stock_uom": w.stock_uom, "grade": w.item_name, "pieces": w.pending_pcs,
				"length_size": w.length, "actual_average_length": w.length, "ready_pieces": pieces,
				"variation": w.variation_allowed, "actual_weight": w.weight_per_meter,
				"standard_weight": w.weight_per_meter, "actual_section_weight": w.weight_per_meter,
				"qty": flt(w.qty) - flt(w.produced_qty), "ready_qty": qty,
				"remaining_qty": flt(w.qty) - flt(w.produced_qty), "sales_order": w.sales_order,
				"deliver_as_qty": cint(w.deliver_as_qty),
			})
			fwo.append("raw_materials", {"source_warehouse": rm.warehouse, "item_code": rm.item_code,
				"batch_no": rm.batch_no, "qty": flt(qty * 1.08, 3)})
			fwo.insert()
			saved = frappe._dict(target=fwo.pending_work_orders[0].target_warehouse,
				quality_required=cint(fwo.pending_work_orders[0].quality_required), fetched=w)
			fwo.submit()
			return line, wo, frappe.get_doc("Finish Work Order", fwo.name), saved
		self.skipTest("no line could be planned and made on this site")

	def made(self, fwo):
		row = fwo.pending_work_orders[0]
		sle = frappe.db.sql(
			"""select sle.warehouse, sbe.batch_no, sbe.qty from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.voucher_no = %s and sle.item_code = %s and sle.actual_qty > 0 and sle.is_cancelled = 0""",
			(row.stock_entry_reference, row.item),
			as_dict=True,
		)
		self.assertEqual(len(sle), 1)
		return sle[0]

	def reservations(self, line):
		return frappe.get_all(
			"Stock Reservation Entry",
			filters={"voucher_detail_no": line.line, "docstatus": 1},
			fields=["name", "warehouse", "from_voucher_type", "from_voucher_no"],
		)

	def qi_stock(self, batch):
		return flt(frappe.db.sql(
			"""select sum(sbe.qty) from `tabSerial and Batch Entry` sbe
			join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
			where sbe.batch_no = %s and sbb.warehouse = %s and sbb.docstatus = 1 and sbb.is_cancelled = 0""",
			(batch, self.qi),
		)[0][0])


class TestStelcoEndToEnd(EndToEnd):
	def check_stelco(self, qc):
		line, wo, fwo, saved = self.produce(open_line(customer=STELCO), qc=qc)
		self.assertEqual(wo.sales_order, line.so)
		self.assertEqual(saved.fetched.fg_warehouse, FOR_MILL)  # what the form shows on Fetch
		self.assertEqual((saved.target, saved.quality_required), (FOR_MILL, 0))  # after Save
		made = self.made(fwo)
		self.assertEqual(made.warehouse, FOR_MILL)
		self.assertEqual([r for r in self.reservations(line) if r.from_voucher_no == fwo.name], [])
		self.assertFalse(frappe.db.exists("Stock Reservation Entry", {"from_voucher_no": fwo.name, "docstatus": 1}))
		self.assertEqual(self.qi_stock(made.batch_no), 0)
		# Free stock: nothing of the batch is reserved anywhere.
		self.assertFalse(frappe.db.sql(
			"""select 1 from `tabSerial and Batch Entry` e join `tabStock Reservation Entry` s on s.name = e.parent
			where e.batch_no = %s and s.docstatus = 1 and s.status not in ('Delivered', 'Cancelled')""",
			made.batch_no,
		))

	def test_stelco_plan_made_into_for_mill_free(self):
		self.check_stelco(qc=False)

	def test_stelco_line_with_qc_ticked_still_skips_qc(self):
		self.check_stelco(qc=True)


class TestOtherCustomerEndToEnd(EndToEnd):
	def test_normal_order_made_into_its_warehouse_and_reserved(self):
		line, wo, fwo, saved = self.produce(open_line(not_customer=STELCO))
		self.assertEqual(saved.fetched.fg_warehouse, wo.fg_warehouse)
		self.assertNotEqual(saved.target, FOR_MILL)
		made = self.made(fwo)
		self.assertEqual(made.warehouse, wo.fg_warehouse)
		sres = [r for r in self.reservations(line) if r.from_voucher_no == fwo.name]
		self.assertEqual(len(sres), 1)
		self.assertEqual(sres[0].warehouse, wo.fg_warehouse)
