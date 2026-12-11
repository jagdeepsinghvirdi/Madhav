# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Team feedback 5 (30 Nov 2026): cancel after a later plan took released weight.

SO MU-SO26-00626 (10 t). Two reservations of 1 t / 3 bars. A note delivered
1.01 + 0.98, and the 0.01 t the bars did not weigh was released. A Production
Plan then planned 8.01 t. Cancelling the note put both reservations back at
1 t: the 0.01 t was counted in the plan and in the reservation.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from madhav.doc_events import delivery_note as dn
from madhav.madhav.override import production_plan as pp

MOD = "madhav.doc_events.delivery_note"
LINE = "46lp1u9n97"


class FakeDB:
	"""SRE and batch-entry rows in memory; every other lookup goes to the real database."""

	def __init__(self, sre, entries):
		self.rows = {"Stock Reservation Entry": sre, "Serial and Batch Entry": entries}
		self.real_get, self.real_set, self.real_exists = (
			frappe.db.get_value, frappe.db.set_value, frappe.db.exists)

	def get_value(self, doctype, *a, **k):
		table = self.rows.get(doctype)
		if table is None:
			return self.real_get(doctype, *a, **k)
		name, fields = a[0], (a[1] if len(a) > 1 else k.get("fieldname"))
		row = table.get(name)
		if row is None:
			return None
		if isinstance(fields, (list, tuple)):
			return frappe._dict({f: row.get(f) for f in fields}) if k.get("as_dict") else [row.get(f) for f in fields]
		return row.get(fields)

	def set_value(self, doctype, *a, **k):
		table = self.rows.get(doctype)
		if table is None:
			return self.real_set(doctype, *a, **k)
		table[a[0]][a[1]] = a[2]

	def exists(self, doctype, *a, **k):
		table = self.rows.get(doctype)
		if table is None:
			return self.real_exists(doctype, *a, **k)
		filters = a[0] if a else k.get("dn")
		name = filters.get("name") if isinstance(filters, dict) else filters
		return name in table

	def patches(self):
		return [
			patch.object(dn.frappe.db, "get_value", side_effect=self.get_value),
			patch.object(dn.frappe.db, "set_value", side_effect=self.set_value),
			patch.object(dn.frappe.db, "exists", side_effect=self.exists),
			patch(f"{MOD}._refresh_sre_totals"),
		]


class CommentCatcher:
	"""frappe.get_doc stand-in that catches new Comment dicts and passes every other call through.

	Mocking get_doc outright let System Settings load as a mock and poisoned
	the rounding method cached for the rest of the run.
	"""

	def __init__(self):
		self.real = frappe.get_doc
		self.comments = []

	def __call__(self, *a, **k):
		if a and isinstance(a[0], dict) and a[0].get("doctype") == "Comment":
			self.comments.append(a[0])
			return SimpleNamespace(insert=lambda **kw: None)
		return self.real(*a, **k)


def _team_after_cancel_restore():
	"""SRE-04081 after the cancel put back its 1.000 t (0.98 delivered at release)."""
	return FakeDB(
		{"SRE-04081": {"reserved_qty": 1.0}},
		{"SBE-1": {"qty": 1.0, "delivered_qty": 0.0}},
	)


def _restored(planned=0.0, qty=0.02):
	return [{"sre": "SRE-04081", "so_detail": LINE, "planned": planned,
		"entries": [{"name": "SBE-1", "qty": qty}]}]


class TestHoldBackWeightALaterPlanTook(FrappeTestCase):
	def _run(self, db, restored, planned, uncovered):
		doc = SimpleNamespace(name="DCA/26-27/1592")
		figures = frappe._dict(planned=planned, uncovered=uncovered)
		p = db.patches()
		with p[0], p[1], p[2], p[3], \
			patch.object(pp, "line_plan_figures", return_value=figures), \
			patch.object(dn.frappe, "get_doc", side_effect=CommentCatcher()) as get_doc, \
			patch.object(dn.frappe, "msgprint") as msg:
			dn.keep_released_weight_taken_by_later_plans(doc, restored)
		return get_doc.side_effect.comments, msg

	def test_team_case_holds_back_the_planned_001(self):
		# Plan 0 at release, 8.01 now; 8.01 planned + 2.00 reserved on a 10 t line.
		db = _team_after_cancel_restore()
		comments, msg = self._run(db, _restored(planned=0.0), planned=8.01, uncovered=-0.01)
		self.assertAlmostEqual(db.rows["Serial and Batch Entry"]["SBE-1"]["qty"], 0.99, 6)
		self.assertAlmostEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 0.99, 6)
		self.assertIn("SRE-04081", comments[0]["content"])
		msg.assert_called_once()

	def test_no_later_plan_puts_it_all_back(self):
		db = _team_after_cancel_restore()
		comments, msg = self._run(db, _restored(planned=8.01), planned=8.01, uncovered=-0.01)
		self.assertEqual(db.rows["Serial and Batch Entry"]["SBE-1"]["qty"], 1.0)
		self.assertEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 1.0)
		self.assertEqual(comments, [])
		msg.assert_not_called()

	def test_line_not_over_its_order_puts_it_all_back(self):
		# A later plan, but the line still has room (e.g. the plan was smaller).
		db = _team_after_cancel_restore()
		self._run(db, _restored(planned=0.0), planned=7.0, uncovered=1.0)
		self.assertEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 1.0)

	def test_never_holds_back_more_than_was_released(self):
		db = _team_after_cancel_restore()
		self._run(db, _restored(planned=0.0, qty=0.02), planned=8.5, uncovered=-0.5)
		self.assertAlmostEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 0.98, 6)
		self.assertAlmostEqual(db.rows["Serial and Batch Entry"]["SBE-1"]["qty"], 0.98, 6)

	def test_never_holds_back_more_than_the_plan_grew(self):
		# Line already over by 0.05 before (over-production); the plan grew by 0.01 only.
		db = _team_after_cancel_restore()
		self._run(db, _restored(planned=8.0, qty=0.02), planned=8.01, uncovered=-0.05)
		self.assertAlmostEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 0.99, 6)

	def test_nothing_restored_does_nothing(self):
		with patch.object(pp, "line_plan_figures") as figures:
			dn.keep_released_weight_taken_by_later_plans(SimpleNamespace(name="X"), [])
		figures.assert_not_called()


class TestRestoreReportsWhatItPutBack(FrappeTestCase):
	def _restore(self, rec):
		db = FakeDB({"SRE-04081": {"reserved_qty": 0.98}}, {"SBE-1": {"qty": 0.98, "delivered_qty": 0.98}})
		comment = frappe._dict(name="C-1", content=dn.RELEASED_SRE_COMMENT_PREFIX + json.dumps([rec]))
		p = db.patches()
		with p[0], p[1], p[2], p[3], \
			patch.object(dn.frappe, "get_all", return_value=[comment]), \
			patch.object(dn.frappe, "delete_doc"), \
			patch("madhav.madhav.utils.reservation_release_log.mark_restored"):
			out = dn.restore_released_so_reservations(SimpleNamespace(name="DCA/26-27/1592"))
		return db, out

	def test_returns_released_weight_with_the_plan_at_release(self):
		db, out = self._restore({"sre": "SRE-04081", "reserved_qty": 1.0, "so_detail": LINE, "planned": 0.0,
			"entries": [{"name": "SBE-1", "qty": 1.0}]})
		self.assertEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 1.0)
		self.assertEqual(len(out), 1)
		self.assertEqual(out[0]["so_detail"], LINE)
		self.assertAlmostEqual(out[0]["entries"][0]["qty"], 0.02, 6)

	def test_release_recorded_before_this_change_is_put_back_in_full(self):
		# Comments written before 30 Nov have no plan figure: restore as before, hold nothing back.
		db, out = self._restore({"sre": "SRE-04081", "reserved_qty": 1.0,
			"entries": [{"name": "SBE-1", "qty": 1.0}]})
		self.assertEqual(db.rows["Stock Reservation Entry"]["SRE-04081"]["reserved_qty"], 1.0)
		self.assertEqual(out, [])


class TestReleaseRecordsThePlan(FrappeTestCase):
	def test_release_records_line_and_plan(self):
		doc = SimpleNamespace(name="DCA/26-27/1592", is_return=0, items=[frappe._dict(so_detail=LINE)])
		with patch(f"{MOD}._stuck_sres_for_so_line", return_value=[]), \
			patch(f"{MOD}._sres_with_all_bars_delivered", return_value=["SRE-04081"]), \
			patch(f"{MOD}._release_leftover_on_sre",
				return_value={"sre": "SRE-04081", "reserved_qty": 1.0, "entries": []}), \
			patch.object(pp, "line_plan_figures", return_value=frappe._dict(planned=0.0, uncovered=8.01)), \
			patch.object(dn.frappe, "get_doc", side_effect=CommentCatcher()) as get_doc:
			dn.release_fully_delivered_so_reservations(doc)
		content = get_doc.side_effect.comments[0]["content"]
		rec = json.loads(content[len(dn.RELEASED_SRE_COMMENT_PREFIX):])[0]
		self.assertEqual(rec["so_detail"], LINE)
		self.assertEqual(rec["planned"], 0.0)


class TestCancelOrder(FrappeTestCase):
	def test_hold_back_runs_after_the_order_line_is_recounted(self):
		calls = []
		doc = SimpleNamespace(is_return=0, flags=frappe._dict(), items=[], name="DN-B")
		with patch(f"{MOD}.release_stock_used_by_delivery_note"), \
			patch(f"{MOD}.restore_released_so_reservations", return_value=["R"]), \
			patch(f"{MOD}.reverse_sre_delivery_for_dn"), \
			patch(f"{MOD}.restore_stock_reservations_after_cancel"), \
			patch(f"{MOD}.update_sales_order_quantities_on_cancel", side_effect=lambda d: calls.append("so")), \
			patch(f"{MOD}.sync_batch_master_qty_from_delivery", side_effect=lambda d: calls.append("batch")), \
			patch(f"{MOD}.keep_released_weight_taken_by_later_plans",
				side_effect=lambda d, r: calls.append(("hold", r))):
			dn.on_cancel(doc)
		self.assertEqual(calls, ["so", "batch", ("hold", ["R"])])


class TestUncoveredIsNotClamped(FrappeTestCase):
	def test_team_line_is_over_by_001(self):
		# 10 t line, plan 8.01, 2 t reserved through Party Transfer, nothing delivered.
		self.assertAlmostEqual(pp.uncovered_for_production_plan(10, 8.01, 0, bwrt_open=2), -0.01, 6)
		self.assertEqual(pp.pending_for_new_production_plan(10, 8.01, 0, bwrt_open=2), 0)

	def test_pending_unchanged(self):
		self.assertEqual(pp.pending_for_new_production_plan(100, 60, 60), 40)
		self.assertEqual(pp.pending_for_new_production_plan(100, 70, 30, bwrt_delivered=30), 0)
		self.assertAlmostEqual(pp.pending_for_new_production_plan(10, 5.98, 0, production_open=6.435), 3.565, 6)
