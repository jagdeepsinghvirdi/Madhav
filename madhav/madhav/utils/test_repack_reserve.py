"""MAD-234 (team, 17 Dec 2026): "in repack we need the option to reserve the
stock against the party order in the repack voucher."

Unit tests of the checks (mocked), plus one Repack submitted and cancelled
on the local copy's own data (rolled back by the runner).
"""
import json
import os
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt

from madhav.madhav.utils import repack_reserve as rr

MOD = "madhav.madhav.utils.repack_reserve"
BWRT = "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool"
FG = "Finished Goods RD - MUPL"


def _row(**kw):
	r = frappe._dict(name="r2", idx=2, item_code="FG001415", t_warehouse=FG, s_warehouse=None, qty=0.59,
		transfer_qty=0.59, conversion_factor=1, pieces=1, average_length=11.5)
	r.update(kw)
	r.set = lambda k, v: r.__setitem__(k, v)
	return r


def _doc(rows, **kw):
	d = frappe._dict(doctype="Stock Entry", name="RDST26-TEST", purpose="Repack", stock_entry_type="Repack",
		docstatus=0, company="MADHAV UDYOG PRIVATE LIMITED", items=rows)
	d.update(kw)
	return d


def _line(**kw):
	l = frappe._dict(name="L41", parent="SO-1", idx=41, item_code="FG001415", stock_qty=3.28, qty=3.28,
		delivered_qty=0, conversion_factor=1, pieces=4, length_size=11.5, quality_required=0)
	l.update(kw)
	return l


_MSGPRINT = frappe.msgprint


def _msgprint(*args, **kw):
	"""frappe.throw raises from inside msgprint: keep that, record the rest."""
	if kw.get("raise_exception"):
		return _MSGPRINT(*args, **kw)


class CheckRows(unittest.TestCase):
	"""validate_repack_reservations with the order side mocked."""

	def _run(self, doc, line=None, order=None, allowance=10.0, reserved=0.0, open_lines=None, has_batch=1):
		line = line or _line()
		order = order or frappe._dict(docstatus=1, status="To Deliver and Bill")
		with patch(f"{MOD}._so_line", return_value=line), \
			patch(f"{MOD}.open_lines", return_value=open_lines if open_lines is not None else [line]), \
			patch(f"{MOD}._staged_overflow", return_value=0), \
			patch(f"{BWRT}.get_so_line_allowance", **({"side_effect": allowance} if callable(allowance) else {"return_value": allowance})), \
			patch(f"{BWRT}.get_base_reserved_qty", return_value=reserved), \
			patch("madhav.madhav.utils.qc_line.refuse_qc_line_from_qc_warehouse") as qc, \
			patch("madhav.madhav.utils.assorted_length.line_takes_any_length", return_value=False), \
			patch.object(frappe.db, "get_value", return_value=order), \
			patch.object(frappe.db, "get_single_value", return_value=20), \
			patch.object(frappe, "get_cached_value", return_value=has_batch), \
			patch.object(frappe, "msgprint", side_effect=_msgprint) as msg:
			rr.validate_repack_reservations(doc)
		return qc, msg

	def test_no_order_chosen_changes_nothing(self):
		row = _row()
		self._run(_doc([row]))
		self.assertIsNone(row.get(rr.LINE_FIELD))

	def test_line_chosen_is_labelled(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41")
		qc, msg = self._run(_doc([row]))
		self.assertIn("#41", row.custom_reserve_line)
		self.assertIn("11.5 m", row.custom_reserve_line)
		qc.assert_called_once_with("L41", FG, "SO-1", idx=2)
		self.assertFalse([c for c in msg.call_args_list if not c.kwargs.get("raise_exception")])

	def test_only_open_line_is_picked_when_none_chosen(self):
		row = _row(custom_reserve_sales_order="SO-1")
		self._run(_doc([row]))
		self.assertEqual(row.custom_reserve_so_detail, "L41")

	def test_line_of_the_rows_length_is_picked(self):
		row = _row(custom_reserve_sales_order="SO-1", average_length=8.65)
		lines = [_line(), _line(name="L40", idx=40, length_size=8.65)]
		with patch(f"{MOD}.open_lines", return_value=lines):
			self.assertEqual(rr._pick_line(row, "SO-1"), "L40")

	def test_several_lines_and_no_length_match_asks_for_the_line(self):
		row = _row(custom_reserve_sales_order="SO-1", average_length=8.85)
		lines = [_line(), _line(name="L40", idx=40, length_size=8.65)]
		with patch(f"{MOD}.open_lines", return_value=lines):
			with self.assertRaisesRegex(frappe.ValidationError, "2 open lines"):
				rr._pick_line(row, "SO-1")

	def test_source_row_is_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", s_warehouse="Rejected - MUPL", t_warehouse=None)
		with self.assertRaisesRegex(frappe.ValidationError, "only a finished row"):
			self._run(_doc([row]))

	def test_closed_order_is_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41")
		with self.assertRaisesRegex(frappe.ValidationError, "is Closed"):
			self._run(_doc([row]), order=frappe._dict(docstatus=1, status="Closed"))

	def test_line_of_another_item_is_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41")
		with self.assertRaisesRegex(frappe.ValidationError, "is for <strong>FG000911</strong>"):
			self._run(_doc([row]), line=_line(item_code="FG000911"))

	def test_line_of_another_order_is_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41")
		with self.assertRaisesRegex(frappe.ValidationError, "not a line of"):
			self._run(_doc([row]), line=_line(parent="SO-2"))

	def test_more_than_the_line_and_the_orders_20_percent_is_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41", qty=4.0, transfer_qty=4.0)
		with self.assertRaisesRegex(frappe.ValidationError, "can still take: 3.5 t"):
			self._run(_doc([row]), allowance=3.5)

	def test_past_the_line_within_the_20_percent_is_noted_not_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41", qty=3.5, transfer_qty=3.5)
		_qc, msg = self._run(_doc([row]), allowance=3.9)
		self.assertIn("still needs 3.28 t", msg.call_args[0][0])
		self.assertEqual(row.custom_reserve_so_detail, "L41")

	def test_two_rows_on_one_line_count_together(self):
		a = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41", qty=2.0, transfer_qty=2.0)
		b = _row(name="r3", idx=3, custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41", qty=2.0,
			transfer_qty=2.0)
		seen = []

		def allowance(so, line, already_staged_qty=0, **kw):
			seen.append(already_staged_qty)
			return 3.0 - already_staged_qty

		with self.assertRaisesRegex(frappe.ValidationError, "Row #3"):
			self._run(_doc([a, b]), allowance=allowance)
		self.assertEqual(seen, [0, 2.0])

	def test_item_without_batches_is_refused(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41")
		with self.assertRaisesRegex(frappe.ValidationError, "has no batches"):
			self._run(_doc([row]), has_batch=0)

	def test_length_not_the_lines_is_only_noted(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41", average_length=8.85)
		_qc, msg = self._run(_doc([row]))
		self.assertIn("is for 11.5 m", msg.call_args[0][0])

	def test_other_entry_types_drop_the_order(self):
		row = _row(custom_reserve_sales_order="SO-1", custom_reserve_so_detail="L41")
		rr.validate_repack_reservations(_doc([row], purpose="Material Transfer", stock_entry_type="Material Transfer"))
		self.assertIsNone(row.custom_reserve_sales_order)
		self.assertIsNone(row.custom_reserve_so_detail)


class CancelPath(unittest.TestCase):
	def test_refused_after_a_delivery_note_delivered_from_it(self):
		doc = _doc([], docstatus=1)
		with patch(f"{MOD}.read_log", return_value=[{"tool": "BWRT-1", "sales_order": "SO-1", "rows": ["r2"]}]), \
			patch.object(frappe.db, "get_value", return_value=1), \
			patch(f"{MOD}._delivered_from", return_value=(("SRE-1", 0.59),)), \
			patch(f"{MOD}._delivery_notes", return_value=["DCA/26-27/1"]), \
			patch.object(frappe, "get_doc") as get_doc:
			with self.assertRaisesRegex(frappe.ValidationError, "Cancel <strong>DCA/26-27/1</strong> first"):
				rr.release_repack_reservations(doc)
		get_doc.assert_not_called()

	def test_tools_are_cancelled_before_the_stock_goes(self):
		doc = _doc([], docstatus=1)
		tool = frappe._dict(flags=frappe._dict())
		tool.cancel = lambda: tool.__setitem__("cancelled", True)
		with patch(f"{MOD}.read_log", return_value=[{"tool": "BWRT-1", "sales_order": "SO-1", "rows": ["r2"]}]), \
			patch.object(frappe.db, "get_value", return_value=1), \
			patch(f"{MOD}._delivered_from", return_value=()), \
			patch.object(frappe, "get_doc", return_value=tool), \
			patch.object(frappe, "msgprint"):
			rr.release_repack_reservations(doc)
		self.assertTrue(tool.cancelled)

	def test_already_cancelled_tool_is_left(self):
		doc = _doc([], docstatus=1)
		with patch(f"{MOD}.read_log", return_value=[{"tool": "BWRT-1", "sales_order": "SO-1", "rows": ["r2"]}]), \
			patch.object(frappe.db, "get_value", return_value=2), \
			patch.object(frappe, "get_doc") as get_doc:
			rr.release_repack_reservations(doc)
		get_doc.assert_not_called()


class Wiring(unittest.TestCase):
	def test_hooks(self):
		import madhav.hooks as h

		se = h.doc_events["Stock Entry"]
		self.assertIn(f"{MOD}.validate_repack_reservations", se["validate"])
		self.assertIn(f"{MOD}.reserve_repack_rows", se["on_submit"])
		self.assertIn(f"{MOD}.release_repack_reservations", se["before_cancel"])

	def test_fields_in_fixture(self):
		path = os.path.join(os.path.dirname(rr.__file__), "..", "..", "fixtures", "custom_field.json")
		fields = {f["name"]: f for f in json.load(open(path))}
		for name in ("custom_reserve_sales_order", "custom_reserve_so_detail", "custom_reserve_line",
				"custom_reservation_tool"):
			self.assertIn(f"Stock Entry Detail-{name}", fields)
			self.assertEqual(fields[f"Stock Entry Detail-{name}"]["no_copy"], 1)
		order = fields["Stock Entry Detail-custom_reserve_sales_order"]
		self.assertEqual(order["options"], "Sales Order")
		self.assertIn("t_warehouse", order["depends_on"])


class OnLocalData(unittest.TestCase):
	"""A real Repack: a free batch in, a Tested item's open line's item out."""

	@classmethod
	def setUpClass(cls):
		frappe.conf.developer_mode = 1  # this checkout's hooks

	def setUp(self):
		frappe.db.savepoint("mad234")

	def tearDown(self):
		frappe.db.rollback(save_point="mad234")
		frappe.message_log = []

	def _fixture(self):
		line = frappe.db.sql(
			"""select soi.name, soi.parent, soi.item_code, soi.length_size
			from `tabSales Order Item` soi
			inner join `tabSales Order` so on so.name = soi.parent
			inner join tabItem i on i.name = soi.item_code and i.has_batch_no = 1
			where so.docstatus = 1 and so.status in ('To Deliver and Bill', 'To Deliver')
				and ifnull(soi.quality_required, 0) = 0 and soi.stock_qty - soi.delivered_qty > 1
				and so.company = 'MADHAV UDYOG PRIVATE LIMITED'
			order by so.creation desc limit 1""",
			as_dict=True,
		)
		src = frappe.db.sql(
			"""select b.item_code, b.warehouse from tabBin b inner join tabItem i on i.name = b.item_code
			where b.warehouse = 'Rejected - MUPL' and b.actual_qty > 0.2 and i.has_batch_no = 1 limit 1""",
			as_dict=True,
		)
		if not line or not src:
			self.skipTest("no open line or rejected stock on this copy")
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		batches = [b for b in get_batch_qty(warehouse=src[0].warehouse, item_code=src[0].item_code) if flt(b.qty) > 0.1]
		if not batches:
			self.skipTest("no batch")
		return line[0], src[0], batches[0]

	def _repack(self, line, src, batch, reserve=True):
		b = frappe.db.get_value("Batch", batch.batch_no, ["pieces", "average_length", "section_weight"], as_dict=True)
		qty = min(flt(batch.qty, 3), 0.5)
		se = frappe.new_doc("Stock Entry")
		se.update({"stock_entry_type": "Repack", "purpose": "Repack", "company": "MADHAV UDYOG PRIVATE LIMITED",
			"branch": "Rolling Division", "cost_center": "Rolling Division - MUPL"})
		common = {"qty": qty, "pieces": b.pieces, "section_weight": b.section_weight, "use_serial_batch_fields": 1,
			"required_stock_in_pieces": 1, "cost_center": "Rolling Division - MUPL"}
		se.append("items", dict(common, item_code=src.item_code, s_warehouse=src.warehouse, batch_no=batch.batch_no,
			average_length=b.average_length))
		row = se.append("items", dict(common, item_code=line.item_code, t_warehouse=FG, is_finished_item=1,
			average_length=flt(line.length_size) or b.average_length))
		if reserve:
			row.custom_reserve_sales_order = line.parent
			row.custom_reserve_so_detail = line.name
		return se

	def _sres(self, line):
		return frappe.get_all("Stock Reservation Entry", filters={"voucher_detail_no": line.name, "docstatus": 1,
			"from_voucher_type": "Batch Wise Reservation Tool"}, fields=["name", "reserved_qty", "warehouse", "from_voucher_no"])

	def test_submit_reserves_and_cancel_releases(self):
		line, src, batch = self._fixture()
		se = self._repack(line, src, batch)
		se.insert()
		se.submit()
		tool = rr.read_log(se)[0]["tool"]
		sres = [s for s in self._sres(line) if s.from_voucher_no == tool]
		self.assertEqual(len(sres), 1)
		self.assertAlmostEqual(flt(sres[0].reserved_qty), flt(se.items[1].transfer_qty), 3)
		self.assertEqual(sres[0].warehouse, FG)
		se.reload()
		se.cancel()
		self.assertEqual(frappe.db.get_value("Batch Wise Reservation Tool", tool, "docstatus"), 2)
		self.assertFalse([s for s in self._sres(line) if s.from_voucher_no == tool])

	def test_no_order_no_reservation(self):
		line, src, batch = self._fixture()
		se = self._repack(line, src, batch, reserve=False)
		se.insert()
		se.submit()
		self.assertEqual(rr.read_log(se), [])
