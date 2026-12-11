# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Material Issue from For Mill: batches picked by themselves (team feedback 12, MAD-050).

The team (10 Dec 2026): released reservations go to For Mill and are then
issued "via material issue voucher but in material issue voucher if batches
are selected automatically then it will make the task easy."

Before: a row with no batch was saved blank; on Submit ERPNext put the qty in
one hidden bundle, with no pieces or length on the row.

Real For Mill (EXTRA) stock on the local copy; every test rolls back.
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.utils.repack_batches import get_repack_batch_options

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
FOR_MILL = "For Mill (EXTRA) - MUPL"
COST_CENTER = "Rolling Division - MUPL"
BRANCH = "Rolling Division"


def setUpModule():
	global _dev_mode
	_dev_mode = frappe.conf.developer_mode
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


def free_batches(item_code):
	return [o for o in get_repack_batch_options(item_code, FOR_MILL) if o.free_qty > 0.0005]


def find_item(min_free=3, reserved=False):
	"""An item in For Mill with at least ``min_free`` free batches (and, with
	``reserved``, a batch partly or wholly reserved among the first ones)."""
	items = frappe.db.sql_list(
		"""
		select sle.item_code from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.warehouse = %s and sle.is_cancelled = 0
		group by sle.item_code
		having count(distinct sbe.batch_no) between 3 and 25 and sum(sign(sle.actual_qty) * abs(sbe.qty)) > 1
		order by sle.item_code
		""",
		FOR_MILL,
	)
	for item in items:
		opts = get_repack_batch_options(item, FOR_MILL)
		free = [o for o in opts if o.free_qty > 0.0005 and o.free_pieces > 0]
		if len(free) < min_free:
			continue
		if reserved and not any(o.reservations for o in opts):
			continue
		return item
	return None


def issue(rows, submit=False):
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = "Material Issue"
	se.purpose = "Material Issue"
	se.company = COMPANY
	se.from_warehouse = FOR_MILL
	se.cost_center = COST_CENTER
	se.branch = BRANCH
	for r in rows:
		r.setdefault("s_warehouse", FOR_MILL)
		r.setdefault("cost_center", COST_CENTER)
		r.setdefault("branch", BRANCH)
		se.append("items", r)
	se.insert(ignore_permissions=True)
	if submit:
		se.submit()
	return se


class Base(FrappeTestCase):
	reserved = False

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.item = find_item(reserved=cls.reserved)

	def setUp(self):
		# FrappeTestCase reloads the site config after each class: hooks from this checkout.
		frappe.conf.developer_mode = 1
		_reset_hooks()
		if not self.item:
			self.skipTest("no item with enough free batches in For Mill on this copy")
		self.free = free_batches(self.item)

	def tearDown(self):
		frappe.db.rollback()


class TestFill(Base):
	def test_qty_takes_oldest_batches_and_splits(self):
		b1, b2 = self.free[0], self.free[1]
		want = flt(b1.free_qty + b2.free_qty / 2, 3)
		se = issue([{"item_code": self.item, "qty": want}])
		self.assertEqual([r.batch_no for r in se.items], [b1.batch_no, b2.batch_no])
		self.assertAlmostEqual(flt(se.items[0].qty), flt(b1.free_qty), places=3)
		self.assertEqual(cint(se.items[0].pieces), b1.free_pieces)
		self.assertAlmostEqual(sum(flt(r.qty) for r in se.items), want, places=3)
		for r, b in zip(se.items, (b1, b2)):
			self.assertEqual(r.s_warehouse, FOR_MILL)
			self.assertEqual(r.cost_center, COST_CENTER)
			self.assertAlmostEqual(flt(r.average_length), flt(b.length), places=3)
			self.assertGreater(cint(r.pieces), 0)
			self.assertTrue(cint(r.use_serial_batch_fields))

	def test_pieces_take_whole_bars(self):
		b1, b2 = self.free[0], self.free[1]
		want = b1.free_pieces + 1
		se = issue([{"item_code": self.item, "qty": 1, "pieces": want}])
		self.assertEqual([(r.batch_no, cint(r.pieces)) for r in se.items], [(b1.batch_no, b1.free_pieces), (b2.batch_no, 1)])

	def test_split_rows_stay_next_to_their_row(self):
		b1 = self.free[0]
		se = issue([
			{"item_code": self.item, "qty": flt(b1.free_qty + 0.01, 3)},
			{"item_code": self.item, "qty": 0.01},
		])
		self.assertEqual(len(se.items), 3)
		self.assertEqual([r.idx for r in se.items], [1, 2, 3])
		self.assertEqual(se.items[0].batch_no, b1.batch_no)
		self.assertEqual(se.items[1].batch_no, self.free[1].batch_no)
		# The second row starts where the first stopped, not on the same stock again.
		self.assertEqual(se.items[2].batch_no, self.free[1].batch_no)
		self.assertAlmostEqual(flt(se.items[1].qty) + flt(se.items[2].qty), 0.02, places=3)

	def test_submit_books_each_batch(self):
		b1, b2 = self.free[0], self.free[1]
		se = issue([{"item_code": self.item, "qty": flt(b1.free_qty + 0.05, 3)}], submit=True)
		moved = dict(frappe.db.sql(
			"""select sbe.batch_no, sum(sbe.qty) from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.voucher_no = %s and sle.is_cancelled = 0 group by sbe.batch_no""",
			se.name,
		))
		self.assertAlmostEqual(flt(moved[b1.batch_no]), -flt(b1.free_qty), places=3)
		self.assertAlmostEqual(flt(moved[b2.batch_no]), -0.05, places=3)


class TestUserStaysInCharge(Base):
	def test_typed_batch_is_kept(self):
		last = self.free[-1]
		se = issue([{"item_code": self.item, "qty": 0.01, "batch_no": last.batch_no, "use_serial_batch_fields": 1}])
		self.assertEqual([(r.batch_no, flt(r.qty)) for r in se.items], [(last.batch_no, 0.01)])

	def test_row_edited_after_the_fill_is_kept(self):
		b1, b2 = self.free[0], self.free[1]
		se = issue([{"item_code": self.item, "qty": flt(b1.free_qty + 0.05, 3)}])
		# The user swaps the second row for a newer batch and lowers it.
		last = self.free[-1]
		se.items[1].batch_no = last.batch_no
		se.items[1].qty = 0.02
		se.save()
		self.assertEqual([(r.batch_no, flt(r.qty, 3)) for r in se.items],
			[(b1.batch_no, flt(b1.free_qty, 3)), (last.batch_no, 0.02)])

	def test_cleared_batch_is_filled_again_around_the_others(self):
		b1 = self.free[0]
		se = issue([
			{"item_code": self.item, "qty": 0.01, "batch_no": b1.batch_no, "use_serial_batch_fields": 1},
			{"item_code": self.item, "qty": 0.02},
		])
		# The typed 0.01 of the oldest batch is not handed out a second time.
		self.assertEqual(se.items[1].batch_no, b1.batch_no if b1.free_qty >= 0.03 else self.free[1].batch_no)
		self.assertLessEqual(sum(flt(r.qty) for r in se.items if r.batch_no == b1.batch_no), flt(b1.free_qty) + 0.0005)


class TestFreeStockOnly(Base):
	reserved = True

	def test_never_a_reserved_batch(self):
		opts = get_repack_batch_options(self.item, FOR_MILL)
		total_free = flt(sum(o.free_qty for o in opts), 3)
		se = issue([{"item_code": self.item, "qty": total_free}])
		by_batch = {o.batch_no: o for o in opts}
		self.assertTrue(se.items)
		for r in se.items:
			self.assertLessEqual(flt(r.qty), flt(by_batch[r.batch_no].free_qty) + 0.0005)
		fully_reserved = {o.batch_no for o in opts if o.free_qty <= 0.0005}
		self.assertFalse(fully_reserved & {r.batch_no for r in se.items})

	def test_more_than_the_free_stock_is_refused(self):
		total_free = flt(sum(o.free_qty for o in get_repack_batch_options(self.item, FOR_MILL)), 3)
		with self.assertRaises(frappe.ValidationError) as ctx:
			issue([{"item_code": self.item, "qty": flt(total_free + 1, 3)}])
		self.assertIn("1.0 t more is needed", str(ctx.exception))
		frappe.clear_messages()


class TestOnlyForMillMaterialIssue(Base):
	def test_other_warehouse_left_alone(self):
		fg = "Finished Goods RD - MUPL"
		se = frappe.new_doc("Stock Entry")
		se.stock_entry_type = "Material Issue"
		se.purpose = "Material Issue"
		se.company = COMPANY
		se.append("items", {"item_code": self.item, "s_warehouse": fg, "qty": 0.01, "cost_center": COST_CENTER})
		se.insert(ignore_permissions=True)
		self.assertFalse(se.items[0].batch_no)

	def test_material_transfer_left_alone(self):
		se = frappe.new_doc("Stock Entry")
		se.stock_entry_type = "Material Transfer"
		se.purpose = "Material Transfer"
		se.company = COMPANY
		se.append("items", {
			"item_code": self.item, "s_warehouse": FOR_MILL, "t_warehouse": "Finished Goods RD - MUPL",
			"qty": 0.01, "cost_center": COST_CENTER,
		})
		se.insert(ignore_permissions=True)
		self.assertFalse(se.items[0].batch_no)


class TestFixes2(Base):
	"""fb12 fixes2 (local browser check, 11 Dec 2026): on RDST26-00839 the row
	Cost Center stayed blank when the header was set first, and a row lowered
	from 0.625 to 0.5 t kept its pieces."""

	def test_blank_row_cost_center_takes_the_header(self):
		b1 = self.free[0]
		se = issue([{"item_code": self.item, "qty": flt(b1.free_qty + 0.01, 3), "cost_center": None, "branch": None}])
		self.assertEqual(len(se.items), 2)
		self.assertEqual([r.cost_center for r in se.items], [COST_CENTER, COST_CENTER])
		if frappe.get_meta("Stock Entry Detail").has_field("branch"):
			self.assertEqual([r.branch for r in se.items], [BRANCH, BRANCH])

	def test_row_cost_center_typed_is_kept(self):
		other = frappe.db.get_value(
			"Cost Center", {"company": COMPANY, "is_group": 0, "name": ["!=", COST_CENTER]}, "name"
		)
		se = issue([{"item_code": self.item, "qty": 0.01, "cost_center": other}])
		self.assertEqual(se.items[0].cost_center, other)

	def _filled_row(self):
		b = self.free[0]
		if b.free_pieces < 3:
			self.skipTest("oldest free batch in For Mill has fewer than 3 bars")
		se = issue([{"item_code": self.item, "qty": flt(b.free_qty, 3)}])
		self.assertEqual([(r.batch_no, cint(r.pieces)) for r in se.items], [(b.batch_no, b.free_pieces)])
		return se, b

	def test_lowered_qty_pieces_follow(self):
		from madhav.madhav.utils.reserved_length_groups import _pieces_for_qty

		se, b = self._filled_row()
		low = flt(b.free_qty / b.free_pieces * 1.5, 3)  # one and a half bars: 2 bars
		se.items[0].qty = low
		se.save()
		self.assertEqual(flt(se.items[0].qty, 3), low)
		self.assertEqual(cint(se.items[0].pieces), _pieces_for_qty({"qty": b.free_qty, "pieces": b.free_pieces}, low))
		self.assertEqual(cint(se.items[0].pieces), 2)
		# Raised back to the whole batch: all its bars again.
		se.items[0].qty = flt(b.free_qty, 3)
		se.save()
		self.assertEqual(cint(se.items[0].pieces), b.free_pieces)

	def test_pieces_typed_with_the_qty_are_kept(self):
		se, b = self._filled_row()
		se.items[0].qty = flt(b.free_qty / 2, 3)
		se.items[0].pieces = b.free_pieces - 1
		se.save()
		self.assertEqual(cint(se.items[0].pieces), b.free_pieces - 1)
