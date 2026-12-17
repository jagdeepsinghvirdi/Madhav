# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""PO Sheet: loose ends of team feedback 7 (3 Dec 2026).

1. RFD after a customer return: the returned weight is not ready to dispatch;
   it is pending again (team, Q6: rejected material is not delivered).
2. The Excel / CSV export's Total row matches the screen's: no total for
   lengths and Rate, an order line's figures once per line.
3. Ready is matched to the order line through the Finish row's Work Order,
   not only by order + item + length.
"""

import csv
import io
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.madhav.report.po_sheet import bulk as po_bulk
from madhav.madhav.report.po_sheet import po_sheet
from madhav.madhav.report.po_sheet.qc_columns import PcQty, qc_figures
from madhav.madhav.report.po_sheet.test_po_sheet import SO, FakeBulk, _fake_get_all, fb7_line, fb7_pwo, fb7_rows


def _by_line(rows):
	return {r["sales_order_item"]: r for r in rows}


# ---------------------------------------------------------------------------
# 1. RFD after a customer return
# ---------------------------------------------------------------------------
class TestReturnIsNotReadyToDispatch(FrappeTestCase):
	"""10 pcs / 10 t ordered, made and delivered; the customer returns 4 pcs / 4 t."""

	def _row(self, qc=0, returned=(4, 4.0)):
		line = fb7_line("L1", pieces=10, qty=10.0, quality_required=qc)
		bulk = FakeBulk([line], pwo=[fb7_pwo("P1", ready_qty=10.0, ready_pieces=10)],
			dispatch={"L1": (10 - returned[0], 10.0 - returned[1])}, returned={"L1": returned})
		return fb7_rows(bulk)[0]

	def _check(self, row):
		# Before: QC Accepted 10, so RFD = 10 - 6 = 4 t of stock that sits in Rejected.
		self.assertEqual((row["rfd_pc"], row["rfd"]), (0, 0))
		self.assertEqual((row["qc_accepted_pc"], row["clearence"]), (6, 6.0))
		self.assertEqual((row["qc_rejected_pc"], row["after_clr_rejected"]), (4, 4.0))
		self.assertEqual((row["pending_ready_pc"], row["pending_ready_weight"]), (4, 4.0))
		self.assertEqual((row["under_inspection_pc"], row["pending_clr"]), (0, 0))
		self.assertEqual((row["dispatch_pcs"], row["dispatch_weight"]), (6, 6.0))
		self.assertEqual((row["balance_pcs"], row["balance_weight"]), (4, 4.0))

	def test_line_without_qc(self):
		self._check(self._row(qc=0))

	def test_line_with_qc_made_straight_into_finished_goods(self):
		self._check(self._row(qc=1))

	def test_no_return_no_change(self):
		row = self._row(returned=(0, 0))
		self.assertEqual((row["clearence"], row["after_clr_rejected"], row["pending_ready_weight"], row["rfd"]),
			(10.0, 0, 0, 0))

	def test_return_and_rfd_stock_left(self):
		# 10 made, 8 delivered, 3 of them returned: 2 t still ready, the 3 t pending again.
		f = qc_figures(False, PcQty(10, 10), PcQty(5, 5), ready=PcQty(10, 10), returned=PcQty(3, 3))
		self.assertEqual((f["rfd_pc"], f["rfd"]), (2, 2))
		self.assertEqual((f["pending_ready_pc"], f["pending_ready_weight"]), (3, 3))

	def test_return_goes_on_the_first_batch_row_only(self):
		line = fb7_line("L1", pieces=10, qty=10.0)
		bulk = FakeBulk([line], pwo=[fb7_pwo("P1", ready_qty=6.0, ready_pieces=6),
			fb7_pwo("P2", ready_qty=4.0, ready_pieces=4)],
			dispatch={"L1": (6, 6.0)}, returned={"L1": (4, 4.0)})
		rows = fb7_rows(bulk, show_batch_wise=1)
		self.assertEqual([r["after_clr_rejected"] for r in rows], [4.0, 0])
		self.assertEqual(sum(r["clearence"] for r in rows), 6.0)


RETURN_ROWS = [
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-A", docstatus=1, qty=40.06, pieces=147, parent="DN-1"),
	frappe._dict(doctype="Delivery Note Item", so_detail="LINE-A", docstatus=1, qty=-10.0, pieces=37, parent="DN-R"),
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-B", docstatus=1, qty=1.0, pieces=8,
		parent="SINV-STOCK", dn_detail=None, delivery_note=None),
	frappe._dict(doctype="Sales Invoice Item", so_detail="LINE-B", docstatus=1, qty=-0.5, pieces=4,
		parent="SINV-RET", dn_detail=None, delivery_note=None),
	frappe._dict(doctype="Sales Invoice", name="SINV-STOCK", update_stock=1),
	frappe._dict(doctype="Sales Invoice", name="SINV-RET", update_stock=1),
]


class TestReturnedPerLine(FrappeTestCase):
	def _returned(self, line):
		with patch.object(po_bulk.frappe, "get_all", side_effect=_fake_get_all(RETURN_ROWS)):
			d = po_bulk.LineDispatch([line])
			return getattr(d, "returned", lambda l: (0, 0))(line)

	def test_delivery_note_return(self):
		self.assertEqual(self._returned("LINE-A"), (37, 10.0))

	def test_update_stock_credit_note(self):
		self.assertEqual(self._returned("LINE-B"), (4, 0.5))

	def test_line_without_return(self):
		self.assertEqual(self._returned("LINE-C"), (0, 0))


class TestReturnOnRealData(FrappeTestCase):
	"""A third of a real delivered line returned into Rejected: RFD stays, Pending To Ready rises."""

	def tearDown(self):
		frappe.db.rollback()

	def _case(self):
		return frappe.db.sql(
			"""select dn.name dn, dni.name dni, dni.so_detail line, dni.qty, dni.pieces, so.name so, dni.item_code
			from `tabDelivery Note Item` dni
			join `tabDelivery Note` dn on dn.name = dni.parent
			join `tabSales Order` so on so.name = dni.against_sales_order
			join `tabSales Order Item` soi on soi.name = dni.so_detail
			where dn.docstatus = 1 and dn.is_return = 0 and ifnull(dni.custom_deliver_as_qty, 0) = 0
				and ifnull(dn.per_returned, 0) = 0 and so.docstatus = 1
				and so.status not in ('Closed', 'Completed') and soi.is_manufacture = 1
				and dni.qty >= 1 and dni.pieces >= 6 and ifnull(dni.serial_and_batch_bundle, '') != ''
			order by dn.posting_date desc, dn.name desc limit 1""", as_dict=True)

	def _row(self, c):
		rows = po_sheet.get_data(frappe._dict(sales_order=c.so, type="Manufacturing", item_code=[c.item_code]))
		return _by_line(rows)[c.line]

	def test_partial_return(self):
		import madhav.hooks  # noqa: F401  Madhav's patches, as the web workers load them
		from madhav.madhav.override import sales_return as sr

		case = self._case()
		if not case:
			self.skipTest("no delivered order line to return")
		c = case[0]
		before = self._row(c)
		ret = sr.make_delivery_note_return(c.dn)
		ret.items = [r for r in ret.items if r.dn_detail == c.dni]
		back = flt(c.qty / 3, 3)
		ret.items[0].qty = -back
		ret.insert()
		ret.submit()
		pieces = cint(ret.items[0].pieces)
		after = self._row(c)

		self.assertAlmostEqual(after["dispatch_weight"], before["dispatch_weight"] - back, places=3)
		self.assertAlmostEqual(after["after_clr_rejected"], before["after_clr_rejected"] + back, places=3)
		self.assertEqual(after["qc_rejected_pc"], before["qc_rejected_pc"] + pieces)
		if before["pending_ready_pc"] > 0:
			self.assertEqual(after["pending_ready_pc"], before["pending_ready_pc"] + pieces)
		else:
			# Pending To Ready is never below 0 (team feedback 11, 2.1): a line
			# with more ready than ordered can stay at 0 after the return.
			self.assertGreaterEqual(after["pending_ready_pc"], 0)
			self.assertLessEqual(after["pending_ready_pc"], pieces)
		self.assertGreaterEqual(after["pending_ready_weight"], before["pending_ready_weight"])
		if before["clearence"] >= back:
			# The return is not ready to dispatch (it rose by `back` before).
			self.assertEqual(after["rfd_pc"], before["rfd_pc"])
			self.assertAlmostEqual(after["rfd"], before["rfd"], places=3)
			self.assertAlmostEqual(after["clearence"], before["clearence"] - back, places=3)
			self.assertAlmostEqual(after["pending_clr"], before["pending_clr"], places=3)

		ret.reload()
		ret.cancel()
		undone = self._row(c)
		for f in ("rfd", "clearence", "after_clr_rejected", "pending_ready_weight", "dispatch_weight"):
			self.assertAlmostEqual(undone[f], before[f], places=3, msg=f)


# ---------------------------------------------------------------------------
# 2. Export Total row
# ---------------------------------------------------------------------------
class TestExportTotalRow(FrappeTestCase):
	def _rows(self):
		# Line L1 has two batch rows, line L2 one row. Since team feedback 13
		# (MAD-201) the order line's own figures (SO, Pending To Ready, SO
		# Balance) are on its first batch row only; they used to repeat.
		common = dict(length=12, rate=50, assorted_length="", sales_order=SO.name)
		return [
			dict(common, sales_order_item="L1", pcs=10, total_weight=5.0, ready_weight=3.0, pending_ready_weight=2.0,
				dispatch_weight=1.0, balance_weight=4.0, rfd=2.0, clearence=3.0),
			# Dispatch is per batch row since team feedback 10 (3.2): this batch sent nothing.
			dict(common, sales_order_item="L1", pcs=None, total_weight=None, ready_weight=1.5, pending_ready_weight=None,
				dispatch_weight=0, balance_weight=None, rfd=1.5, clearence=1.5),
			dict(common, sales_order_item="L2", pcs=4, total_weight=2.0, ready_weight=2.0, pending_ready_weight=0,
				dispatch_weight=2.0, balance_weight=0, rfd=0, clearence=2.0),
		]

	def _total(self, rows, show_batch_wise=1):
		total = getattr(po_sheet, "export_total_row", None)
		if not total:
			self.fail("no export total row")
		return total(po_sheet.get_columns({"show_batch_wise": show_batch_wise}), rows)

	def test_order_figures_once_per_line(self):
		t = self._total(self._rows())
		self.assertEqual((t["pcs"], t["total_weight"]), (14, 7.0))
		self.assertEqual((t["dispatch_weight"], t["balance_weight"]), (3.0, 4.0))

	def test_batch_figures_add_up(self):
		t = self._total(self._rows())
		self.assertEqual((t["ready_weight"], t["clearence"]), (6.5, 6.5))

	def test_no_total_for_length_and_rate(self):
		t = self._total(self._rows())
		for f in ("length", "assorted_length", "rate"):
			self.assertNotIn(f, t)
		# Team feedback 13 (MAD-201): Pending To Ready is the line's, on its first
		# row; RFD is each batch's: both add up now (they had no total before).
		self.assertEqual((t["pending_ready_weight"], t["rfd"]), (2.0, 3.5))

	def test_mixed_figures_total_with_one_row_per_line(self):
		rows = [r for r in self._rows() if not (r["sales_order_item"] == "L1" and r["ready_weight"] == 1.5)]
		t = self._total(rows, show_batch_wise=0)
		self.assertEqual((t["pending_ready_weight"], t["rfd"]), (2.0, 2.0))
		self.assertEqual(t["customer"], "Total")

	def test_screen_run_keeps_frappes_total(self):
		with patch.object(po_sheet, "get_data", return_value=self._rows()):
			result = po_sheet.execute({"show_batch_wise": 1})
		self.assertEqual(len(result), 2)  # no skip_total_row: the screen's total is unchanged

	def test_csv_export_on_real_data(self):
		row = frappe.db.sql(
			"""select pwo.sales_order from `tabPending Work Orders` pwo
			join `tabSales Order` so on so.name = pwo.sales_order
			where pwo.docstatus = 1 and ifnull(pwo.variation, 0) = 0 and so.docstatus = 1
				and ifnull(pwo.stock_entry_reference, '') != ''
			group by pwo.sales_order, pwo.item, pwo.length_size having count(*) > 2
			order by pwo.sales_order desc limit 1""")
		if not row or not cint(frappe.db.get_value("Report", "PO Sheet", "add_total_row")):
			self.skipTest("no order with several batch rows on a line, or no Total row on this site")
		from frappe.desk.query_report import _export_query

		filters = {"view": "Lines", "type": "Manufacturing", "sales_order": row[0][0], "show_batch_wise": 1}
		form = frappe._dict(report_name="PO Sheet", file_format_type="CSV", filters=filters, visible_idx=[],
			include_indentation=0, include_filters=0, custom_columns=[])
		_name, _ext, content = _export_query(form, {"delimiter": ",", "quoting": csv.QUOTE_NONNUMERIC},
			populate_response=False)
		table = list(csv.reader(io.StringIO(content.decode())))
		header, body, total = table[0], table[1:-1], table[-1]
		self.assertEqual(total[0], "Total")
		self.assertEqual(sum(1 for r in table if r and r[0] == "Total"), 1)
		col = {label: i for i, label in enumerate(header)}
		rows = po_sheet.get_data(frappe._dict(filters))
		self.assertEqual(len(body), len(rows))
		lines = po_sheet.get_data(frappe._dict(filters, show_batch_wise=0))
		self.assertGreater(len(rows), len(lines))  # a line has several batch rows
		self.assertAlmostEqual(flt(total[col["SO Pcs"]]), sum(flt(r["pcs"]) for r in lines), places=3)
		self.assertAlmostEqual(flt(total[col["SO Qty"]]), sum(flt(r["total_weight"]) for r in lines), places=3)
		self.assertAlmostEqual(flt(total[col["Ready Qty"]]), sum(flt(r["ready_weight"]) for r in rows), places=3)
		self.assertEqual(total[col["Rate"]], "")
		self.assertEqual(total[col["SO Length (Mtr)"]], "")
		# Team feedback 13 (MAD-201): RFD is per batch row and adds up.
		self.assertAlmostEqual(flt(total[col["RFD Qty"]]), sum(flt(r["rfd"]) for r in rows), places=3)


# ---------------------------------------------------------------------------
# 3. Ready matched by order line
# ---------------------------------------------------------------------------
class TestReadyMatchedByOrderLine(FrappeTestCase):
	"""Two lines of the same item and length: each showed every Finish row of both."""

	def _bulk(self, extra_pwo=()):
		lines = [fb7_line("L1", pieces=10, qty=10.0), fb7_line("L2", pieces=10, qty=10.0)]
		wos = [frappe._dict(name=f"WO-{i}", sales_order=SO.name, production_item="FG-1", sales_order_item=f"L{i}")
			for i in (1, 2)]
		pwo = [fb7_pwo("P1", ready_qty=3.0, ready_pieces=3, work_order="WO-1"),
			fb7_pwo("P2", ready_qty=5.0, ready_pieces=5, work_order="WO-2"), *extra_pwo]
		return FakeBulk(lines, work_orders=wos, pwo=pwo)

	def test_each_line_shows_its_own_finish_rows(self):
		rows = _by_line(fb7_rows(self._bulk()))
		self.assertEqual((rows["L1"]["ready_pc"], rows["L1"]["ready_weight"]), (3, 3.0))
		self.assertEqual((rows["L2"]["ready_pc"], rows["L2"]["ready_weight"]), (5, 5.0))
		self.assertEqual(rows["L1"]["pending_ready_weight"], 7.0)

	def test_row_without_a_line_link_keeps_the_old_match(self):
		rows = _by_line(fb7_rows(self._bulk([fb7_pwo("P3", ready_qty=1.0, ready_pieces=1)])))
		self.assertEqual((rows["L1"]["ready_weight"], rows["L2"]["ready_weight"]), (4.0, 6.0))

	def test_work_order_of_another_order_keeps_the_old_match(self):
		rows = _by_line(fb7_rows(self._bulk([fb7_pwo("P3", ready_qty=1.0, ready_pieces=1, work_order="WO-OTHER")])))
		self.assertEqual((rows["L1"]["ready_weight"], rows["L2"]["ready_weight"]), (4.0, 6.0))

	def test_batch_rows_follow_the_line(self):
		rows = fb7_rows(self._bulk(), show_batch_wise=1)
		self.assertEqual([(r["sales_order_item"], r["ready_weight"]) for r in rows], [("L1", 3.0), ("L2", 5.0)])

	def test_real_order_with_one_item_and_length_on_two_lines(self):
		case = frappe.db.sql(
			"""select soi.parent so, soi.item_code, soi.length_size from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and soi.is_manufacture = 1
				and not exists (select 1 from `tabParty Transfer Item` pti join `tabParty Transfer` pt on pt.name = pti.parent
					where pt.docstatus = 1 and pti.from_sales_order_item = soi.name)
				-- A Variation row is matched by order and item, on every line
				-- (MU-SO26-00695, 10 Dec 2026); this test is about the rows made
				-- for each line.
				and not exists (select 1 from `tabPending Work Orders` v where v.docstatus = 1
					and v.item = soi.item_code and ifnull(v.variation, 0) = 1
					and (v.sales_order = soi.parent or v.old_sales_order = soi.parent))
			group by soi.parent, soi.item_code, soi.length_size
			having count(*) > 1 and (select count(distinct wo.sales_order_item) from `tabPending Work Orders` pwo
				join `tabWork Order` wo on wo.name = pwo.work_order
				where pwo.docstatus = 1 and pwo.sales_order = soi.parent and pwo.item = soi.item_code
					and ifnull(pwo.variation, 0) = 0 and pwo.length_size = soi.length_size) > 1
			order by soi.parent desc limit 1""", as_dict=True)
		if not case:
			self.skipTest("no order with one item and length on two lines made by their own Work Orders")
		c = case[0]
		finish = frappe.db.sql(
			"""select wo.sales_order_item line, wo.sales_order wo_so, pwo.ready_qty, pwo.calculated_qty,
				pwo.deliver_as_qty, pwo.make_it_unplanned, pwo.sales_order from `tabPending Work Orders` pwo
			left join `tabWork Order` wo on wo.name = pwo.work_order
			where pwo.docstatus = 1 and pwo.sales_order = %s and pwo.item = %s and ifnull(pwo.variation, 0) = 0
				and pwo.length_size = %s""", (c.so, c.item_code, c.length_size), as_dict=True)
		for f in finish:
			# Ready is the weight posted to stock (team feedback 9, point 5).
			f.ready_qty = po_bulk.posted_ready_qty(f)
		rows = [r for r in po_sheet.get_data(frappe._dict(sales_order=c.so, type="Manufacturing",
			item_code=[c.item_code])) if flt(r["length"]) == flt(c.length_size)]
		self.assertGreater(len(rows), 1)
		unlinked = sum(flt(f.ready_qty) for f in finish if not f.line or f.wo_so != c.so)
		for r in rows:
			own = sum(flt(f.ready_qty) for f in finish if f.line == r["sales_order_item"] and f.wo_so == c.so)
			self.assertAlmostEqual(r["ready_weight"], own + unlinked, places=3, msg=r["sales_order_item"])
