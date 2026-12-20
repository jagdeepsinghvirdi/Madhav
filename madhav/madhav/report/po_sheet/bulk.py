"""Bulk lookups for the PO Sheet (team feedback 6, 2 Dec 2026).

The PO Sheet built every order line with its own queries: about 14 per line,
plus one Warehouse lookup per submitted Stock Transfer per line. On the
production copy of 2 Dec that was 318,201 SQL calls and 72-224 s per run for
the PO Sheet, FG Pending To Roll, Pending Sales Order Sheet and SO
Consolidated Status, all of which build on po_sheet.get_data. On demo they
queued as Prepared Reports and took up to an hour.

Each lookup here is one query for all lines of the run, with the same filters
and the same order as the per-line query it replaces. po_sheet.get_data keeps
its own logic and asks this class instead of the database.
"""

from collections import defaultdict

import frappe
from frappe.utils import flt

CHUNK = 5000


def _chunks(values):
	values = list(values)
	for i in range(0, len(values), CHUNK):
		yield values[i:i + CHUNK]


def _get_all(doctype, in_field, values, filters=None, fields=None, order_by=None, or_in_fields=None):
	"""frappe.get_all over a long IN list, in chunks; rows keep the query order within a chunk."""
	out = []
	values = [v for v in set(values) if v]
	if not values:
		return out
	for part in _chunks(sorted(values)):
		kwargs = {"fields": fields, "filters": dict(filters or {})}
		if order_by:
			kwargs["order_by"] = order_by
		if or_in_fields:
			kwargs["or_filters"] = [[f, "in", part] for f in or_in_fields]
		else:
			kwargs["filters"][in_field] = ["in", part]
		out += frappe.get_all(doctype, **kwargs)
	return out


def posted_ready_qty(pwo):
	"""Ready weight of a Finish Work Order row: the actual weight.

	Team feedback 12 (10 Dec 2026), MAD-187: "Ready Qty should always be on
	the actual weight". Actual Ready Qty, on every row, older ones included;
	the Finish Work Order now posts that weight (finish_work_order.
	_pwo_basis_qty). Team feedback 9, point 5 had shown Calculated Qty (the
	section weight) on Sales Order rows with Deliver as Qty off."""
	return flt(pwo.ready_qty)


def written_off_qty(batches):
	"""{batch: weight issued out by submitted Material Issues}, from any warehouse.

	Team feedback 9 (4 Dec 2026), point 3: on 20 Sep the whole stock was
	issued out (RDST26-00234 ...) and received again on 25 Sep under new batch
	numbers, linked to no order. The PO Sheet still counted the old batches as
	made for the order and ready to dispatch (18 orders, 255 bars, 1,450 t)."""
	out = defaultdict(float)
	batches = sorted(b for b in set(batches or ()) if b)
	for part in _chunks(batches):
		# v15: batches through the bundle; older rows carry batch_no on the line.
		for r in frappe.db.sql(
			"""select sbe.batch_no, sum(abs(sbe.qty)) as qty
			from `tabStock Entry` se
			join `tabStock Entry Detail` sed on sed.parent = se.name
			join `tabSerial and Batch Entry` sbe on sbe.parent = sed.serial_and_batch_bundle
			where se.docstatus = 1 and se.purpose = 'Material Issue' and sbe.batch_no in %(b)s
			group by sbe.batch_no
			union all
			select sed.batch_no, sum(sed.transfer_qty) as qty
			from `tabStock Entry` se
			join `tabStock Entry Detail` sed on sed.parent = se.name
			where se.docstatus = 1 and se.purpose = 'Material Issue' and sed.batch_no in %(b)s
				and ifnull(sed.serial_and_batch_bundle, '') = ''
			group by sed.batch_no""",
			{"b": tuple(part)},
			as_dict=True,
		):
			out[r.batch_no] += flt(r.qty)
	return dict(out)


def moved_to_for_mill_qty(batches, for_mill_warehouses):
	"""{batch: weight moved into For Mill (EXTRA) by Material Transfer and still out of the order}.

	Team feedback 17 (17 Dec 2026), MAD-226 / 239: closing an order moves its
	free bars into For Mill (EXTRA) (``close_sales_order``, Material Transfer),
	and the PO Sheet still counted them as Ready on the closed line
	(MU-SO26-00416 MUBT-14477, MU-SO26-00422 MUBT-14481, moved on 8 Dec). Net
	of Material Transfers out of For Mill again, and of Material Issues from
	For Mill (those are written off already, see written_off_qty). A delivery,
	Repack or reconciliation from For Mill does not bring the bar back."""
	out = defaultdict(float)
	batches = sorted(b for b in set(batches or ()) if b)
	for_mill = tuple(for_mill_warehouses or ())
	if not batches or not for_mill:
		return {}
	for part in _chunks(batches):
		for r in frappe.db.sql(
			"""select sbe.batch_no, sum(sbe.qty) as qty
			from `tabStock Entry` se
			join `tabSerial and Batch Bundle` sbb
				on sbb.voucher_type = 'Stock Entry' and sbb.voucher_no = se.name
				and sbb.docstatus = 1 and sbb.is_cancelled = 0
			join `tabSerial and Batch Entry` sbe on sbe.parent = sbb.name
			where se.docstatus = 1 and se.purpose in ('Material Transfer', 'Material Issue')
				and sbe.batch_no in %(b)s and sbe.warehouse in %(fm)s
			group by sbe.batch_no
			union all
			select sed.batch_no,
				sum(case when sed.t_warehouse in %(fm)s then sed.transfer_qty else 0 end)
				- sum(case when sed.s_warehouse in %(fm)s then sed.transfer_qty else 0 end) as qty
			from `tabStock Entry` se
			join `tabStock Entry Detail` sed on sed.parent = se.name
			where se.docstatus = 1 and se.purpose in ('Material Transfer', 'Material Issue')
				and sed.batch_no in %(b)s and ifnull(sed.serial_and_batch_bundle, '') = ''
				and (sed.t_warehouse in %(fm)s or sed.s_warehouse in %(fm)s)
			group by sed.batch_no""",
			{"b": tuple(part), "fm": for_mill},
			as_dict=True,
		):
			out[r.batch_no] += flt(r.qty)
	return {b: flt(q, 6) for b, q in out.items() if flt(q, 6) > 0}


# Team feedback 16 (16 Dec 2026), item 13: a Finish Work Order that makes bars
# into Restraight, Rework or Bubbling leaves them waiting for QC; the PO Sheet
# showed them as QC Accepted (MUBT-17558 in Restraight, 2 bars). They count as
# under inspection, as in the Quality Inspection warehouse, until a Stock
# Transfer moves them on.
AWAITING_QC_WAREHOUSE_NAMES = ("Restraight", "Rework", "Bubbling")


def batch_warehouse_balances(batches):
	"""{(item_code, batch_no): {warehouse: qty}} the batch holds now, where it holds some.

	Team feedback 16 (16 Dec 2026), MAD-226: the Warehouse column of Show Batch
	Wise listed every warehouse the batch had ever been in while the item had
	stock there: it read the Stock Ledger's qty after transaction, which is the
	item's balance in the warehouse, not the batch's. A batch made into Finished
	Goods, moved to For Mill (EXTRA) when its order closed and then sold showed
	"Finished Goods - MUPL, For Mill (EXTRA) - MUPL", so the column filter for
	"for mill" found it. The batch's own balance is its Serial and Batch Entry
	rows (submitted, not cancelled), as ERPNext's batch qty; ledger rows that
	carry the batch without a bundle (older ERPNext) are added."""
	out = defaultdict(lambda: defaultdict(float))
	batches = sorted(b for b in set(batches or ()) if b)
	for part in _chunks(batches):
		for r in frappe.db.sql(
			"""select sbb.item_code, sbe.batch_no, sbe.warehouse, sum(sbe.qty) as qty
			from `tabSerial and Batch Entry` sbe
			join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
			where sbb.docstatus = 1 and sbb.is_cancelled = 0 and sbe.batch_no in %(b)s
			group by sbb.item_code, sbe.batch_no, sbe.warehouse
			union all
			select item_code, batch_no, warehouse, sum(actual_qty) as qty
			from `tabStock Ledger Entry`
			where is_cancelled = 0 and batch_no in %(b)s and ifnull(serial_and_batch_bundle, '') = ''
			group by item_code, batch_no, warehouse""",
			{"b": tuple(part)},
			as_dict=True,
		):
			out[(r.item_code, r.batch_no)][r.warehouse] += flt(r.qty)
	return {
		key: {wh: flt(qty, 6) for wh, qty in by_wh.items() if wh and flt(qty, 6) > 0}
		for key, by_wh in out.items()
	}


def split_by_bundle_batches(pr_rows):
	"""Purchase Receipt rows, one per batch: a row whose Serial and Batch Bundle
	holds several batches becomes one row per batch, with that batch's qty and
	pieces (the batch's own length is read from the Batch).

	Team feedback 16 (16 Dec 2026), item 9: a receipt takes several lengths,
	each its own batch, and the PO Sheet showed them together on one row. ERPNext
	fills a row's Batch No only when its bundle holds one batch, so a row with
	several had none: it showed as one row without a batch, and nothing of it
	was judged by where its batches are (Quality Inspection, Rejected)."""
	pr_rows = list(pr_rows or [])
	bundles = [r.serial_and_batch_bundle for r in pr_rows if not r.get("batch_no") and r.get("serial_and_batch_bundle")]
	entries = defaultdict(list)
	for e in _get_all("Serial and Batch Entry", "parent", bundles, None, ["parent", "batch_no", "qty", "pieces"],
			order_by="`tabSerial and Batch Entry`.`idx` ASC"):
		if e.batch_no:
			entries[e.parent].append(e)
	out = []
	for r in pr_rows:
		parts = entries.get(r.get("serial_and_batch_bundle")) if not r.get("batch_no") else None
		if not parts:
			out.append(r)
			continue
		total = sum(abs(_float(e.qty)) for e in parts)
		row_pieces = _float(r.pieces)
		use_own_pieces = all(_float(e.pieces) > 0 for e in parts)
		given = 0
		for i, e in enumerate(parts):
			qty = abs(_float(e.qty))
			if use_own_pieces:
				pieces = abs(_float(e.pieces))
			elif i == len(parts) - 1:
				pieces = row_pieces - given
			else:
				pieces = round(row_pieces * qty / total) if total else 0
			given += pieces
			out.append(frappe._dict(r, name=f"{r.name}:{e.batch_no}", batch_no=e.batch_no, qty=qty,
				received_qty=qty, pieces=pieces, average_length=None))
	return out


class PoSheetBulk:
	def __init__(self, sales_orders, item_filter=None):
		so_names = [so.name for so in sales_orders]

		# Order lines, in the order the per-order query gave them.
		item_filters = {"item_code": ["in", item_filter]} if item_filter else {}
		self._so_items = defaultdict(list)
		line_fields = ["name", "parent", "item_code", "item_name", "length_size", "qty", "pieces", "rate",
			"assorted_length", "is_manufacture", "warehouse", "stock_reserved_qty"]
		# QC per line (team feedback 7, Q5); the order header before the line
		# field exists on the site.
		line_qc = frappe.db.has_column("Sales Order Item", "quality_required")
		if line_qc:
			line_fields.append("quality_required")
		if frappe.db.has_column("Sales Order Item", "madhav_line_closed"):  # MAD-246
			line_fields.append("madhav_line_closed")
		header_qc = {} if line_qc else {so.name: so.get("quality_required") for so in sales_orders}
		for r in _get_all(
			"Sales Order Item", "parent", so_names, item_filters, line_fields,
			order_by="`tabSales Order Item`.`modified` DESC",
		):
			if not line_qc:
				r.quality_required = header_qc.get(r.parent) or 0
			self._so_items[r.parent].append(r)
		lines = [r for rows in self._so_items.values() for r in rows]
		line_names = [r.name for r in lines]
		items = {r.item_code for r in lines}

		# Work Orders per order + item.
		self._work_orders = defaultdict(list)
		for r in _get_all("Work Order", "sales_order", so_names, {"docstatus": 1},
				["name", "qty", "pieces", "pending_pcs", "produced_qty", "sales_order", "production_item",
					"sales_order_item"],
				order_by="`tabWork Order`.`modified` ASC"):
			self._work_orders[(r.sales_order, r.production_item)].append(r)
		self._work_order_line = {
			r.name: (r.sales_order, r.sales_order_item) for rows in self._work_orders.values() for r in rows
		}

		# Finish Work Order rows (Pending Work Orders) of the order, directly or as the old order.
		self._pwo = defaultdict(list)
		seen = defaultdict(set)
		pwo_all = _get_all("Pending Work Orders", None, so_names,
				{"docstatus": 1, "item": ["in", list(items) or [""]]},
				["name", "ready_pieces", "ready_qty", "sales_order", "item", "item_name", "length_size",
					"pieces", "qty", "target_warehouse", "stock_entry_reference", "work_order", "variation",
					"old_sales_order", "calculated_qty", "deliver_as_qty", "make_it_unplanned", "old_work_order"],
				order_by="`tabPending Work Orders`.`modified` DESC",
				or_in_fields=["sales_order", "old_sales_order"])
		# MAD-208 (team feedback 17): a rolled-back row made nothing that is
		# still there; it is made again on a new Finish Work Order.
		from madhav.madhav.doctype.finish_work_order.roll_back import roll_back_entries

		self.rolled_back_entries = set(roll_back_entries([r.stock_entry_reference for r in pwo_all]))
		for r in pwo_all:
			if r.stock_entry_reference in self.rolled_back_entries:
				continue
			r.ready_qty = posted_ready_qty(r)
			for so in {r.sales_order, r.old_sales_order}:
				if so and r.name not in seen[(so, r.item)]:
					seen[(so, r.item)].add(r.name)
					self._pwo[(so, r.item)].append(r)
		pwo_rows = [r for rows in self._pwo.values() for r in rows]
		# An unplanned row's Old Work Order (the order's own, which names the
		# line) when it is not among the order's submitted Work Orders above.
		old_wos = {r.old_work_order for r in pwo_rows if r.get("old_work_order")} - set(self._work_order_line)
		for r in _get_all("Work Order", "name", old_wos, None, ["name", "sales_order", "sales_order_item"]):
			self._work_order_line[r.name] = (r.sales_order, r.sales_order_item)

		# Manufacture Stock Entries per Work Order.
		wo_names = {r.name for rows in self._work_orders.values() for r in rows}
		wo_names |= {r.work_order for r in pwo_rows if r.work_order}
		self._stock_entries = defaultdict(list)
		for r in _get_all("Stock Entry", "work_order", wo_names, {"docstatus": 1}, ["name", "work_order"]):
			if r.name in self.rolled_back_entries:
				continue  # its QC transfers no longer count for the line (MAD-208)
			self._stock_entries[r.work_order].append(r.name)

		# Rejected warehouses, and stock transferred there from each Stock Entry, per item.
		self.rejected_warehouses = set(frappe.get_all("Warehouse", filters={"is_rejected_warehouse": 1}, pluck="name"))
		# For Mill (EXTRA): extra bars made unplanned; Show Batch Wise leaves
		# what was made there out of the order's batch rows (team feedback 13, MAD-201).
		from madhav.madhav.utils.close_sales_order import FOR_MILL

		self.for_mill_warehouses = set(frappe.get_all("Warehouse", filters={"warehouse_name": FOR_MILL}, pluck="name"))
		# Restraight / Rework / Bubbling: bars made there wait for QC, like the
		# Quality Inspection warehouse (team feedback 16, item 13).
		self.awaiting_qc_warehouses = set(frappe.get_all(
			"Warehouse", filters={"warehouse_name": ["in", list(AWAITING_QC_WAREHOUSE_NAMES)]}, pluck="name"
		))
		self._rejected_qty = defaultdict(float)
		if self.rejected_warehouses:
			for item_code, source, qty in frappe.db.sql(
				"""select sti.item_code, sti.source_document_name, sti.qty
				from `tabStock Transfer Item` sti
				join `tabStock Transfer` st on st.name = sti.parent
				where st.docstatus = 1 and st.target_warehouse in %(wh)s
					and sti.source_document_type = 'Stock Entry'
				order by st.name, sti.idx""",
				{"wh": list(self.rejected_warehouses)},
			):
				self._rejected_qty[(item_code, source)] += qty or 0

		# First Stock Entry Detail row of each (Stock Entry, item).
		self._se_detail = {}
		for r in _get_all("Stock Entry Detail", "parent", {r.stock_entry_reference for r in pwo_rows},
				None, ["parent", "item_code", "batch_no", "length", "qty"],
				order_by="`tabStock Entry Detail`.`modified` ASC"):
			self._se_detail.setdefault((r.parent, r.item_code), r)

		# Trading lines: Purchase Receipt rows of the order line.
		self._pr_items = defaultdict(list)
		pr_rows = _get_all("Purchase Receipt Item", "sales_order_item", line_names, {"docstatus": 1},
				["name", "qty", "pieces", "received_qty", "batch_no", "warehouse", "length_size_inch",
					"average_length", "sales_order", "sales_order_item", "serial_and_batch_bundle"],
				order_by="`tabPurchase Receipt Item`.`modified` DESC")
		for r in split_by_bundle_batches(pr_rows):
			self._pr_items[(r.sales_order, r.sales_order_item)].append(r)

		# Reservations of each line, with their batch rows (pieces, and for
		# Show Batch Wise each reserved batch; team feedback 13, MAD-201).
		self._sre = defaultdict(list)
		for r in _get_all("Stock Reservation Entry", "voucher_no", so_names,
				{"voucher_type": "Sales Order", "docstatus": 1},
				["name", "reserved_qty", "delivered_qty", "warehouse", "voucher_no", "voucher_detail_no",
					"from_voucher_type"]):
			self._sre[(r.voucher_no, r.voucher_detail_no)].append(r)
		self._load_reservation_batches()

		batches = {r.batch_no for r in self._se_detail.values() if r.batch_no}
		batches |= {r.batch_no for rows in self._pr_items.values() for r in rows if r.batch_no}
		# Batches reserved from free stock get their own batch row (the others are the line's own production).
		from madhav.madhav.report.po_sheet.qc_columns import is_reserved_source

		batches |= {
			b.batch_no for rows in self._sre.values() for r in rows if is_reserved_source(r.from_voucher_type)
			for b in r.batches if b.batch_no
		}
		self._batch_length = {
			r.name: r.average_length
			for r in _get_all("Batch", "name", batches, None, ["name", "average_length"])
		}
		self._load_batch_ledger(batches, items)
		self._batch_balance = batch_warehouse_balances(batches)
		self._written_off = written_off_qty({r.batch_no for r in self._se_detail.values() if r.batch_no})
		self._moved_to_for_mill = moved_to_for_mill_qty(
			{r.batch_no for r in self._se_detail.values() if r.batch_no}, self.for_mill_warehouses
		)

		self._load_qc(so_names, line_names, wo_names, self._pr_items)

		self._dispatch = LineDispatch(line_names)

		self._grade = {}
		for r in _get_all("Item Variant Attribute", "parent", items, {"attribute": "Grade"},
				["parent", "attribute_value"], order_by="`tabItem Variant Attribute`.`modified` DESC"):
			self._grade.setdefault(r.parent, r.attribute_value or "")

		self._city = {
			r.name: r.city or ""
			for r in _get_all("Address", "name", {so.customer_address for so in sales_orders}, None, ["name", "city"])
		}

	def _load_reservation_batches(self):
		"""Each reservation's batch rows (r.batches: batch_no, qty, pieces) and its pieces (r.pieces)."""
		sre_names = [r.name for rows in self._sre.values() for r in rows]
		batches = defaultdict(list)
		for r in _get_all("Serial and Batch Entry", "parent", sre_names,
				{"parenttype": "Stock Reservation Entry"}, ["parent", "batch_no", "qty", "pieces"],
				order_by="`tabSerial and Batch Entry`.`idx` ASC"):
			batches[r.parent].append(frappe._dict(batch_no=r.batch_no, qty=_float(r.qty), pieces=_float(r.pieces)))
		for rows in self._sre.values():
			for r in rows:
				r.batches = batches.get(r.name, [])
				r.pieces = sum(b.pieces for b in r.batches)

	def _load_qc(self, so_names, line_names, wo_names, pr_items):
		"""What the QC columns need (team feedback 7: PO 3/4/5, Q5)."""
		from madhav.madhav.utils.qc_line import qc_warehouses

		self.qc_warehouses = qc_warehouses()

		# Stock Transfer rows by source: (item, Stock Entry / Purchase Receipt)
		# for the line's own stock, QC hold for reserved stock.
		self._transfers = defaultdict(list)
		self._hold_transfers = defaultdict(list)
		hold_names = set()
		for r in frappe.db.sql(
			"""select sti.item_code, sti.batch, sti.qty, sti.pieces, sti.source_document_type,
				sti.source_document_name,
				ifnull(nullif(sti.source_warehouse, ''), st.source_warehouse) as source_warehouse,
				ifnull(nullif(sti.target_warehouse, ''), st.target_warehouse) as target_warehouse
			from `tabStock Transfer Item` sti
			join `tabStock Transfer` st on st.name = sti.parent
			where st.docstatus = 1
				and sti.source_document_type in ('Stock Entry', 'Purchase Receipt', 'Stock Reservation Entry')
			order by st.name, sti.idx""",
			as_dict=True,
		):
			r.pieces = _float(r.pieces)
			if r.source_document_type == "Stock Reservation Entry":
				hold_names.add(r.source_document_name)
				self._hold_transfers[r.source_document_name].append(r)
			else:
				self._transfers[(r.item_code, r.source_document_name)].append(r)
		# Holds (cancelled ones too, once fully decided) by order line.
		self._holds_of_line = defaultdict(list)
		for r in _get_all("Stock Reservation Entry", "name", hold_names, None, ["name", "voucher_detail_no"]):
			self._holds_of_line[r.voucher_detail_no].append(r.name)
		# MAD-134: stock held in QC for a line without a reservation (its move
		# to QC is the hold). Counted like a hold in QC: Reserved and Under
		# Inspection; what Stock Transfers rejected of it is QC Rejected.
		from madhav.madhav.utils.qc_line import pending_holds

		self._held = defaultdict(list)
		for h in pending_holds(sales_order_items=line_names, include_closed=True):
			self._holds_of_line[h.sales_order_item].append(h.stock_entry)
			self._hold_transfers[h.stock_entry] = [
				r for r in self._transfers.get((h.item_code, h.stock_entry), ()) if (r.batch or "") == (h.batch_no or "")
			]
			if h.open_qty > 0:
				self._held[h.sales_order_item].append(frappe._dict(
					name=h.stock_entry, reserved_qty=h.open_qty, delivered_qty=0, pieces=float(h.open_pieces),
					warehouse=h.warehouse, from_voucher_type=h.qc_for_doctype, batch_no=h.batch_no,
				))

		# Own production a Party Transfer gave to another order.
		self._given = defaultdict(list)
		if frappe.db.table_exists("Party Transfer Item"):
			for r in frappe.db.sql(
				"""select pti.from_sales_order_item, pti.batch_no, pti.transfer_qty, pti.transfer_pieces
				from `tabParty Transfer Item` pti
				join `tabParty Transfer` pt on pt.name = pti.parent
				where pt.docstatus = 1 and pti.source_type = 'Production'
					and pti.from_sales_order_item in %(lines)s""",
				{"lines": tuple(line_names) or ("",)},
				as_dict=True,
			):
				self._given[r.from_sales_order_item].append(r)

	def transfers(self, item_code, sources):
		"""Submitted Stock Transfer rows of the line's own stock (by its Stock Entries / Purchase Receipts)."""
		return [r for src in sources for r in self._transfers.get((item_code, src), ())]

	def hold_transfers(self, line):
		"""Stock Transfer rows that accepted or rejected the line's QC holds."""
		return [r for h in self._holds_of_line.get(line, ()) for r in self._hold_transfers.get(h, ())]

	def held(self, line):
		"""Stock held in QC for the line, not reserved yet (MAD-134), as
		reservation-like rows for reservation_split."""
		return self._held.get(line, [])

	def given_away(self, line):
		return self._given.get(line, [])

	def written_off(self, batch_no):
		"""Weight of an own-production batch issued out by Material Issue."""
		return self._written_off.get(batch_no, 0)

	def moved_to_for_mill(self, batch_no):
		"""Weight of an own-production batch moved into For Mill (EXTRA) (see moved_to_for_mill_qty)."""
		return self._moved_to_for_mill.get(batch_no, 0)

	def posted_qty(self, pwo):
		"""Weight a Finish Work Order row put into stock (its manufacture
		entry's finished row). Older Deliver-as-Qty-off rows posted the
		section weight; since team feedback 12 every row posts Actual Ready
		Qty. Falls back to Actual Ready Qty."""
		row = self._se_detail.get((pwo.get("stock_entry_reference"), pwo.get("item")))
		return flt(row.get("qty")) if row and flt(row.get("qty")) > 0 else flt(pwo.get("ready_qty"))

	def _load_batch_ledger(self, batches, items):
		"""Stock ledger rows of each batch: through its bundles (v15), else by batch_no."""
		bundles_of = defaultdict(set)
		for r in _get_all("Serial and Batch Entry", "batch_no", batches, {"docstatus": 1}, ["parent", "batch_no"]):
			bundles_of[r.batch_no].add(r.parent)
		self._bundles_of = bundles_of
		fields = ["warehouse", "qty_after_transaction", "posting_date", "posting_time", "creation", "item_code"]
		self._sle_by_bundle = defaultdict(list)
		for r in _get_all("Stock Ledger Entry", "serial_and_batch_bundle",
				{b for v in bundles_of.values() for b in v},
				{"is_cancelled": 0, "item_code": ["in", list(items) or [""]]},
				fields + ["serial_and_batch_bundle"]):
			self._sle_by_bundle[r.serial_and_batch_bundle].append(r)
		self._sle_by_batch_no = defaultdict(list)
		for r in _get_all("Stock Ledger Entry", "batch_no", batches,
				{"is_cancelled": 0, "item_code": ["in", list(items) or [""]]}, fields + ["batch_no"]):
			self._sle_by_batch_no[(r.item_code, r.batch_no)].append(r)

	# ------------------------------------------------------------------
	def so_items(self, sales_order):
		return self._so_items.get(sales_order, [])

	def work_orders(self, sales_order, item_code):
		return self._work_orders.get((sales_order, item_code), [])

	def pwo_rows(self, sales_order, item_code):
		return self._pwo.get((sales_order, item_code), [])

	def stock_entries(self, wo_names):
		return [se for wo in wo_names for se in self._stock_entries.get(wo, [])]

	def rejected_transfer_qty(self, item_code, se_names):
		return sum(self._rejected_qty.get((item_code, se), 0) for se in se_names)

	def stock_entry_detail(self, stock_entry, item_code):
		row = self._se_detail.get((stock_entry, item_code))
		return [row] if row else []

	def batch_length(self, batch_no):
		return self._batch_length.get(batch_no)

	def sle_by_batch(self, item_code, batch_no):
		"""Same rows and order as po_sheet.get_sle_by_batch."""
		rows = [
			r for b in self._bundles_of.get(batch_no, ())
			for r in self._sle_by_bundle.get(b, ()) if r.item_code == item_code
		]
		if not rows:
			rows = list(self._sle_by_batch_no.get((item_code, batch_no), ()))
		rows.sort(key=lambda r: (r.posting_date, r.posting_time, r.creation), reverse=True)
		return rows

	def batch_warehouse_qty(self, item_code, batch_no):
		"""{warehouse: qty} the batch itself holds now, in each warehouse where it has some."""
		return dict(self._batch_balance.get((item_code, batch_no), {}))

	def pr_items(self, sales_order, line):
		return self._pr_items.get((sales_order, line), [])

	def reservations(self, sales_order, line):
		return self._sre.get((sales_order, line), [])

	def work_order_line(self, work_order):
		"""(sales_order, sales_order_item) of a Work Order of the run's orders; None for others."""
		return self._work_order_line.get(work_order)

	def dispatch(self, line):
		"""(pieces, qty) as po_sheet.get_line_dispatch."""
		return self._dispatch.dispatch(line)

	def dispatch_by_batch(self, line):
		"""{batch_no: PcQty} the line dispatched, per batch."""
		return self._dispatch.dispatch_by_batch(line)

	def returned(self, line):
		"""(pieces, qty) the customer returned on the line, both positive."""
		return self._dispatch.returned(line)

	def returned_by_batch(self, line):
		"""{batch_no: PcQty} the customer returned on the line, per batch, positive."""
		return self._dispatch.returned_by_batch(line)

	def grade(self, item_code):
		return self._grade.get(item_code, "")

	def city(self, address):
		return self._city.get(address, "") if address else ""


class LineDispatch:
	"""Dispatch of order lines, for many lines at once: (pieces, qty) as po_sheet.get_line_dispatch."""

	def __init__(self, line_names):
		self._dispatch_rows = defaultdict(list)
		for r in _get_all("Delivery Note Item", "so_detail", line_names, {"docstatus": 1},
				["qty", "pieces", "so_detail", "batch_no", "serial_and_batch_bundle"]):
			self._dispatch_rows[r.so_detail].append(r)
		invoice_rows = [
			r for r in _get_all("Sales Invoice Item", "so_detail", line_names, {"docstatus": 1},
				["qty", "pieces", "parent", "dn_detail", "delivery_note", "so_detail", "batch_no",
					"serial_and_batch_bundle"])
			if not r.dn_detail and not r.delivery_note
		]
		# Only invoices that moved stock themselves (Update Stock) count.
		stock_invoices = {
			r.name for r in _get_all("Sales Invoice", "name", {r.parent for r in invoice_rows},
				{"update_stock": 1}, ["name"])
		}
		self._invoice_rows = defaultdict(list)
		for r in invoice_rows:
			if r.parent in stock_invoices:
				self._invoice_rows[r.so_detail].append(r)

	def dispatch(self, line):
		rows = self._dispatch_rows.get(line, []) + self._invoice_rows.get(line, [])
		return sum(dispatched_pieces(d) for d in rows), sum(float(d.qty or 0) for d in rows)

	def dispatch_by_batch(self, line):
		"""{batch_no: PcQty} the line dispatched, returns netted (team feedback 10, 3.2).

		A note row's batches are in its Serial and Batch Bundle (pieces on each
		entry) or, on old rows, in its Batch No. A row with neither is left out:
		the PO Sheet puts it on the line's first row.
		"""
		return self._by_batch(self._dispatch_rows.get(line, []) + self._invoice_rows.get(line, []))

	def returned_by_batch(self, line):
		"""{batch_no: PcQty} of the line's return rows, positive (team feedback 13,
		MAD-201: Show Batch Wise puts a return on the row of the batch it returned)."""
		from madhav.madhav.report.po_sheet.qc_columns import PcQty

		rows = [
			d for d in self._dispatch_rows.get(line, []) + self._invoice_rows.get(line, [])
			if float(d.qty or 0) < 0
		]
		return {b: PcQty(abs(v.pcs), abs(v.qty)) for b, v in self._by_batch(rows).items()}

	def _by_batch(self, rows):
		from madhav.madhav.report.po_sheet.qc_columns import ZERO, PcQty

		entries = self._bundle_entries([r.serial_and_batch_bundle for r in rows if r.serial_and_batch_bundle])
		out = {}
		for r in rows:
			sign = -1 if float(r.qty or 0) < 0 else 1
			parts = entries.get(r.serial_and_batch_bundle) if r.serial_and_batch_bundle else None
			if parts:
				row_qty = abs(float(r.qty or 0))
				for e in parts:
					qty = abs(float(e.qty or 0))
					pieces = abs(float(e.pieces or 0))
					if not pieces and row_qty:
						pieces = abs(float(r.pieces or 0)) * qty / row_qty
					out[e.batch_no] = out.get(e.batch_no, ZERO) + PcQty(sign * pieces, sign * qty)
			elif r.get("batch_no"):
				out[r.batch_no] = out.get(r.batch_no, ZERO) + PcQty(dispatched_pieces(r), float(r.qty or 0))
		return out

	def _bundle_entries(self, bundles):
		if not hasattr(self, "_bundle_cache"):
			self._bundle_cache = {}
		todo = [b for b in set(bundles) if b not in self._bundle_cache]
		for b in todo:
			self._bundle_cache[b] = []
		for e in _get_all("Serial and Batch Entry", "parent", todo, None, ["parent", "batch_no", "qty", "pieces"]):
			if e.batch_no:
				self._bundle_cache[e.parent].append(e)
		return {b: self._bundle_cache.get(b, []) for b in bundles}

	def returned(self, line):
		"""(pieces, qty) of the line's return rows (negative qty), both positive."""
		rows = [
			d for d in self._dispatch_rows.get(line, []) + self._invoice_rows.get(line, [])
			if float(d.qty or 0) < 0
		]
		return sum(abs(float(d.pieces or 0)) for d in rows), -sum(float(d.qty or 0) for d in rows)


def dispatched_pieces(row):
	"""Pieces a dispatch row adds to its order line; a return's pieces come off.

	A return row carries its weight negative but its pieces as a positive count
	(copied from the note it returns), so adding them up raised the line's
	Dispatch PCS on every return: 147 delivered, 37 returned showed 184
	(team feedback 7, Q6, 3 Dec 2026).
	"""
	pieces = float(row.pieces or 0)
	return -abs(pieces) if float(row.qty or 0) < 0 else pieces


def _float(value):
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def order_lines(so_names):
	"""Every line of the orders, with the fields an order's Complete / Incomplete status needs."""
	return _get_all("Sales Order Item", "parent", so_names, None, ["name", "parent", "qty", "pieces"])
