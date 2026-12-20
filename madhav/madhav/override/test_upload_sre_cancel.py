"""21 Dec 2026: a reservation made by a Stock Upload can be cancelled (the upload's link is ignored)."""
import frappe
from frappe.tests.utils import FrappeTestCase


def _upload_reservation():
	return frappe.db.sql(
		"""select i.stock_reservation_entry from `tabStock Upload Item` i
		join `tabStock Reservation Entry` s on s.name = i.stock_reservation_entry
		where i.docstatus = 1 and s.docstatus = 1 and s.status not in ('Delivered', 'Cancelled')
		order by s.creation limit 1"""
	)


class TestUploadReservationCancel(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_cancel_a_reservation_made_by_an_upload(self):
		row = _upload_reservation()
		if not row:
			self.skipTest("no open reservation made by a Stock Upload on this site")
		sre = frappe.get_doc("Stock Reservation Entry", row[0][0])
		sre.cancel()
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", sre.name, "docstatus"), 2)

	def test_other_links_still_checked(self):
		from madhav.madhav.override.stock_reservation_entry import UPLOAD_LINKS, StockReservationEntry

		sre = StockReservationEntry({"doctype": "Stock Reservation Entry"})
		sre.ignore_linked_doctypes = ["Party Transfer"]
		sre.before_cancel()
		self.assertEqual(sre.ignore_linked_doctypes, ["Party Transfer", *UPLOAD_LINKS])
		sre.before_cancel()  # twice: no duplicates
		self.assertEqual(len(sre.ignore_linked_doctypes), 3)
