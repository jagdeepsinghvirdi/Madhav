# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-243 (team 17 Dec 2026): "When a Material [Request] is partially linked to a Purchase Order,
creating a subsequent Purchase Order from that Material [Request] should fetch only the remaining
pending quantity rather than the full original quantity."

ERPNext's mapping takes Material Request qty less Ordered Qty, which counts submitted orders only.
Live / local RDMR26-01056: SS002531 (2) and SS001571 (4) are on draft MUPORD26-02125, yet a new
Purchase Order from it took both again in full; Save then refused it ("over limit").

Real Material Requests of the local production copy; every test rolls back.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from erpnext.controllers.status_updater import OverAllowanceError
from erpnext.stock.doctype.material_request.material_request import make_purchase_order as erpnext_make_po
from madhav.doc_events import purchase_order as po_events
from madhav.doc_events.test_fb16_po_cancelled_mr import ADDRESS, BRANCH, COST_CENTER, SERIES, fill
from madhav.madhav.override import material_request as override

_dev_mode = None


def setUpModule():
	# This checkout's hooks, not the copy another checkout may have left in the cache.
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	frappe.conf.developer_mode = 1
	_reset_hooks()


def _reset_hooks():
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_reset_hooks()


def pending_material_request(min_rows=2):
	"""A submitted Purchase Material Request of MUPL with at least ``min_rows`` rows that are on
	no Purchase Order at all (not even a draft)."""
	return frappe.db.sql_list(
		"""select mr.name from `tabMaterial Request` mr
		where mr.docstatus = 1 and mr.material_request_type = 'Purchase' and mr.status != 'Stopped'
			and mr.company = 'MADHAV UDYOG PRIVATE LIMITED'
			and (select count(*) from `tabMaterial Request Item` mri where mri.parent = mr.name
				and mri.ordered_qty = 0 and ifnull(mri.received_qty, 0) = 0 and mri.stock_qty >= 2
				and not exists (select 1 from `tabPurchase Order Item` poi
					where poi.material_request_item = mri.name and poi.docstatus < 2)) >= %s
			and not exists (select 1 from `tabPurchase Order Item` poi
				where poi.material_request = mr.name and poi.docstatus < 2)
		order by mr.creation desc limit 1""",
		min_rows,
	)


class Base(FrappeTestCase):
	def setUp(self):
		for dt, name in (("Address", ADDRESS), ("Branch", BRANCH), ("Cost Center", COST_CENTER)):
			if not frappe.db.exists(dt, name):
				self.skipTest(f"{dt} {name} not on this site")
		found = pending_material_request()
		if not found:
			self.skipTest("no pending Purchase Material Request")
		self.mr = found[0]
		self.all_rows = {r.name: r for r in frappe.get_all("Material Request Item", {"parent": self.mr},
			["name", "item_code", "stock_qty", "qty", "conversion_factor"], order_by="idx")}
		# the rows the tests cut (1 unit, half): 2 or more in stock UOM
		self.rows = {k: r for k, r in self.all_rows.items() if flt(r.stock_qty) >= 2}
		if len(self.rows) < 2:
			self.skipTest("Material Request without two rows of 2 or more")
		self.supplier = frappe.db.get_value(
			"Purchase Order", {"docstatus": 1, "naming_series": SERIES}, "supplier", order_by="creation desc"
		)
		self.shown = []
		self._msg = patch.object(override, "_note", side_effect=lambda m: self.shown.append(m))
		self._msg.start()

	def tearDown(self):
		self._msg.stop()
		frappe.db.rollback()

	def draft(self, qty_by_row=None, mr=None):
		"""A draft order from the Material Request (as the team does), rows cut to ``qty_by_row``
		({Material Request Item: stock qty}; a row not named is dropped)."""
		po = erpnext_make_po(mr or self.mr)
		po.supplier = self.supplier
		if qty_by_row is not None:
			po.items = [d for d in po.items if d.material_request_item in qty_by_row]
			for d in po.items:
				d.qty = qty_by_row[d.material_request_item] / flt(d.conversion_factor or 1)
				d.stock_qty = qty_by_row[d.material_request_item]
		fill(po).insert()
		return po

	def mapped(self, target_doc=None):
		return {d.material_request_item: flt(d.stock_qty) for d in override.make_purchase_order(self.mr, target_doc).items}


class TestMapping(Base):
	def test_draft_order_is_counted(self):
		first, second = list(self.rows)[:2]
		part = flt(self.rows[first].stock_qty / 2, 3)
		draft = self.draft({first: part, second: self.rows[second].stock_qty})
		# ERPNext alone: both rows again in full (the team's report)
		old = {d.material_request_item: flt(d.stock_qty) for d in erpnext_make_po(self.mr).items}
		self.assertEqual(old[first], self.rows[first].stock_qty)
		self.assertEqual(old[second], self.rows[second].stock_qty)
		new = self.mapped()
		self.assertAlmostEqual(new[first], self.rows[first].stock_qty - part, places=3)
		self.assertNotIn(second, new)  # all of it on the draft
		self.assertEqual(len(self.shown), 1)
		self.assertIn(draft.name, self.shown[0])
		self.assertIn("draft", self.shown[0])
		# the new order carries the text too (its form shows it: the dialog closes on opening it)
		po = override.make_purchase_order(self.mr)
		self.assertIn(draft.name, po.get_onload().get(override.ONLOAD_KEY) or "")
		self.assertIn("madhav_mr_note", po.as_dict().get("__onload") or {})
		# the rows not on any order come in full
		for name, r in self.all_rows.items():
			if name not in (first, second):
				self.assertEqual(new[name], r.stock_qty)

	def test_qty_follows_the_conversion_factor(self):
		first = list(self.rows)[0]
		self.draft({first: 1})
		po = override.make_purchase_order(self.mr)
		row = next(d for d in po.items if d.material_request_item == first)
		self.assertAlmostEqual(row.stock_qty, self.rows[first].stock_qty - 1, places=3)
		self.assertAlmostEqual(row.qty, (self.rows[first].stock_qty - 1) / flt(row.conversion_factor or 1), places=3)
		self.assertAlmostEqual(flt(row.amount), flt(row.qty) * flt(row.rate), places=2)

	def test_everything_on_drafts_is_refused_with_the_orders(self):
		draft = self.draft()
		with self.assertRaises(frappe.ValidationError) as ctx:
			override.make_purchase_order(self.mr)
		self.assertIn(draft.name, str(ctx.exception))
		self.assertIn("Nothing is left to order", str(ctx.exception))

	def test_submitted_order_as_before(self):
		"""ERPNext already leaves out what submitted orders hold: same figures, no message."""
		first = list(self.rows)[0]
		po = self.draft({first: 1})
		frappe.db.sql("update `tabPurchase Order` set docstatus = 1 where name = %s", po.name)
		frappe.db.sql("update `tabPurchase Order Item` set docstatus = 1 where parent = %s", po.name)
		frappe.db.set_value("Material Request Item", first, "ordered_qty", 1)
		self.assertAlmostEqual(self.mapped()[first], self.rows[first].stock_qty - 1, 3)
		self.assertEqual(self.shown, [])

	def test_cancelled_order_not_counted(self):
		first = list(self.rows)[0]
		po = self.draft({first: 1})
		frappe.db.sql("update `tabPurchase Order` set docstatus = 2 where name = %s", po.name)
		self.assertEqual(self.mapped()[first], self.rows[first].stock_qty)
		self.assertEqual(self.shown, [])

	def test_get_items_into_an_order_that_already_has_part(self):
		"""Purchase Order > Get Items From > Material Request on a saved draft that already holds
		part of a row: only the rest comes in, and its own rows count once."""
		first = list(self.rows)[0]
		po = self.draft({first: 1})
		other = self.draft({first: 1})
		po = override.make_purchase_order(self.mr, frappe.as_json(frappe.get_doc("Purchase Order", po.name).as_dict()))
		rows = [d for d in po.items if d.material_request_item == first]
		self.assertEqual(sorted(flt(d.stock_qty, 3) for d in rows), [1, flt(self.rows[first].stock_qty - 2, 3)])
		self.assertIn(other.name, self.shown[0])

	def test_get_items_into_a_new_order_with_a_typed_row(self):
		first = list(self.rows)[0]
		target = frappe.new_doc("Purchase Order")
		target.append("items", {"item_code": self.rows[first].item_code, "qty": 2, "stock_qty": 2, "conversion_factor": 1,
			"material_request": self.mr, "material_request_item": first, "name": "new-purchase-order-item-1"})
		po = override.make_purchase_order(self.mr, frappe.as_json(target.as_dict()))  # as the form sends it
		rows = [d for d in po.items if d.material_request_item == first]
		self.assertEqual(sorted(flt(d.stock_qty, 3) for d in rows), [2, flt(self.rows[first].stock_qty - 2, 3)])

	def test_overrides_registered(self):
		import madhav.hooks

		over = madhav.hooks.override_whitelisted_methods
		self.assertEqual(over["erpnext.stock.doctype.material_request.material_request.make_purchase_order"],
			"madhav.madhav.override.material_request.make_purchase_order")
		self.assertEqual(over["erpnext.stock.doctype.material_request.material_request.make_purchase_order_based_on_supplier"],
			"madhav.madhav.override.material_request.make_purchase_order_based_on_supplier")
		self.assertIn(override.make_purchase_order, frappe.whitelisted)
		self.assertIn(override.make_purchase_order_based_on_supplier, frappe.whitelisted)


class TestSaveCheck(Base):
	def test_second_order_over_the_request_is_refused_naming_the_draft(self):
		first = list(self.rows)[0]
		draft = self.draft({first: 1})
		po = erpnext_make_po(self.mr)  # ERPNext's full qty, as before the change
		po.supplier = self.supplier
		with self.assertRaises(OverAllowanceError) as ctx:
			fill(po).insert()
		msg = str(ctx.exception)
		self.assertIn(draft.name, msg)
		self.assertIn(self.rows[first].item_code, msg)
		self.assertIn(self.mr, msg)
		self.assertIn("{0} at most".format(flt(self.rows[first].stock_qty - 1, 3)), msg)

	def test_up_to_the_request_saves(self):
		first = list(self.rows)[0]
		self.draft({first: 1})
		po = override.make_purchase_order(self.mr)
		po.supplier = self.supplier
		fill(po).insert()
		self.assertTrue(po.name)

	def test_resave_of_the_same_draft_does_not_count_itself(self):
		po = self.draft()
		po.reload()
		po.save()

	def test_allowance_kept(self):
		first = list(self.rows)[0]
		self.draft({first: 1})
		po = erpnext_make_po(self.mr)
		po.supplier = self.supplier
		po.items = [d for d in po.items if d.material_request_item == first]
		real = frappe.db.get_single_value

		def single(doctype, field, *a, **k):
			if doctype == "Stock Settings" and field == "mr_qty_allowance":
				return 100.0 / flt(self.rows[first].stock_qty) + 0.01  # just over 1 unit of room
			return real(doctype, field, *a, **k)

		with patch.object(po_events.frappe.db, "get_single_value", side_effect=single):
			fill(po).insert()
		self.assertTrue(po.name)


class TestOnTheTeamsRequest(FrappeTestCase):
	"""RDMR26-01056 of the local copy (live 16 Dec): SS002531 and SS001571 on draft MUPORD26-02125."""

	def tearDown(self):
		frappe.db.rollback()

	def test_rows_on_the_draft_left_out(self):
		rows = frappe.get_all("Purchase Order Item", {"parent": "MUPORD26-02125", "docstatus": 0,
			"material_request": "RDMR26-01056"}, pluck="material_request_item")
		if len(rows) != 2:
			self.skipTest("MUPORD26-02125 not as on 16 Dec")
		old = {d.material_request_item for d in erpnext_make_po("RDMR26-01056").items}
		self.assertTrue(set(rows) <= old)  # ERPNext alone: taken again
		shown = []
		with patch.object(override, "_note", side_effect=lambda m: shown.append(m)):
			new = override.make_purchase_order("RDMR26-01056")
		mapped = {d.material_request_item for d in new.items}
		self.assertFalse(set(rows) & mapped)
		self.assertEqual(mapped, old - set(rows))
		self.assertIn("MUPORD26-02125 (draft)", shown[0])
