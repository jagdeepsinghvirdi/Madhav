# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Correct a Finish Work Order after QC (MAD-208, Harsh 15 Dec 2026).

Team: "If any delivery note is created or any QC is done then it does not
allow to modify the entry." Correct now takes back the QC Stock Transfer out
of Quality Inspection (with its reservation) and takes the order's batches
off draft Delivery Notes; anything else still stops it, naming the document.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, cint, flt, now_datetime, nowdate

from madhav.madhav.doctype.finish_work_order import correction as c

MOD = "madhav.madhav.doctype.finish_work_order.correction"
QI = "Quality Inspection RD - MUPL"


def setUpModule():
	frappe.conf.developer_mode = 1
	frappe.local.doc_events_hooks = None


# ── Plan logic on stand-in data ──────────────────────────────────────────────


def _row(idx=1):
	return frappe._dict(idx=idx, name=f"r{idx}")


class TestPlan(FrappeTestCase):
	"""correction_plan with the data lookups replaced: which later documents
	are taken back and which still stop the correction."""

	def plan(self, made, moves=None, transfers=None, transfer_rows=None, reservations=None,
			drafts=None, note_rows=None, note_items=None, note_counts=None):
		moves, transfers, transfer_rows = moves or {}, transfers or {}, transfer_rows or {}
		reservations, drafts, note_rows = reservations or {}, drafts or {}, note_rows or {}
		note_items, note_counts = note_items or {}, note_counts or {}

		def get_value(doctype, name, fields=None, *a, **kw):
			if doctype == "Stock Transfer" and fields == "creation":
				return name
			if doctype == "Stock Transfer" and fields == "stock_entry":
				return "SE-" + name
			if doctype == "Delivery Note Item":
				return note_items.get(name["name"])
			raise AssertionError((doctype, name, fields))

		with patch(f"{MOD}.produced_batches", return_value=made), \
			patch(f"{MOD}._later_movements", side_effect=lambda b, se: [frappe._dict(m) for m in moves.get(b, [])]), \
			patch(f"{MOD}._qc_transfer_of", side_effect=lambda se: transfers.get(se)), \
			patch(f"{MOD}._transfer_rows", side_effect=lambda st: [frappe._dict(r) for r in transfer_rows[st]]), \
			patch(f"{MOD}._other_reservations", side_effect=lambda b, doc: [frappe._dict(r) for r in reservations.get(b, [])]), \
			patch(f"{MOD}._draft_entries", side_effect=lambda b: [frappe._dict(r) for r in drafts.get(b, [])]), \
			patch(f"{MOD}._draft_note_rows", side_effect=lambda b: [frappe._dict(r) for r in note_rows.get(b, [])]), \
			patch(f"{MOD}._bundle_batches", side_effect=lambda bundle: {bundle.split(":")[1]}), \
			patch("madhav.madhav.utils.qc_line.is_qc_warehouse", side_effect=lambda w: w == QI), \
			patch.object(c.frappe.db, "get_value", side_effect=get_value), \
			patch.object(c.frappe.db, "exists", return_value=False), \
			patch.object(c.frappe.db, "count", side_effect=lambda dt, f: note_counts.get(f["parent"], 1)), \
			patch.object(c.frappe, "get_all", return_value=["SRE-1"]):
			return c.correction_plan(frappe._dict(name="FWO-1"))

	def qc_move(self, st="ST-1", batch="B1", source=QI, target="Finished Goods RD - MUPL"):
		return dict(moves={batch: [{"voucher_type": "Stock Entry", "voucher_no": "SE-" + st}]},
			transfers={"SE-" + st: st},
			transfer_rows={st: [{"batch": batch, "source_warehouse": source, "target_warehouse": target}]})

	def test_qc_transfer_out_of_qc_is_taken_back_with_its_reservation(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")], **self.qc_move(),
			reservations={"B1": [{"name": "SRE-1", "voucher_no": "SO-1",
				"from_voucher_type": "Stock Transfer", "from_voucher_no": "ST-1"}]})
		self.assertEqual(p.blockers, [])
		self.assertEqual([t["name"] for t in p.qc_transfers], ["ST-1"])
		self.assertEqual(p.qc_transfers[0]["reservations"], ["SRE-1"])
		self.assertIn("ST-1", c.plan_summary(p)[0])
		self.assertIn("SRE-1", c.plan_summary(p)[0])

	def test_rejected_part_is_taken_back_too(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")], **self.qc_move(target="Rejected - MUPL"))
		self.assertEqual((p.blockers, [t["name"] for t in p.qc_transfers]), ([], ["ST-1"]))

	def test_production_not_in_qc_is_refused_as_before(self):
		p = self.plan([(_row(), "FG1", "Finished Goods RD - MUPL", "B1", "MAN-1")],
			**self.qc_move(source="Finished Goods RD - MUPL"))
		self.assertEqual(p.qc_transfers, [])
		self.assertIn("ST-1", p.blockers[0])

	def test_transfer_from_another_warehouse_is_refused(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")], **self.qc_move(source="Finished Goods RD - MUPL"))
		self.assertEqual(p.qc_transfers, [])
		self.assertIn("ST-1", p.blockers[0])
		self.assertIn("moved on", p.blockers[0])

	def test_transfer_with_other_batches_is_refused_and_named(self):
		kw = self.qc_move()
		kw["transfer_rows"]["ST-1"].append({"batch": "OTHER", "source_warehouse": QI, "target_warehouse": "x"})
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")], **kw,
			reservations={"B1": [{"name": "SRE-1", "voucher_no": "SO-1",
				"from_voucher_type": "Stock Transfer", "from_voucher_no": "ST-1"}]})
		self.assertEqual(p.qc_transfers, [])
		self.assertEqual(len(p.blockers), 1, p.blockers)
		self.assertIn("ST-1", p.blockers[0])
		self.assertIn("OTHER", p.blockers[0])

	def test_both_batches_of_the_order_in_one_transfer_are_fine(self):
		made = [(_row(1), "FG1", QI, "B1", "MAN-1"), (_row(2), "FG1", QI, "B2", "MAN-2")]
		rows = [{"batch": b, "source_warehouse": QI, "target_warehouse": "x"} for b in ("B1", "B2")]
		mv = [{"voucher_type": "Stock Entry", "voucher_no": "SE-ST-1"}]
		p = self.plan(made, moves={"B1": mv, "B2": mv}, transfers={"SE-ST-1": "ST-1"}, transfer_rows={"ST-1": rows})
		self.assertEqual((p.blockers, [t["name"] for t in p.qc_transfers]), ([], ["ST-1"]))
		self.assertEqual(p.qc_transfers[0]["batches"], ["B1", "B2"])

	def test_delivery_note_and_other_entries_still_refused(self):
		for vt in ("Delivery Note", "Stock Reconciliation"):
			p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
				moves={"B1": [{"voucher_type": vt, "voucher_no": "X-1"}]})
			self.assertIn("X-1", p.blockers[0])
		# A plain Material Transfer / Repack, not made by a Stock Transfer
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
			moves={"B1": [{"voucher_type": "Stock Entry", "voucher_no": "SE-9"}]})
		self.assertIn("SE-9", p.blockers[0])

	def test_other_reservation_still_refused(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")], **self.qc_move(),
			reservations={"B1": [{"name": "SRE-9", "voucher_no": "SO-2",
				"from_voucher_type": "Batch Wise Reservation Tool", "from_voucher_no": "BWRT-1"}]})
		self.assertEqual(len(p.blockers), 1)
		self.assertIn("SRE-9", p.blockers[0])

	def test_draft_note_row_is_removed_and_named(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
			note_rows={"B1": [{"note": "DN-1", "row_name": "dni-2", "bundle": "SBB:B1"}]},
			note_items={"dni-2": frappe._dict(name="dni-2", idx=2, item_code="FG1", batch_no=None,
				serial_and_batch_bundle="SBB:B1")},
			note_counts={"DN-1": 3})
		self.assertEqual(p.blockers, [])
		self.assertEqual(p.draft_notes, [{"name": "DN-1", "rows": [{"row": "dni-2", "idx": 2, "item_code": "FG1",
			"batches": ["B1"], "bundle": "SBB:B1"}]}])
		self.assertEqual(c.plan_signature(p), ["Delivery Note:DN-1:dni-2"])
		self.assertIn("DN-1", c.plan_summary(p)[0])
		self.assertIn("row #2", c.plan_summary(p)[0])

	def test_draft_note_left_empty_is_refused(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
			note_rows={"B1": [{"note": "DN-1", "row_name": "dni-1", "bundle": "SBB:B1"}]},
			note_items={"dni-1": frappe._dict(name="dni-1", idx=1, item_code="FG1", batch_no=None,
				serial_and_batch_bundle="SBB:B1")},
			note_counts={"DN-1": 1})
		self.assertEqual(p.draft_notes, [])
		self.assertIn("DN-1", p.blockers[0])

	def test_draft_note_row_mixing_other_batches_is_refused(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
			note_rows={"B1": [{"note": "DN-1", "row_name": "dni-2", "bundle": "SBB:B1"}]},
			note_items={"dni-2": frappe._dict(name="dni-2", idx=2, item_code="FG1", batch_no="OTHER",
				serial_and_batch_bundle="SBB:B1")},
			note_counts={"DN-1": 3})
		self.assertEqual(p.draft_notes, [])
		self.assertIn("OTHER", p.blockers[0])

	def test_leftover_bundle_of_a_draft_note_is_cleaned_not_shown(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
			note_rows={"B1": [{"note": "DN-1", "row_name": "gone", "bundle": "SBB:B1"}]})
		self.assertEqual((p.blockers, p.draft_notes, p.leftover_bundles), ([], [], ["SBB:B1"]))

	def test_other_draft_entries_still_refused(self):
		p = self.plan([(_row(), "FG1", QI, "B1", "MAN-1")],
			drafts={"B1": [{"voucher_type": "Stock Entry", "voucher_no": "SE-D"},
				{"voucher_type": "Delivery Note", "voucher_no": "DN-1"}]})
		self.assertEqual(len(p.blockers), 1)
		self.assertIn("SE-D", p.blockers[0])


# ── Real data (each test rolls back) ────────────────────────────────────────


def open_qc_work_order(exclude=(), sales_order=None, nothing_reserved=False):
	"""``nothing_reserved``: the order has no stock reserved yet, so a note
	made from its reserved stock holds only what the test produces."""
	rows = frappe.db.sql(
		"""select wo.name, wo.production_item, wo.fg_warehouse, wo.sales_order, wo.sales_order_item,
			wo.qty, wo.produced_qty, wo.pending_pcs, wo.length, wo.variation_allowed, wo.item_name,
			wo.customer, so.customer_name, so.deliver_as_qty, i.weight_per_meter, wo.bom_no, wo.company
		from `tabWork Order` wo
		join `tabSales Order` so on so.name = wo.sales_order
		join `tabSales Order Item` soi on soi.name = wo.sales_order_item
		join tabItem i on i.name = wo.production_item
		where wo.docstatus = 1 and wo.status in ('Not Started', 'In Process')
			and so.status in ('To Deliver and Bill', 'To Deliver') and so.docstatus = 1
			and soi.quality_required = 1
			and ifnull(soi.assorted_length, '') = '' and soi.length_size > 3
			and wo.fg_warehouse = soi.warehouse and i.has_batch_no = 1
			and wo.qty - wo.produced_qty > 2 and wo.pending_pcs > 10 and i.weight_per_meter > 0
			and (%(so)s is null or wo.sales_order = %(so)s)
			and (%(alone)s = 0 or not exists (select 1 from `tabStock Reservation Entry` sre
				where sre.voucher_type = 'Sales Order' and sre.voucher_no = wo.sales_order
					and sre.docstatus = 1 and sre.status not in ('Cancelled', 'Delivered')))
		order by wo.creation desc limit 60""",
		{"so": sales_order, "alone": cint(nothing_reserved)},
		as_dict=True,
	)
	for wo in rows:
		if wo.name in exclude:
			continue
		for rm in frappe.get_all("BOM Item", filters={"parent": wo.bom_no}, pluck="item_code") + ["RM000085"]:
			b = frappe.db.sql(
				"""select sbe.batch_no, sle.warehouse, sum(sbe.qty) qty from `tabStock Ledger Entry` sle
				join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
				where sle.item_code = %s and sle.is_cancelled = 0 and sle.warehouse like 'Raw Material%%'
				group by sbe.batch_no, sle.warehouse having qty > 20 order by qty desc limit 1""",
				rm,
				as_dict=True,
			)
			if b:
				return wo, frappe._dict(item_code=rm, **b[0])
	return None, None


def qc_fwo(test, pieces=10, exclude=(), sales_order=None, nothing_reserved=False):
	"""A Finish Work Order on a QC line, submitted: its batch is in Quality Inspection."""
	wo, rm = open_qc_work_order(exclude, sales_order, nothing_reserved)
	if not wo:
		test.skipTest("no open Work Order on a QC line with raw material")
	qty = flt(pieces * flt(wo.length) * flt(wo.weight_per_meter) / 1000 * 1.02, 3)
	fwo = frappe.new_doc("Finish Work Order")
	fwo.company, fwo.posting_date = wo.company, nowdate()
	fwo.append("pending_work_orders", {
		"work_order": wo.name, "party": wo.customer, "party_name": wo.customer_name, "quality_required": 1,
		"sales_order_qty": wo.qty, "target_warehouse": wo.fg_warehouse, "item": wo.production_item,
		"item_name": wo.item_name, "stock_uom": "Tonne", "grade": wo.item_name, "pieces": wo.pending_pcs,
		"length_size": wo.length, "actual_average_length": wo.length, "ready_pieces": pieces,
		"variation": wo.variation_allowed, "actual_weight": wo.weight_per_meter,
		"standard_weight": wo.weight_per_meter, "actual_section_weight": wo.weight_per_meter,
		"qty": flt(wo.qty) - flt(wo.produced_qty), "ready_qty": qty,
		"remaining_qty": flt(wo.qty) - flt(wo.produced_qty), "sales_order": wo.sales_order,
		"deliver_as_qty": cint(wo.deliver_as_qty),
	})
	fwo.append("raw_materials", {"source_warehouse": rm.warehouse, "item_code": rm.item_code,
		"batch_no": rm.batch_no, "qty": flt(qty * 1.08, 3)})
	fwo.insert()
	fwo.submit()
	fwo = frappe.get_doc("Finish Work Order", fwo.name)
	(row, item, wh, batch, se), = c.produced_batches(fwo)
	if wh != QI:
		test.skipTest(f"production went to {wh}, not {QI}")
	return wo, fwo, batch


def fetched_row(batch, warehouse=QI):
	"""The row Fetch Details gives for the batch (stock_transfer.js)."""
	from madhav.madhav.doctype.stock_transfer.stock_transfer import get_batch_stock

	for d in get_batch_stock(source_warehouse=warehouse):
		if d.batch_no == batch:
			return d
	raise AssertionError(f"{batch} not offered from {warehouse}")


def qc_transfer(batches, target="Finished Goods RD - MUPL", pieces=None, source=QI, row_targets=None):
	"""Stock Transfer as the QC desk makes it: Fetch Details, keep the rows, submit."""
	st = frappe.new_doc("Stock Transfer")
	st.company = frappe.db.get_value("Warehouse", source, "company")
	st.posting_date = nowdate()
	st.source_warehouse, st.target_warehouse = source, target
	last = frappe.db.get_value("Stock Transfer", {"docstatus": 1, "source_warehouse": source}, ["cost_center", "branch"],
		as_dict=True, order_by="creation desc") or {}
	st.cost_center, st.branch = last.get("cost_center"), last.get("branch")
	for i, b in enumerate(batches):
		d = fetched_row(b, source)
		p = cint(flt(d.pieces)) if pieces is None else pieces
		qty = flt(d.qty) if pieces is None else flt(flt(d.qty) * p / cint(flt(d.pieces)), 3)
		st.append("transfer_item", {
			"batch": b, "item_code": d.item_code, "item_name": d.item_name, "pieces": p, "qty": qty,
			"length": d.average_length, "section_weight": d.section_weight,
			"source_document_type": d.reference_doctype, "source_document_name": d.reference_name,
			"source_warehouse": source, "target_warehouse": (row_targets or {}).get(b, target),
		})
	st.insert()
	st.submit()
	return frappe.get_doc("Stock Transfer", st.name)


def balance(batch, warehouse=None):
	cond = "and sle.warehouse = %(w)s" if warehouse else ""
	return flt(frappe.db.sql(
		f"""select sum(sbe.qty) from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sbe.batch_no = %(b)s and sle.is_cancelled = 0 {cond}""",
		{"b": batch, "w": warehouse},
	)[0][0])


def open_sres(batch):
	return frappe.db.sql(
		"""select distinct sre.name, sre.from_voucher_type, sre.from_voucher_no from `tabStock Reservation Entry` sre
		join `tabSerial and Batch Entry` sbe on sbe.parent = sre.name
		where sre.docstatus = 1 and sbe.batch_no = %s and sre.status not in ('Cancelled', 'Delivered')""",
		batch,
		as_dict=True,
	)


def draft_note(wo, batch):
	"""A draft Delivery Note from the order's reserved stock that takes the batch."""
	from madhav.doc_events.delivery_note import make_delivery_note_custom

	frappe.flags.args = None
	dn = make_delivery_note_custom(wo.sales_order, kwargs={"for_reserved_stock": True})
	dn.posting_date, dn.set_posting_time = nowdate(), 0
	for d in dn.items:
		# Deliver-as-Qty orders need the Invoice Qty the user types.
		d.invoice_qty = d.invoice_qty or d.qty
	dn.insert()
	ours = [d for d in dn.items if d.serial_and_batch_bundle and batch in
		frappe.get_all("Serial and Batch Entry", {"parent": d.serial_and_batch_bundle}, pluck="batch_no")]
	return dn, ours


def age(fwo, hours):
	at = add_to_date(now_datetime(), hours=-hours)
	for r in fwo.pending_work_orders:
		if r.stock_entry_reference:
			frappe.db.set_value("Stock Entry", r.stock_entry_reference, "creation", at, update_modified=False)


class TestCorrectAfterQC(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()
		frappe.local.message_log = []

	def test_accepted_by_qc_is_taken_back_and_corrected(self):
		wo, fwo, batch = qc_fwo(self)
		age(fwo, 50)
		st = qc_transfer([batch])
		sre = [r.name for r in open_sres(batch)]
		self.assertEqual([r.from_voucher_no for r in open_sres(batch)], [st.name], "QC reserved the batch")
		self.assertAlmostEqual(balance(batch, QI), 0, places=6)

		status = c.get_correction_plan(fwo.name)
		self.assertEqual(status["blockers"], [])
		self.assertEqual(status["signature"], [f"Stock Transfer:{st.name}"])
		self.assertIn(st.name, status["changes"][0])
		self.assertIn(sre[0], status["changes"][0])

		new_name = c.correct_finish_work_order(fwo.name, confirmed=status["signature"])
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Stock Entry", st.stock_entry, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Stock Reservation Entry", sre[0], "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 2)
		self.assertAlmostEqual(balance(batch), 0, places=6)
		self.assertEqual(open_sres(batch), [])

		new = frappe.get_doc("Finish Work Order", new_name)
		self.assertEqual((new.docstatus, new.amended_from), (0, fwo.name))
		r = new.pending_work_orders[0]
		r.ready_pieces = 12
		r.ready_qty = flt(12 * flt(wo.length) * flt(wo.weight_per_meter) / 1000, 3)
		new.raw_materials[0].qty = flt(r.ready_qty * 1.08, 3)
		new.save()
		new.submit()
		(row, item, wh, batch2, se), = c.produced_batches(frappe.get_doc("Finish Work Order", new.name))
		self.assertEqual(wh, QI, "the corrected batch goes through QC again")
		self.assertAlmostEqual(balance(batch2, QI), flt(r.ready_qty), places=3)
		self.assertEqual(open_sres(batch2), [], "not reserved until QC accepts it")
		self.assertAlmostEqual(c.hours_since_submit(new), 50, delta=0.2)

	def test_accepted_in_part_then_rest_rejected_both_taken_back(self):
		wo, fwo, batch = qc_fwo(self)
		first = qc_transfer([batch], pieces=4)
		second = qc_transfer([batch], target="Rejected - MUPL") if frappe.db.exists("Warehouse", "Rejected - MUPL") \
			else qc_transfer([batch])
		self.assertAlmostEqual(balance(batch, QI), 0, places=6)
		plan = c.correction_plan(fwo)
		self.assertEqual(plan.blockers, [])
		self.assertEqual([t["name"] for t in plan.qc_transfers], [second.name, first.name], "newest first")
		c.correct_finish_work_order(fwo.name)
		for st in (first, second):
			self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 2)
		self.assertAlmostEqual(balance(batch), 0, places=6)

	def test_draft_note_rows_removed_and_named(self):
		# An order with nothing reserved yet (on the 16 Dec copy the newest
		# order picked had 42 other reserved rows, so its note held 43).
		wo, fwo, batch = qc_fwo(self, nothing_reserved=True)
		qc_transfer([batch])
		dn, ours = draft_note(wo, batch)
		if not ours:
			self.skipTest("the note did not take the batch")
		self.assertEqual(len(ours), len(dn.items))
		# The note holds only this batch: refused, named, nothing changed.
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn(dn.name, str(e.exception))
		self.assertIn("no rows", str(e.exception))
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 1)
		frappe.delete_doc("Delivery Note", dn.name)

		# Another line of the same order produced and accepted too: the note
		# takes both; Correct removes only this order's row.
		wo2, fwo2, batch2 = qc_fwo(self, exclude=(wo.name,), sales_order=wo.sales_order)
		qc_transfer([batch2])
		dn, ours = draft_note(wo, batch)
		if len(ours) == len(dn.items):
			self.skipTest("the note put both batches on one row")
		keep = [d.name for d in dn.items if d.name not in {o.name for o in ours}]
		plan = c.get_correction_plan(fwo.name)
		self.assertEqual(plan["blockers"], [])
		self.assertTrue(any(dn.name in t and "row #" in t for t in plan["changes"]), plan["changes"])
		c.correct_finish_work_order(fwo.name, confirmed=plan["signature"])
		dn = frappe.get_doc("Delivery Note", dn.name)
		self.assertEqual(dn.docstatus, 0)
		self.assertEqual([d.name for d in dn.items], keep)
		self.assertEqual([d.idx for d in dn.items], list(range(1, len(keep) + 1)))
		for o in ours:
			self.assertFalse(frappe.db.exists("Serial and Batch Bundle", o.serial_and_batch_bundle))
		self.assertTrue(any(fwo.name in m for m in frappe.get_all(
			"Comment", {"reference_doctype": "Delivery Note", "reference_name": dn.name}, pluck="content")))
		self.assertTrue(any(dn.name in str(m) for m in frappe.local.message_log), "the user is told")
		# The other order's batch stays reserved and on the note; the note still submits.
		self.assertTrue(open_sres(batch2))
		dn.submit()
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 2)

	def test_transfer_with_another_batch_is_refused_and_nothing_changes(self):
		wo, fwo, batch = qc_fwo(self)
		other = frappe.db.sql(
			"""select sbe.batch_no from `tabStock Ledger Entry` sle
			join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
			where sle.warehouse = %s and sle.is_cancelled = 0 and sbe.batch_no != %s
			group by sbe.batch_no having sum(sbe.qty) > 0.01 limit 20""",
			(QI, batch), pluck=True,
		)
		offered = []
		for b in other:
			try:
				fetched_row(b)
				offered.append(b)
				break
			except AssertionError:
				continue
		if not offered:
			self.skipTest("no other free batch in Quality Inspection")
		st = qc_transfer([batch, offered[0]])
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn(st.name, str(e.exception))
		self.assertIn(offered[0], str(e.exception))
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 1)

	def test_moved_on_after_qc_is_refused(self):
		wo, fwo, batch = qc_fwo(self)
		st = qc_transfer([batch])
		# The reservation is the QC one; a second transfer needs it unreserved.
		for r in open_sres(batch):
			frappe.get_doc("Stock Reservation Entry", r.name).cancel()
		on = qc_transfer([batch], source="Finished Goods RD - MUPL", target="Finished Goods - MUPL")
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn(on.name, str(e.exception))
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 1)

	def test_delivered_after_qc_is_refused(self):
		wo, fwo, batch = qc_fwo(self)
		qc_transfer([batch])
		dn, ours = draft_note(wo, batch)
		if not ours:
			self.skipTest("the note did not take the batch")
		dn.items = ours
		dn.save()
		dn.submit()
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn(dn.name, str(e.exception))
		self.assertIn("moved on", str(e.exception))

	def test_plan_changed_since_confirm_is_refused(self):
		wo, fwo, batch = qc_fwo(self)
		shown = c.get_correction_plan(fwo.name)["signature"]
		self.assertEqual(shown, [])
		st = qc_transfer([batch])
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name, confirmed=shown)
		self.assertIn("Click Correct again", str(e.exception))
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 1)

	def test_failure_after_taking_back_restores_everything(self):
		wo, fwo, batch = qc_fwo(self)
		st = qc_transfer([batch])
		sre = open_sres(batch)
		frappe.db.savepoint("fb13_before_correct")
		with patch.object(frappe.db, "commit", side_effect=AssertionError("Correct must not commit")), \
			patch(f"{MOD}.frappe.copy_doc", side_effect=frappe.ValidationError("copy failed")):
			with self.assertRaises(frappe.ValidationError):
				c.correct_finish_work_order(fwo.name)
		# The request rolls back as a whole; here, to the point before Correct.
		frappe.db.rollback(save_point="fb13_before_correct")
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Finish Work Order", fwo.name, "docstatus"), 1)
		self.assertEqual(open_sres(batch), sre)
		self.assertAlmostEqual(balance(batch, QI), 0, places=6)

	def test_plain_cancel_after_qc_still_refused(self):
		wo, fwo, batch = qc_fwo(self)
		st = qc_transfer([batch])
		with self.assertRaises(frappe.ValidationError) as e:
			frappe.get_doc("Finish Work Order", fwo.name).cancel()
		self.assertIn("moved on", str(e.exception))
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 1)

	def test_73_hours_after_qc_refused(self):
		wo, fwo, batch = qc_fwo(self)
		st = qc_transfer([batch])
		age(fwo, 73)
		with self.assertRaises(frappe.ValidationError) as e:
			c.correct_finish_work_order(fwo.name)
		self.assertIn("72 hours", str(e.exception))
		with self.assertRaises(frappe.ValidationError):
			c.get_correction_plan(fwo.name)
		self.assertEqual(frappe.db.get_value("Stock Transfer", st.name, "docstatus"), 1)
