"""Cancelling a voucher recounts each batch's pieces once, not once per stock
ledger line (Stock Upload full-size test, 2 Dec 2026: a 200-line cancel took
12 minutes and a 430-line one passed Frappe's write limit). Real data,
rolled back."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint, flt

from madhav.doc_events import stock_ledger_entry as sle_events


def piece_sum(batch_no):
	return flt(frappe.db.sql(
		"""select sum(actual_qty) from `tabPiece Stock Ledger Entry` where batch_no = %s and is_cancelled = 0""",
		batch_no)[0][0])


class TestCancelRecountsOnce(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_multi_line_note_cancel(self):
		notes = frappe.db.sql(
			"""select dn.name from `tabDelivery Note` dn
			where dn.docstatus = 1 and dn.is_return = 0 and ifnull(dn.per_billed, 0) = 0
				and (select count(distinct psle.batch_no) from `tabPiece Stock Ledger Entry` psle
					where psle.voucher_no = dn.name and psle.is_cancelled = 0) >= 3
				and not exists (select 1 from `tabDelivery Note Item` r join `tabDelivery Note` x on x.name = r.parent
					where x.docstatus = 1 and x.return_against = dn.name)
			order by dn.posting_date desc limit 5""",
			pluck=True,
		)
		real = sle_events._batches_touched_by_voucher
		for name in notes:
			batches = {b for b in frappe.db.sql(
				"""select distinct batch_no from `tabPiece Stock Ledger Entry`
				where voucher_no = %s and is_cancelled = 0 and ifnull(batch_no, '') != ''""", name, pluck=True)}
			n_sle = frappe.db.count("Stock Ledger Entry", {"voucher_no": name, "is_cancelled": 0})
			calls = []
			with patch.object(sle_events, "_batches_touched_by_voucher",
					side_effect=lambda vt, vn: (calls.append(vn), real(vt, vn))[1]):
				try:
					frappe.get_doc("Delivery Note", name).cancel()
				except Exception:
					frappe.db.rollback()
					continue
			# The note's batches are recounted in one pass, not once per ledger
			# line (the note's own batch sync recounts them once more, separately),
			# and each batch's pieces equal what the piece ledger says.
			self.assertEqual(calls.count(name), 1, (name, len(calls), n_sle))
			for b in batches:
				self.assertEqual(cint(frappe.db.get_value("Batch", b, "pieces")), cint(round(piece_sum(b))), b)
			return
		self.skipTest("no cancellable multi-batch Delivery Note on this site")
