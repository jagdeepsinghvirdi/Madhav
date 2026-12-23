# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""MAD-228: one Material Transfer between Madhav's own places under one GSTIN,
on real data (16 Dec copy). Every test rolls back.

Unit 3 keeps its galvanized steel under one item without batches and has no
reservations, so the reserved-stock cases receive a new batch of an open
order line's item into Finished Good (GI) U3 and reserve it for that line,
as the team would after the stock count.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from madhav.madhav.utils import own_transfer as ot
from madhav.madhav.utils.extra_production import extra_production_customer
from madhav.patches.v1_0 import mad228_link_unit_2_address as unit_2_patch
from madhav.patches.v1_0 import mad228_link_warehouse_addresses as link_patch

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FG3 = "Finished Good (GI) U3 - MUPL"
G4 = "Godown (MUPL-4) - MUPL"
G5 = "Godown (MUPL-5) - MUPL"
JWO = "Job Work Outward U3 - MUPL"
FG1 = "Finished Good (GI) U1 - MUPL"
FOR_MILL = "For Mill (EXTRA) - MUPL"
CC, BRANCH = "Unit 3 - MUPL", "Fabrication/Galvanization"
GI_ITEM = "FGG00001"  # Towers Parts: Unit 3's galvanized stock, no batches
U3_GSTIN, U1_GSTIN = "03AACCM7698B2ZH", "03AACCM7698B1ZI"
MOD = "madhav.madhav.utils.own_transfer"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
	_use_this_checkouts_hooks()


def tearDownModule():
	frappe.conf.developer_mode = _dev_mode
	_use_this_checkouts_hooks()


def _use_this_checkouts_hooks():
	# This checkout's hooks.py, not the copy another branch left in the cache.
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def stock_entry(purpose, rows, submit=True, **values):
	se = frappe.new_doc("Stock Entry")
	se.purpose = se.stock_entry_type = purpose
	se.company = COMPANY
	se.branch = BRANCH
	se.update(values)
	for r in rows:
		r = dict(r)
		r.setdefault("cost_center", CC)
		r.setdefault("branch", BRANCH)
		if r.get("batch_no"):
			r.setdefault("use_serial_batch_fields", 1)
		se.append("items", r)
	se.insert(ignore_permissions=True)
	if submit:
		se.submit()
	return se


def open_line(min_room=2.5):
	"""An open line, without QC, of a batch-managed item with room to reserve."""
	from madhav.madhav.doctype.batch_wise_reservation_tool import batch_wise_reservation_tool as bwrt

	lines = frappe.db.sql(
		"""select soi.parent so, soi.name line, soi.item_code
		from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent
		join `tabItem` i on i.name = soi.item_code
		where so.docstatus = 1 and so.company = %s and so.status in ('To Deliver and Bill', 'To Deliver')
			and i.has_batch_no = 1 and ifnull(soi.quality_required, 0) = 0 and ifnull(so.quality_required, 0) = 0
			and soi.stock_qty > soi.delivered_qty * ifnull(soi.conversion_factor, 1) + %s
		order by so.name desc limit 60""",
		(COMPANY, min_room),
		as_dict=True,
	)
	for line in lines:
		if flt(bwrt.get_so_line_allowance(line.so, line.line)) >= min_room:
			return line


def sres_of(line):
	return frappe.get_all(
		"Stock Reservation Entry",
		filters={"voucher_detail_no": line, "docstatus": 1},
		fields=["name", "warehouse", "reserved_qty", "delivered_qty", "from_voucher_type", "from_voucher_no"],
		order_by="creation",
	)


def reserved_in_bin(item_code, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "reserved_stock"), 3)


class TransferCase(FrappeTestCase):
	def setUp(self):
		_use_this_checkouts_hooks()
		link_patch.execute()
		unit_2_patch.execute()
		# As on live (off since Oct 2026): ERPNext then checks reserved stock when stock leaves a
		# warehouse. A local copy with it on let the reserved-stock cases pass while live refused them.
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)

	def tearDown(self):
		frappe.db.rollback()

	def run(self, result=None):
		try:
			return super().run(result)
		finally:
			frappe.db.rollback()

	def as_clerk(self):
		return patch(f"{MOD}.frappe.get_roles", return_value=["Stock User"])


class TestPlaceOfBusiness(TransferCase):
	def test_warehouses_find_their_place_and_gstin(self):
		self.assertEqual(ot.place_of(FG3), {"address": "MADHAV UDYOG PRIVATE LIMITED - Unit 3", "gstin": U3_GSTIN})
		self.assertEqual(ot.place_of(G4).address, "Madhav Udyog Pvt. Ltd. (Unit-3 Godown)")
		self.assertEqual(ot.place_of(G5).address, "Madhav Udyog Pvt Ltd (Godown-5)")
		self.assertEqual(ot.place_of(JWO).address, "MADHAV UDYOG PRIVATE LIMITED - Unit 3")  # from the group
		for wh in (G4, G5, JWO, "Raw Material U3 - MUPL"):
			self.assertEqual(ot.place_of(wh).gstin, U3_GSTIN, wh)
		self.assertEqual(ot.place_of(FG1).gstin, U1_GSTIN)
		self.assertEqual(ot.place_of("Finished Goods RD - MUPL").gstin, U1_GSTIN)

	def test_warehouses_outside_a_place_have_none(self):
		for wh in ("Quality Inspection - MUPL", FOR_MILL, "Goods In Transit - MUPL"):
			self.assertIsNone(ot.place_of(wh), wh)

	def test_patch_runs_twice_without_doubling(self):
		link_patch.execute()
		for address, warehouse in link_patch.LINKS:
			self.assertEqual(
				frappe.db.count("Dynamic Link", {"parent": address, "link_doctype": "Warehouse", "link_name": warehouse}),
				1,
			)


class TestAddressesAndGstin(TransferCase):
	def test_challan_and_e_waybill_addresses_between_two_places(self):
		se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G4}], submit=False)
		self.assertEqual(
			(se.source_warehouse_address, se.target_warehouse_address, se.bill_from_address, se.bill_to_address),
			("MADHAV UDYOG PRIVATE LIMITED - Unit 3", "Madhav Udyog Pvt. Ltd. (Unit-3 Godown)") * 2,
		)
		self.assertEqual((se.bill_from_gstin, se.bill_to_gstin), (U3_GSTIN, U3_GSTIN))
		self.assertEqual((se.bill_from_gst_category, se.bill_to_gst_category), ("Registered Regular",) * 2)

	def test_same_place_gets_no_e_waybill_addresses(self):
		se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": JWO}], submit=False)
		self.assertEqual(se.source_warehouse_address, se.target_warehouse_address)
		self.assertFalse(se.bill_from_address or se.bill_to_address)

	def test_typed_addresses_are_kept(self):
		se = stock_entry(
			"Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G5}],
			submit=False, bill_to_address="Madhav Udyog Pvt. Ltd. (Unit-3 Godown)",
		)
		self.assertEqual(se.bill_to_address, "Madhav Udyog Pvt. Ltd. (Unit-3 Godown)")
		self.assertEqual(se.target_warehouse_address, "Madhav Udyog Pvt Ltd (Godown-5)")

	def test_between_two_gstins_is_refused(self):
		with self.as_clerk(), self.assertRaises(frappe.ValidationError) as e:
			stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": FG1}])
		self.assertIn("GSTIN", str(e.exception))
		self.assertIn(U1_GSTIN, str(e.exception))

	def test_finance_head_may_go_ahead(self):
		with patch(f"{MOD}.frappe.get_roles", return_value=["Finance Head"]):
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": FG1}])
		self.assertEqual(se.docstatus, 1)

	def test_unknown_gstin_and_unit_2_are_not_refused(self):
		with self.as_clerk():
			stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": FOR_MILL}])
			# MAD-219's plates route waits for the team's answer on Unit 2's GSTIN.
			stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": "RFG U3 - MUPL",
				"t_warehouse": "Raw Material U2 - MUPL"}])

	def test_same_gstin_books_nothing_to_profit_and_loss(self):
		line = open_line()
		if not line:
			self.skipTest("no open line of a batch item")
		batch = frappe.get_doc({"doctype": "Batch", "item": line.item_code, "batch_id": "MAD228-GL"}).insert(ignore_permissions=True)
		stock_entry("Material Receipt", [{"item_code": line.item_code, "qty": 2, "t_warehouse": FG3, "basic_rate": 61000, "batch_no": batch.name}])
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": line.item_code, "qty": 2, "s_warehouse": FG3,
				"t_warehouse": G4, "batch_no": batch.name}])
		sles = frappe.get_all("Stock Ledger Entry", {"voucher_no": se.name, "is_cancelled": 0},
			["warehouse", "actual_qty", "stock_value_difference"])
		self.assertEqual(sorted((s.warehouse, flt(s.stock_value_difference, 2)) for s in sles),
			[(FG3, -122000.0), (G4, 122000.0)])
		self.assertFalse(frappe.get_all("GL Entry", {"voucher_no": se.name, "is_cancelled": 0}))


class ReservedCase(TransferCase):
	"""A new 2 t batch in Finished Good (GI) U3 reserved for an open line."""

	reserved = 2.0

	def setUp(self):
		super().setUp()
		self.line = open_line()
		if not self.line:
			self.skipTest("no open line of a batch item with room to reserve")
		self.item = self.line.item_code
		self.batch = frappe.get_doc({"doctype": "Batch", "item": self.item, "batch_id": "MAD228-T1"}).insert(
			ignore_permissions=True
		).name
		stock_entry("Material Receipt", [{"item_code": self.item, "qty": 2, "t_warehouse": FG3, "basic_rate": 60000,
			"batch_no": self.batch}])
		self.before = sres_of(self.line.line)
		self.sre = self.reserve(self.reserved)

	def reserve(self, qty, line=None, warehouse=FG3, pieces=20):
		line = line or self.line
		sre = frappe.new_doc("Stock Reservation Entry")
		sre.update(dict(
			item_code=self.item, warehouse=warehouse, company=COMPANY, voucher_type="Sales Order",
			voucher_no=line.so, voucher_detail_no=line.line,
			voucher_qty=frappe.db.get_value("Sales Order Item", line.line, "stock_qty"),
			stock_uom=frappe.db.get_value("Item", self.item, "stock_uom"), reserved_qty=qty, available_qty=qty,
			has_batch_no=1, reservation_based_on="Serial and Batch", use_serial_batch_fields=1,
			from_voucher_type="Batch Wise Reservation Tool",
		))
		sre.append("sb_entries", {"batch_no": self.batch, "qty": qty, "warehouse": warehouse, "pieces": pieces,
			"length": 6.0})
		sre.auto_reserve_serial_and_batch = lambda *a, **k: None
		sre.from_voucher_no = None
		sre.insert(ignore_permissions=True)
		sre.submit()
		return sre.name

	def move(self, qty, source=FG3, target=G4, submit=True):
		with self.as_clerk():
			return stock_entry("Material Transfer", [{"item_code": self.item, "qty": qty, "s_warehouse": source,
				"t_warehouse": target, "batch_no": self.batch}], submit=submit)

	def new_sres(self):
		before = {r.name for r in self.before}
		return [r for r in sres_of(self.line.line) if r.name not in before]

	def assertReservation(self, expected):
		"""expected: [(warehouse, qty)] of this test's reservations of the line."""
		got = sorted((r.warehouse, flt(r.reserved_qty, 3)) for r in self.new_sres())
		self.assertEqual(got, sorted(expected))


class TestReservedStockMoves(ReservedCase):
	def test_whole_reservation_moves_with_the_stock(self):
		self.move(2)
		self.assertReservation([(G4, 2.0)])
		row = frappe.db.get_value("Stock Reservation Entry", self.sre, ["warehouse", "status"], as_dict=True)
		self.assertEqual(row.warehouse, G4)  # same document, new warehouse
		self.assertEqual(frappe.db.get_value("Serial and Batch Entry", {"parent": self.sre}, "warehouse"), G4)
		self.assertEqual((reserved_in_bin(self.item, FG3), reserved_in_bin(self.item, G4)), (0.0, 2.0))

	def test_part_of_a_reserved_batch(self):
		self.move(0.5)
		self.assertReservation([(FG3, 1.5), (G4, 0.5)])
		split = next(r for r in self.new_sres() if r.warehouse == G4)
		# Same order line and source; pieces in proportion (20 pcs on 2 t).
		self.assertEqual(split.from_voucher_type, "Batch Wise Reservation Tool")
		self.assertEqual(frappe.db.get_value("Serial and Batch Entry", {"parent": split.name}, ["batch_no", "pieces"]),
			(self.batch, 5))
		self.assertEqual(frappe.db.get_value("Serial and Batch Entry", {"parent": self.sre}, "pieces"), 15)
		self.assertEqual((reserved_in_bin(self.item, FG3), reserved_in_bin(self.item, G4)), (1.5, 0.5))

	def test_order_line_total_does_not_change(self):
		before = flt(frappe.db.get_value("Sales Order Item", self.line.line, "stock_reserved_qty"), 3)
		self.move(0.5)
		self.assertEqual(flt(frappe.db.get_value("Sales Order Item", self.line.line, "stock_reserved_qty"), 3), before)

	def test_cancel_puts_the_whole_reservation_back(self):
		se = self.move(2)
		se.reload()
		se.cancel()
		self.assertReservation([(FG3, 2.0)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", self.sre, "warehouse"), FG3)
		self.assertEqual((reserved_in_bin(self.item, FG3), reserved_in_bin(self.item, G4)), (2.0, 0.0))

	def test_cancel_puts_a_part_back(self):
		se = self.move(0.5)
		se.reload()
		se.cancel()
		self.assertReservation([(FG3, 2.0)])
		self.assertEqual(frappe.db.get_value("Serial and Batch Entry", {"parent": self.sre}, "pieces"), 20)

	def test_transfer_back(self):
		self.move(2)
		self.move(2, source=G4, target=FG3)
		self.assertReservation([(FG3, 2.0)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", self.sre, "warehouse"), FG3)

	def test_to_job_work_outward_and_back(self):
		self.move(2, target=JWO)
		self.assertReservation([(JWO, 2.0)])
		self.move(1.2, source=JWO, target=FG3)
		self.assertReservation([(FG3, 1.2), (JWO, 0.8)])

	def test_cancel_after_the_reservation_moved_on(self):
		first = self.move(2)
		self.move(2, source=G4, target=G5)
		first.reload()
		# ERPNext refuses: the batch has left Godown-4 (cancel the later move first).
		with self.assertRaises(frappe.ValidationError):
			first.cancel()
		self.assertReservation([(G5, 2.0)])

	def test_godown_4_to_godown_5(self):
		self.move(2)
		self.move(2, source=G4, target=G5)
		self.assertReservation([(G5, 2.0)])

	def test_outside_own_places_nothing_changes(self):
		# For Mill has no place of business: ERPNext's behaviour as before. The reservation does
		# not follow the stock, so ERPNext refuses to take reserved stock out (negative stock off).
		with self.assertRaises(frappe.ValidationError):
			self.move(2, target=FOR_MILL)
		self.assertReservation([(FG3, 2.0)])

	def test_delivery_note_from_the_godown(self):
		from madhav.doc_events.delivery_note import make_delivery_note_custom

		se = self.move(2)
		dn = make_delivery_note_custom(self.line.so, kwargs={"for_reserved_stock": True, "selected_sre": [self.line.line]})
		rows = [r for r in dn.items if r.so_detail == self.line.line]
		self.assertEqual([r.warehouse for r in rows], [G4])
		dn.items = rows[:1]
		row = dn.items[0]
		row.idx, row.qty, row.batch_no, row.use_serial_batch_fields = 1, 1.0, self.batch, 1
		if row.meta.has_field("invoice_qty"):
			row.invoice_qty = row.qty
		if row.meta.has_field("pieces"):
			row.pieces = 10
		dn.insert(ignore_permissions=True)
		dn.submit()
		self.assertAlmostEqual(flt(frappe.db.get_value("Stock Reservation Entry", self.sre, "delivered_qty")), 1.0, 3)
		# The transfer can't be cancelled under a delivery made from it.
		se.reload()
		with self.assertRaises(frappe.ValidationError) as e:
			se.cancel()
		self.assertIn("Delivery Note", str(e.exception))


class TestFreeStockFirst(ReservedCase):
	reserved = 1.5

	def test_free_part_moves_first(self):
		self.move(0.5)  # the free 0.5 t: the reservation stays
		self.assertReservation([(FG3, 1.5)])

	def test_beyond_the_free_part_takes_the_reservation(self):
		self.move(1.0)
		self.assertReservation([(FG3, 1.0), (G4, 0.5)])

	def test_cancel_after_free_first(self):
		se = self.move(1.0)
		se.reload()
		se.cancel()
		self.assertReservation([(FG3, 1.5)])


class TestTwoOrdersOnOneBatch(ReservedCase):
	reserved = 1.0

	def setUp(self):
		super().setUp()
		self.other = open_line_other(self.line)
		if not self.other:
			self.skipTest("no second open line")
		self.item_other_ok = True

	def test_part_of_a_shared_batch_is_refused(self):
		self.reserve(1.0, line=self.other, pieces=10)
		with self.assertRaises(frappe.ValidationError) as e:
			self.move(1.5)
		self.assertIn("more than one order", str(e.exception))

	def test_all_of_a_shared_batch_moves_both(self):
		other_sre = self.reserve(1.0, line=self.other, pieces=10)
		self.move(2)
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", self.sre, "warehouse"), G4)
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", other_sre, "warehouse"), G4)


def open_line_other(line):
	"""Another open line of the same item, without QC, that takes reservations (MAD-254)."""
	rows = frappe.db.sql(
		"""select soi.parent so, soi.name line, soi.item_code
		from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status in ('To Deliver and Bill', 'To Deliver')
			and soi.item_code = %s and soi.name != %s
			and ifnull(soi.quality_required, 0) = 0 and ifnull(so.quality_required, 0) = 0
			and so.customer != %s
		limit 1""",
		(line.item_code, line.line, extra_production_customer() or ""),
		as_dict=True,
	)
	return rows[0] if rows else None


class TestScope(FrappeTestCase):
	def _doc(self, **kw):
		d = frappe._dict(purpose="Material Transfer", is_return=0, items=[frappe._dict(
			idx=1, item_code="X", s_warehouse=FG3, t_warehouse=G4)])
		d.update(kw)
		return d

	def setUp(self):
		link_patch.execute()
		unit_2_patch.execute()

	def tearDown(self):
		frappe.db.rollback()

	def test_own_places_are_in_scope(self):
		self.assertEqual(len(ot.reservation_rows(self._doc())), 1)

	def test_entries_with_their_own_reservation_logic_are_left_alone(self):
		for kw in ({"stock_transfer": "ST-1"}, {"qc_for_doctype": "Party Transfer"}, {"work_order": "WO-1"},
			{"is_return": 1}, {"purpose": "Repack"}):
			self.assertEqual(ot.reservation_rows(self._doc(**kw)), [], kw)

	def test_qc_and_other_gstin_rows_are_left_alone(self):
		qi = frappe.db.get_value("Company", COMPANY, "default_quality_inspection_warehouse") or "Quality Inspection - MUPL"
		doc = self._doc()
		doc["items"] = [
			frappe._dict(idx=1, item_code="X", s_warehouse=qi, t_warehouse=G4),
			frappe._dict(idx=2, item_code="X", s_warehouse=FG3, t_warehouse=FG1),
			frappe._dict(idx=3, item_code="X", s_warehouse=FG3, t_warehouse=FOR_MILL),
		]
		self.assertEqual(ot.reservation_rows(doc), [])

	def test_hooked_on_stock_entry(self):
		hooks = frappe.get_hooks("doc_events", app_name="madhav")["Stock Entry"]
		self.assertIn(f"{MOD}.set_transfer_addresses", hooks["before_validate"])
		self.assertIn(f"{MOD}.refuse_cross_gstin_transfer", hooks["before_submit"])
		self.assertIn(f"{MOD}.release_reservations_for_transfer", hooks["before_submit"])
		self.assertIn(f"{MOD}.reserve_moved_stock", hooks["on_submit"])
		self.assertIn(f"{MOD}.take_back_moved_reservations", hooks["before_cancel"])
		self.assertIn(f"{MOD}.restore_reservations_after_transfer_cancel", hooks["on_cancel"])
		# The guard runs before the reservations leave the source.
		order = hooks["before_submit"]
		self.assertLess(order.index(f"{MOD}.refuse_cross_gstin_transfer"),
			order.index(f"{MOD}.release_reservations_for_transfer"))


class TestChallanPrint(TransferCase):
	def test_challan_shows_both_places_the_gstin_and_the_batch(self):
		import json
		import os

		folder = os.path.join(os.path.dirname(ot.__file__), "..", "print_format", "material_transfer_challan")
		with open(os.path.join(folder, "material_transfer_challan.json")) as f:
			pf = json.load(f)
		with open(os.path.join(folder, "material_transfer_challan.html")) as f:
			pf["html"] = f.read()
		# A copy kept in the database only (no module file), rolled back.
		pf.update({"name": "MAD228 Challan Test", "standard": "No", "module": None})
		frappe.get_doc(pf).insert(ignore_permissions=True)

		line = open_line()
		if not line:
			self.skipTest("no open line of a batch item")
		batch = frappe.get_doc({"doctype": "Batch", "item": line.item_code, "batch_id": "MAD228-PR"}).insert(
			ignore_permissions=True).name
		stock_entry("Material Receipt", [{"item_code": line.item_code, "qty": 2, "t_warehouse": FG3, "basic_rate": 61000,
			"batch_no": batch}])
		se = stock_entry("Material Transfer", [
			{"item_code": GI_ITEM, "qty": 1.5, "s_warehouse": FG3, "t_warehouse": G4},
			{"item_code": line.item_code, "qty": 2, "s_warehouse": FG3, "t_warehouse": G4, "batch_no": batch, "pieces": 25},
		], vehicle_no="PB23M5540", mode_of_transport="Road", distance=12)
		html = frappe.get_print("Stock Entry", se.name, print_format="MAD228 Challan Test")
		for text in ("Delivery Challan - Stock Transfer", "Dispatch From:", "MADHAV UDYOG PRIVATE LIMITED - Unit 3",
			"Ship To:", "Madhav Udyog Pvt. Ltd. (Unit-3 Godown)", "Sirhind - 140406", U3_GSTIN, batch, "PB23M5540",
			"3.500 MT", G4, "730820"):
			self.assertIn(text, html)
		self.assertNotIn(U1_GSTIN, html)


class TestEWaybillData(TransferCase):
	"""India Compliance builds a same-GSTIN e-Waybill from the entry (no API call)."""

	def test_payload(self):
		from india_compliance.gst_india.utils import load_doc
		from india_compliance.gst_india.utils.e_waybill import EWaybillData, update_transaction

		settings = frappe.get_cached_doc("GST Settings")
		keep = {k: settings.get(k) for k in ("enable_api", "enable_e_waybill", "enable_e_waybill_for_sc", "sandbox_mode")}
		settings.update({"enable_api": 1, "enable_e_waybill": 1, "enable_e_waybill_for_sc": 1, "sandbox_mode": 0})  # as on live
		try:
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 3, "s_warehouse": FG3, "t_warehouse": G4}],
				mode_of_transport="Road", vehicle_no="PB23M5540", distance=12)
			se = load_doc("Stock Entry", se.name, "submit")
			update_transaction(se, frappe._dict(sub_supply_type="For Own Use", vehicle_no="PB23M5540",
				mode_of_transport="Road", distance=12, gst_vehicle_type="Regular"))
			data = EWaybillData(se).get_data()
		finally:
			settings.update(keep)
		self.assertEqual((data["supplyType"], data["subSupplyType"], data["docType"]), ("O", 5, "CHL"))
		self.assertEqual((data["fromGstin"], data["toGstin"]), (U3_GSTIN, U3_GSTIN))
		self.assertEqual((data["fromPincode"], data["toPincode"]), (147301, 140406))
		self.assertAlmostEqual(flt(data["totalValue"]), flt(se.total_outgoing_value), 2)


class TestPlaceOfSupply(TransferCase):
	"""Team feedback 17 (demo MUST26-11490): saved while the GST API was off, the
	entry had no Place of Supply and its e-Waybill failed on
	``place_of_supply.split``."""

	def gst_api(self, on):
		settings = frappe.get_cached_doc("GST Settings")
		keep = {k: settings.get(k) for k in ("enable_api", "enable_e_waybill", "enable_e_waybill_for_sc", "sandbox_mode")}
		settings.update({"enable_api": on, "enable_e_waybill": 1, "enable_e_waybill_for_sc": 1, "sandbox_mode": 0})
		self.addCleanup(settings.update, keep)

	def e_waybill_data(self, name):
		from india_compliance.gst_india.utils import load_doc
		from india_compliance.gst_india.utils.e_waybill import EWaybillData, update_transaction

		self.gst_api(1)
		se = load_doc("Stock Entry", name, "submit")
		update_transaction(se, frappe._dict(sub_supply_type="For Own Use", vehicle_no="PB23M5540",
			mode_of_transport="Road", distance=12, gst_vehicle_type="Regular"))
		return EWaybillData(se).get_data()

	def test_filled_with_the_api_off(self):
		self.gst_api(0)
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G5}])
		self.assertEqual(se.place_of_supply, "03-Punjab")
		self.assertEqual(frappe.db.get_value("Stock Entry", se.name, "place_of_supply"), "03-Punjab")

	def test_e_waybill_builds_for_an_entry_saved_with_the_api_off(self):
		self.gst_api(0)
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G5}])
		data = self.e_waybill_data(se.name)
		self.assertEqual((data["fromGstin"], data["toGstin"]), (U3_GSTIN, U3_GSTIN))
		self.assertEqual((data["fromStateCode"], data["actToStateCode"], data["docType"]), (3, 3, "CHL"))

	def test_with_the_api_on_too(self):
		self.gst_api(1)
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G4}])
		self.assertEqual(se.place_of_supply, "03-Punjab")

	def test_same_place_needs_none(self):
		self.gst_api(0)
		se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": JWO}],
			submit=False)
		self.assertFalse(se.place_of_supply)

	def test_a_value_already_there_is_kept(self):
		self.gst_api(0)
		se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G5}],
			submit=False, place_of_supply="04-Chandigarh")
		self.assertEqual(se.place_of_supply, "04-Chandigarh")

	def test_patch_fills_a_submitted_entry(self):
		from madhav.patches.v1_0 import mad228_fill_place_of_supply as pos_patch

		self.gst_api(0)
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G5}])
			other = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G4}])
		# as MUST26-11490 was saved before this fix
		frappe.db.set_value("Stock Entry", se.name, "place_of_supply", None)
		frappe.db.set_value("Stock Entry", other.name, {"place_of_supply": None, "ewaybill": "391000000001"})
		with self.assertRaises(AttributeError):
			self.e_waybill_data(se.name)
		modified = frappe.db.get_value("Stock Entry", se.name, "modified")
		pos_patch.execute()
		pos_patch.execute()
		self.assertEqual(frappe.db.get_value("Stock Entry", se.name, ["place_of_supply", "modified"]),
			("03-Punjab", modified))
		self.assertFalse(frappe.db.get_value("Stock Entry", other.name, "place_of_supply"))  # e-Waybill made: left alone
		self.assertEqual(self.e_waybill_data(se.name)["fromStateCode"], 3)

	def test_cancel_without_an_e_waybill(self):
		self.gst_api(0)
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": G5}])
		se.reload()
		se.cancel()
		self.assertEqual(se.docstatus, 2)


RFG3, RM2, RFG2 = "RFG U3 - MUPL", "Raw Material U2 - MUPL", "RFG U2 - MUPL"
U2_ADDRESS = "Madhav Udyog Pvt Ltd - Unit 2"


class TestUnit2AndUnit3(TransferCase):
	"""Harsh, 18 Dec: Unit 2 <-> Unit 3 "just like different godowns" (two GSTINs, one site)."""

	def test_unit_2_has_its_place_and_gstin(self):
		for wh in (RM2, RFG2, "STORE-U2 - MUPL"):
			self.assertEqual(ot.place_of(wh), {"address": U2_ADDRESS, "gstin": U1_GSTIN}, wh)
		unit_2_patch.execute()
		self.assertEqual(frappe.db.count("Dynamic Link", {"parent": U2_ADDRESS, "link_doctype": "Warehouse",
			"link_name": "Unit 2 - MUPL"}), 1)

	def test_unit_3_to_unit_2_and_back_by_a_clerk(self):
		with self.as_clerk():
			there = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": RFG3, "t_warehouse": RM2}])
			back = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": RFG2, "t_warehouse": FG3}])
		for se in (there, back):
			self.assertEqual(se.docstatus, 1)
			# no vehicle, no e-Waybill
			self.assertFalse(se.bill_from_address or se.bill_to_address or se.place_of_supply)
			self.assertFalse(frappe.get_all("GL Entry", {"voucher_no": se.name, "is_cancelled": 0}))
		self.assertEqual((there.source_warehouse_address, there.target_warehouse_address),
			("MADHAV UDYOG PRIVATE LIMITED - Unit 3", U2_ADDRESS))

	def test_unit_2_to_unit_3_godowns_stays_refused(self):
		for target in (G5, G4):
			with self.as_clerk(), self.assertRaises(frappe.ValidationError) as e:
				stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": RFG2, "t_warehouse": target}])
			self.assertIn(U3_GSTIN, str(e.exception))

	def test_other_two_gstin_pairs_stay_refused(self):
		with self.as_clerk(), self.assertRaises(frappe.ValidationError):
			stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": FG3, "t_warehouse": FG1}])

	def test_unit_2_and_unit_1_share_a_gstin(self):
		with self.as_clerk():
			se = stock_entry("Material Transfer", [{"item_code": GI_ITEM, "qty": 1, "s_warehouse": RFG2, "t_warehouse": FG1}],
				submit=False)
		self.assertEqual((se.bill_from_gstin, se.bill_to_gstin), (U1_GSTIN, U1_GSTIN))

	def test_receipt_into_raw_material_u2_and_rfg_u3_still_refused(self):
		from madhav.doc_events import unit_receipt_guard

		for wh in (RM2, RFG3):
			with patch.object(unit_receipt_guard.frappe, "get_roles", return_value=["Stock User"]), \
				self.assertRaises(frappe.ValidationError) as e:
				stock_entry("Material Receipt", [{"item_code": GI_ITEM, "qty": 1, "t_warehouse": wh, "basic_rate": 60000}])
			self.assertIn("Material Transfer", str(e.exception))


class TestUnit2ReservedStock(ReservedCase):
	def test_reservation_moves_to_unit_2_and_back_on_cancel(self):
		se = self.move(2, target=RM2)
		self.assertReservation([(RM2, 2.0)])
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", self.sre, "warehouse"), RM2)
		se.reload()
		se.cancel()
		self.assertReservation([(FG3, 2.0)])

	def test_part_moves_to_unit_2(self):
		self.move(0.5, target=RM2)
		self.assertReservation([(FG3, 1.5), (RM2, 0.5)])
