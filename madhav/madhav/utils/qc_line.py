# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""QC on the Sales Order line (team feedback 7, answer Q5, 3 Dec 2026).

The team's plan:

* QC is set per order line (``Sales Order Item.quality_required``). The
  order header field is a "set all lines" convenience.
* A line without QC: what is produced or reserved counts as QC Accepted.
* A line with QC: stock waits in the Quality Inspection warehouse (Under
  Inspection). A Stock Transfer to Finished Goods accepts it; a transfer to a
  rejected warehouse rejects it.
* Stock reserved by the Batch Wise Reservation Tool or a Party Transfer
  follows the same rule ("Route every reservation through the QC stage"):
  on a QC line the stock is first moved to the QC warehouse by a Material
  Transfer and reserved there for the line. That reservation is a **QC
  hold**. A Stock Transfer from the QC warehouse then accepts it (the
  reservation moves with the stock to the target warehouse) or rejects it
  (the reservation is released; the stock stays in the rejected warehouse).

Decisions taken here (reported to the team):

* Stock accepted for one order is inspected again when it is reserved for
  another QC line: customer inspection is per order.
* A QC hold can't be moved on by a Party Transfer while it is under
  inspection: accept or reject it first.
* The tool or Party Transfer can't be cancelled once a Stock Transfer has
  accepted or rejected part of its stock: cancel that Stock Transfer first.
  Cancelled before QC, the stock goes back where it came from.

Team feedback 12 (10 Dec 2026, MAD-147 / MAD-205): the Sales Order's own
Reserve (and Reserve Stock on submit) on a QC line sends the stock to QC:
it picks the batches as Reserve always does, then hands them to a Batch Wise
Reservation Tool made for it (``send_reserve_to_qc``), which moves them to
Quality Inspection and holds them there, as below. That tool document is
what a user cancels to take it back, and what the Stock Transfer reserves
from when QC accepts. A Stock Upload has no QC step any more.

MAD-134 (team feedback 11, point 1.5, 8 Dec 2026): stock the tool or a Party
Transfer sends to QC for a QC line is **reserved only after QC acceptance**.
The move to QC is the hold (a **pending hold**): its Material Transfer names
the tool or Party Transfer row (``qc_for_*``), and no reservation is made.
The Stock Transfer that accepts it to Finished Goods reserves it for the
line; a rejection leaves it free in Rejected. Until then the held stock
counts for the line wherever a reservation would (the tool's limits and the
order's 20 %, planning, the PO Sheet), and no other flow may take it out of
QC (``validate_held_stock_not_taken``). Holds made before this change are
reservations in QC and keep working as before.

Stock Upload holds (MAD-147 with MAD-134, 9 Dec, undone by team feedback 12)
are still recognised: the upload's Material Transfer to QC, or its Material
Receipt into a QC warehouse, with QC Route For = the upload and no row; the
row is the upload row with the entry's batch. No upload makes them now.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

# Documents whose reservations on a QC line go through the QC warehouse.
QC_ROUTED_SOURCES = ("Batch Wise Reservation Tool", "Party Transfer", "Stock Upload")

HOLD_DOCTYPE = "Stock Reservation Entry"

# MAD-134: sources whose move to QC is the hold itself (no reservation until
# a Stock Transfer accepts it). A Stock Transfer row of such a hold has the
# Material Transfer to QC as its source document.
PENDING_HOLD_SOURCES = ("Batch Wise Reservation Tool", "Party Transfer", "Stock Upload")
MOVE_DOCTYPE = "Stock Entry"

QTY_EPSILON = 0.0005


# ----------------------------------------------------------------------
# The line's QC flag
# ----------------------------------------------------------------------

def has_line_qc_column():
	return frappe.db.has_column("Sales Order Item", "quality_required")


def line_quality_required(sales_order_item=None, sales_order=None):
	"""QC flag of one order line; the order header for an order without lines
	(or before the line field exists on the site)."""
	if sales_order_item and has_line_qc_column():
		value = frappe.db.get_value("Sales Order Item", sales_order_item, "quality_required")
		if value is not None:
			return cint(value)
	if sales_order:
		return cint(frappe.db.get_value("Sales Order", sales_order, "quality_required"))
	return 0


def apply_header_to_lines(doc, method=None):
	"""Sales Order validate: the header "Quality Required" sets every line.

	* New order with the header ticked and no line ticked: all lines get QC
	  (orders made by import or API that only set the header).
	* Header changed on an existing order: every line follows it.
	Otherwise each line keeps its own value.
	"""
	if not doc.meta.has_field("quality_required"):
		return
	lines = doc.get("items") or []
	if not lines or not frappe.get_meta("Sales Order Item").has_field("quality_required"):
		return
	header = cint(doc.get("quality_required"))
	if doc.is_new() or not doc.get_doc_before_save():
		if header and not any(cint(row.get("quality_required")) for row in lines):
			for row in lines:
				row.quality_required = 1
		return
	before = doc.get_doc_before_save()
	if cint(before.get("quality_required")) != header:
		for row in lines:
			row.quality_required = header


# ----------------------------------------------------------------------
# QC warehouses
# ----------------------------------------------------------------------

def _company_qc_warehouses():
	cache = getattr(frappe.local, "madhav_qc_warehouses", None)
	if cache is None:
		cache = {}
		fields = ["name", "default_quality_inspection_warehouse"]
		if frappe.db.has_column("Company", "quality_warehouse"):
			fields.append("quality_warehouse")
		for c in frappe.get_all("Company", fields=fields):
			cache[c.name] = frappe._dict(
				manufacture=c.get("default_quality_inspection_warehouse"),
				trading=c.get("quality_warehouse"),
			)
		frappe.local.madhav_qc_warehouses = cache
	return cache


def clear_cache():
	frappe.local.madhav_qc_warehouses = None


def qc_warehouses(company=None):
	"""Quality Inspection warehouses: the company's QI warehouse (Finish Work
	Order) and its trading QI warehouse (Purchase Receipt)."""
	out = set()
	for name, whs in _company_qc_warehouses().items():
		if company and name != company:
			continue
		out.update(w for w in (whs.manufacture, whs.trading) if w)
	return out


def is_qc_warehouse(warehouse):
	return bool(warehouse) and warehouse in qc_warehouses()


def qc_warehouse_for_line(company, sales_order_item, throw=True):
	"""Where a QC line's reserved stock waits: the QI warehouse Finish Work
	Order uses for made items, the Purchase Receipt one for trading items.
	None instead of an error with throw=False (Stock Upload preview)."""
	whs = _company_qc_warehouses().get(company) or frappe._dict()
	is_manufacture = cint(frappe.db.get_value("Sales Order Item", sales_order_item, "is_manufacture"))
	first, second = (whs.manufacture, whs.trading) if is_manufacture else (whs.trading, whs.manufacture)
	for wh in (first, second):
		if wh and frappe.db.get_value("Warehouse", wh, "company") == company:
			return wh
	if not throw:
		return None
	frappe.throw(
		_("Company {0} needs a Quality Inspection warehouse to reserve stock for an order line with QC.").format(
			frappe.bold(company)
		),
		title=_("Quality Inspection Warehouse"),
	)


def is_rejected_warehouse(warehouse):
	return bool(warehouse) and cint(frappe.db.get_value("Warehouse", warehouse, "is_rejected_warehouse"))


def needs_qc_route(sales_order_item, warehouse, sales_order=None):
	"""Must stock reserved for this line from this warehouse go to QC first?"""
	return bool(line_quality_required(sales_order_item, sales_order)) and not is_qc_warehouse(warehouse)


# ----------------------------------------------------------------------
# Moving stock to the QC warehouse and back
# ----------------------------------------------------------------------

def move_to_qc(company, rows, qc_for_doctype, qc_for_name, qc_for_detail=None, posting_date=None,
		posting_time=None):
	"""Material Transfer of ``rows`` into the QC warehouse; returns its name.

	rows: dicts with item_code, batch_no, qty, pieces, length, section_weight,
	s_warehouse, t_warehouse.
	"""
	return make_transfer(
		company, rows, qc_for_doctype, qc_for_name, qc_for_detail,
		remarks=_("To Quality Inspection for {0} {1}").format(qc_for_doctype, qc_for_name),
		posting_date=posting_date, posting_time=posting_time,
	)


def make_transfer(company, rows, qc_for_doctype, qc_for_name, qc_for_detail=None, remarks=None,
		posting_date=None, posting_time=None):
	"""Material Transfer of ``rows`` made for a document (``qc_for_*`` name
	it, so cancelling that document cancels the transfer: ``cancel_qc_moves``).
	Only a transfer into a QC warehouse is a QC hold (``pending_holds``).
	Returns its name."""
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = "Material Transfer"
	se.purpose = "Material Transfer"
	se.company = company
	if posting_date:
		se.set_posting_time = 1
		se.posting_date = posting_date
		if posting_time:
			se.posting_time = posting_time
	if se.meta.has_field("qc_for_doctype"):
		se.qc_for_doctype = qc_for_doctype
		se.qc_for_name = qc_for_name
		se.qc_for_detail = qc_for_detail
	se.remarks = remarks
	cost_center, branch = move_dimensions(company, rows[0].get("batch_no") if rows else None)
	if branch and se.meta.has_field("branch"):
		se.branch = branch
	for r in rows:
		se.append(
			"items",
			{
				"cost_center": cost_center,
				"branch": branch,
				"item_code": r["item_code"],
				"qty": flt(r["qty"], 3),
				"s_warehouse": r["s_warehouse"],
				"t_warehouse": r["t_warehouse"],
				"batch_no": r.get("batch_no"),
				"use_serial_batch_fields": 1,
				"pieces": cint(r.get("pieces")),
				"average_length": flt(r.get("length")),
				"section_weight": flt(r.get("section_weight")),
			},
		)
	se.flags.ignore_permissions = True
	se.insert()
	se.submit()
	return se.name


def move_dimensions(company, batch_no=None):
	"""Cost center and branch of a move to QC: those of the Stock Entry that
	made the batch, else of the company's latest Stock Transfer (the team
	enters Rolling Division there), else the company default."""
	cost_center = branch = None
	reference = frappe.db.get_value("Batch", batch_no, ["reference_doctype", "reference_name"], as_dict=True) \
		if batch_no else None
	if reference and reference.reference_doctype == "Stock Entry" and reference.reference_name:
		cost_center = frappe.db.get_value(
			"Stock Entry Detail", {"parent": reference.reference_name, "cost_center": ["is", "set"]}, "cost_center"
		)
		if frappe.get_meta("Stock Entry").has_field("branch"):
			branch = frappe.db.get_value("Stock Entry", reference.reference_name, "branch")
	if not cost_center or not branch:
		last = frappe.get_all(
			"Stock Transfer", filters={"docstatus": 1, "company": company},
			fields=["cost_center", "branch"], order_by="creation desc", limit=1,
		)
		if last:
			cost_center = cost_center or last[0].cost_center
			branch = branch or last[0].get("branch")
	cost_center = cost_center or frappe.get_cached_value("Company", company, "cost_center")
	if cost_center and frappe.db.get_value("Cost Center", cost_center, "company") != company:
		cost_center = frappe.get_cached_value("Company", company, "cost_center")
	return cost_center, branch


def qc_moves_of(qc_for_doctype, qc_for_name):
	if not frappe.get_meta("Stock Entry").has_field("qc_for_doctype"):
		return []
	return frappe.get_all(
		"Stock Entry",
		filters={"qc_for_doctype": qc_for_doctype, "qc_for_name": qc_for_name, "docstatus": 1},
		pluck="name",
		order_by="creation desc",
	)


def cancel_qc_moves(qc_for_doctype, qc_for_name):
	"""Put stock moved to QC by this document back where it came from (and
	the tool's move from For Mill (EXTRA) to Finished Goods RD, MAD-255)."""
	from madhav.madhav.doctype.stock_transfer.stock_transfer import _cancel_psles_for_voucher

	for name in qc_moves_of(qc_for_doctype, qc_for_name):
		se = frappe.get_doc("Stock Entry", name)
		if se.purpose != "Material Transfer":
			continue  # a Stock Upload's Material Receipt into QC: the upload cancels it
		_cancel_psles_for_voucher(name)
		se.flags.ignore_permissions = True
		se.flags.ignore_links = True
		se.cancel()


# ----------------------------------------------------------------------
# The Sales Order's own Reserve button (team feedback 12, MAD-147 / MAD-205)
# ----------------------------------------------------------------------

def reserve_from_qc_warehouse_refusal(so_item, warehouse):
	"""Why Reserve can't send this QC line's stock to QC from ``warehouse``,
	or None: stock already in a Quality Inspection warehouse has no move to
	QC to hold it for the line (MAD-134, as for the tool)."""
	if not is_qc_warehouse(warehouse):
		return None
	return _(
		"Row #{0}: {1} has Quality Required and this stock is in {2}. A line with QC is reserved only "
		"after QC acceptance: accept the stock by Stock Transfer first, or reserve from another warehouse."
	).format(so_item.get("idx"), frappe.bold(so_item.get("item_code")), warehouse)


def send_reserve_to_qc(sales_order, picks):
	"""Send the batches Reserve picked for QC lines to Quality Inspection.

	picks: dicts with sales_order_item, item_code, batch_no, qty, pieces,
	length, section_weight, warehouse (what Reserve would have reserved).

	A Batch Wise Reservation Tool is made for them and submitted: it moves
	each batch to the line's QC warehouse and holds it there without a
	reservation (MAD-134); the Stock Transfer that accepts it reserves it,
	a rejection frees it, and cancelling the tool puts it back. Returns
	frappe._dict(tool, moves, rows) with rows = what was moved per line.
	"""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		batch_piece_limit,
		get_batch_available_qty,
		pieces_out_of_step,
	)

	tool = frappe.new_doc("Batch Wise Reservation Tool")
	tool.company = sales_order.company
	tool.posting_date = frappe.utils.today()
	tool.sales_order = sales_order.name
	tool.customer = sales_order.get("customer")
	tool.customer_po_no = sales_order.get("po_no")
	tool.sales_order_date = sales_order.get("transaction_date")
	tool.warehouse = picks[0]["warehouse"]
	for p in picks:
		p = frappe._dict(p)
		line = frappe.db.get_value(
			"Sales Order Item", p.sales_order_item, ["qty", "item_name", "assorted_length"], as_dict=True
		) or frappe._dict()
		pieces = cint(p.pieces)
		if p.batch_no and pieces:
			# Reserve rounds bars from the weight; the tool checks qty and
			# pieces agree. When they don't, the tool works the pieces out.
			free = get_batch_available_qty(p.item_code, p.warehouse, p.batch_no)
			free_pieces = batch_piece_limit(p.batch_no, free)
			# Bars worked out from a 2-decimal weight per metre can round one
			# above what the batch has free (5 of 4); never send more bars
			# than are free.
			if free_pieces and pieces > free_pieces:
				pieces = free_pieces
			if pieces_out_of_step(p.qty, pieces, free, free_pieces) is not None:
				pieces = 0
		tool.append(
			"reservation_batches",
			{
				"sales_order": sales_order.name,
				"sales_order_item": p.sales_order_item,
				"sales_order_item_qty": flt(line.qty),
				"item_code": p.item_code,
				"item_name": line.item_name,
				"batch_no": p.batch_no,
				"source_warehouse": p.warehouse,
				"reserved_qty": flt(p.qty, 3),
				"reserved_pieces": pieces,
				"length": flt(p.length),
				"section_weight": flt(p.section_weight),
				"assorted_length": line.get("assorted_length"),
				"posting_date": tool.posting_date,
			},
		)
	tool.flags.ignore_permissions = True
	tool.flags.from_reserve_button = True  # the caller says what happened
	tool.insert()
	tool.submit()
	moves = list(getattr(tool, "_qc_moves", None) or [])
	rows = frappe.db.sql(
		"""
		select sed.item_code, sed.t_warehouse as warehouse, sum(sed.qty) as qty,
			sum(ifnull(sed.pieces, 0)) as pieces, se.qc_for_detail
		from `tabStock Entry Detail` sed
		inner join `tabStock Entry` se on se.name = sed.parent
		where se.name in %(moves)s
		group by se.qc_for_detail, sed.item_code, sed.t_warehouse
		""",
		{"moves": tuple(moves) or ("",)},
		as_dict=True,
	) if moves else []
	line_of = {r.name: r.sales_order_item for r in tool.reservation_batches}
	for r in rows:
		r.sales_order_item = line_of.get(r.qc_for_detail)
	return frappe._dict(tool=tool.name, moves=moves, rows=rows, warnings=list(getattr(tool, "_reservation_warnings", None) or []))


# ----------------------------------------------------------------------
# QC holds and the decisions taken on them
# ----------------------------------------------------------------------

def decided_holds(from_voucher_type, from_voucher_no):
	"""Submitted Stock Transfers that accepted or rejected stock held in QC
	for this document's reservations or pending holds: [(stock transfer, hold)]."""
	decided = frappe.db.sql(
		"""
		select distinct st.name, sre.name
		from `tabStock Transfer Item` sti
		inner join `tabStock Transfer` st on st.name = sti.parent
		inner join `tabStock Reservation Entry` sre on sre.name = sti.source_document_name
		where st.docstatus = 1
			and sti.source_document_type = %(hold)s
			and sre.from_voucher_type = %(vt)s
			and sre.from_voucher_no = %(vn)s
		""",
		{"hold": HOLD_DOCTYPE, "vt": from_voucher_type, "vn": from_voucher_no},
	)
	moves = qc_moves_of(from_voucher_type, from_voucher_no)
	if moves:
		decided = tuple(decided) + tuple(
			frappe.db.sql(
				"""
				select distinct st.name, sti.source_document_name
				from `tabStock Transfer Item` sti
				inner join `tabStock Transfer` st on st.name = sti.parent
				where st.docstatus = 1
					and sti.source_document_type = %(move)s
					and sti.source_document_name in %(moves)s
				""",
				{"move": MOVE_DOCTYPE, "moves": tuple(moves)},
			)
		)
	return decided


def throw_if_decided(from_voucher_type, from_voucher_no):
	decided = decided_holds(from_voucher_type, from_voucher_no)
	if decided:
		frappe.throw(
			_(
				"Stock Transfer {0} has already accepted or rejected stock this {1} sent to "
				"Quality Inspection. Cancel that Stock Transfer first."
			).format(", ".join(sorted({frappe.bold(d[0]) for d in decided})), _(from_voucher_type)),
			title=_("QC already done"),
		)


def is_hold(sre):
	"""An open reservation waiting in a QC warehouse for a QC-routed source."""
	return bool(
		sre
		and sre.get("from_voucher_type") in QC_ROUTED_SOURCES
		and is_qc_warehouse(sre.get("warehouse"))
	)


def get_hold_rows(warehouse, item_name=None, from_date=None, to_date=None):
	"""Stock held in a QC warehouse for an order line, one row per hold and
	batch, for Stock Transfer Fetch Details (the source is the hold)."""
	if not is_qc_warehouse(warehouse):
		return []
	conditions = [
		"sre.docstatus = 1",
		"sre.voucher_type = 'Sales Order'",
		"sre.status in ('Reserved', 'Partially Reserved', 'Partially Delivered')",
		"sre.warehouse = %(warehouse)s",
		"sre.from_voucher_type in %(sources)s",
	]
	params = {"warehouse": warehouse, "sources": QC_ROUTED_SOURCES}
	if item_name:
		conditions.append("i.item_name like %(item_name)s")
		params["item_name"] = f"%{item_name}%"
	if from_date and to_date:
		conditions.append("date(sre.creation) between %(from_date)s and %(to_date)s")
		params.update(from_date=from_date, to_date=to_date)
	rows = frappe.db.sql(
		f"""
		select sre.name as sre, sre.item_code, i.item_name, sre.voucher_no as sales_order,
			sre.voucher_detail_no as sales_order_item, so.customer, so.customer_name, so.po_no,
			sbe.batch_no, sbe.qty, ifnull(sbe.delivered_qty, 0) as delivered_qty,
			ifnull(sbe.pieces, 0) as pieces, ifnull(sbe.length, 0) as length,
			ifnull(sbe.section_weight, 0) as section_weight
		from `tabStock Reservation Entry` sre
		inner join `tabSerial and Batch Entry` sbe
			on sbe.parent = sre.name and sbe.parenttype = 'Stock Reservation Entry'
		inner join `tabSales Order` so on so.name = sre.voucher_no
		left join `tabItem` i on i.name = sre.item_code
		where {" and ".join(conditions)}
		order by sre.creation, sbe.idx
		""",
		params,
		as_dict=True,
	)
	out = []
	for r in rows:
		open_qty = flt(flt(r.qty) - flt(r.delivered_qty), 3)
		if open_qty <= QTY_EPSILON:
			continue
		out.append(
			frappe._dict(
				batch_no=r.batch_no,
				item_code=r.item_code,
				item_name=r.item_name,
				qty=open_qty,
				pieces=open_hold_pieces(open_qty, r.qty, r.pieces),
				average_length=flt(r.length) or flt(frappe.db.get_value("Batch", r.batch_no, "average_length")),
				section_weight=flt(r.section_weight) or flt(frappe.db.get_value("Batch", r.batch_no, "section_weight")),
				reference_doctype=HOLD_DOCTYPE,
				reference_name=r.sre,
				sales_order=r.sales_order,
				sales_order_item=r.sales_order_item,
				customer=r.customer,
				customer_name=r.customer_name,
				customer_po_no=r.po_no,
				qc_hold=1,
			)
		)
	return out


def open_hold_pieces(open_qty, qty, pieces):
	if flt(qty) <= 0:
		return 0
	return cint(round(flt(pieces) * flt(open_qty) / flt(qty)))


def get_hold(sre_name, batch_no, for_update=False):
	"""Open part of one QC hold for one batch, or None."""
	from madhav.madhav.doctype.party_transfer.party_transfer import get_open_reservation

	sre = frappe.db.get_value(
		HOLD_DOCTYPE, sre_name, ["name", "warehouse", "from_voucher_type"], as_dict=True
	)
	if not is_hold(sre):
		return None
	return get_open_reservation(sre_name, batch_no, for_update=for_update)


def release_hold(sre_name, batch_no, qty, pieces):
	"""Take ``qty`` / ``pieces`` off a QC hold (cancelled when nothing is left).

	Returns the record needed to give it back if the Stock Transfer is
	cancelled."""
	from madhav.madhav.doctype.party_transfer.party_transfer import trim_reservation

	sre = frappe.get_doc(HOLD_DOCTYPE, sre_name)
	entry = next((e for e in sre.sb_entries if e.batch_no == batch_no), None)
	length = flt(entry.length) if entry else 0
	section_weight = flt(entry.section_weight) if entry else 0
	open_total = flt(sre.reserved_qty) - flt(sre.delivered_qty)
	if flt(sre.delivered_qty) <= QTY_EPSILON and abs(open_total - flt(qty)) <= QTY_EPSILON:
		sre.flags.ignore_permissions = True
		sre.flags.ignore_links = True
		sre.ignore_linked_doctypes = ["Stock Transfer", "Party Transfer", "Batch Wise Reservation Tool"]
		sre.cancel()
	else:
		trim_reservation(sre, batch_no, qty, pieces)
	return {
		"sre": sre_name,
		"batch_no": batch_no,
		"qty": flt(qty, 3),
		"pieces": cint(pieces),
		"warehouse": sre.warehouse,
		"length": length,
		"section_weight": section_weight,
	}


def restore_hold(record):
	"""Give a QC hold back what ``release_hold`` took (Stock Transfer cancel)."""
	from madhav.madhav.doctype.party_transfer.party_transfer import recreate_reservation, trim_reservation

	source = frappe.get_doc(HOLD_DOCTYPE, record["sre"])
	if source.docstatus == 1:
		trim_reservation(source, record["batch_no"], -flt(record["qty"]), -cint(record["pieces"]))
		return source.name
	return recreate_reservation(
		source,
		frappe._dict(
			transfer_qty=record["qty"],
			batch_no=record["batch_no"],
			warehouse=record["warehouse"],
			transfer_pieces=record["pieces"],
			length=record["length"],
			section_weight=record["section_weight"],
		),
	)


def accept_hold(hold_name, record, target_warehouse):
	"""Reserve accepted stock in the target warehouse for the hold's line.

	The new reservation keeps the hold's source (tool / Party Transfer), so
	planning and the PO Sheet still see it as reserved stock, not production.
	"""
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	hold = frappe.get_doc(HOLD_DOCTYPE, hold_name)
	new = frappe.copy_doc(hold)
	new.amended_from = None
	new.docstatus = 0  # a fully decided hold is cancelled; copy_doc keeps that under tests
	new.warehouse = target_warehouse
	new.status = "Draft"
	new.delivered_qty = 0
	new.reserved_qty = flt(record["qty"], 3)
	new.available_qty_to_reserve = flt(record["qty"], 3)
	new.available_qty = flt(get_available_qty_to_reserve(new.item_code, target_warehouse), 3)
	if new.reservation_based_on == "Serial and Batch":
		new.set("sb_entries", [])
		new.append(
			"sb_entries",
			{
				"batch_no": record["batch_no"],
				"qty": flt(record["qty"], 3),
				"warehouse": target_warehouse,
				"pieces": cint(record["pieces"]),
				"length": flt(record["length"]),
				"section_weight": flt(record["section_weight"]),
			},
		)
	new.flags.ignore_permissions = True
	new.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	new.insert()
	# The reservation's validate writes to its own row (db_set), so submit
	# the saved version.
	new.reload()
	new.flags.ignore_permissions = True
	new.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	new.submit()
	reserved = flt(frappe.db.get_value(HOLD_DOCTYPE, new.name, "reserved_qty"), 3)
	if reserved < flt(record["qty"], 3) - QTY_EPSILON:
		frappe.throw(
			_("Only {0} of {1} accepted from batch {2} could be reserved in {3}. Nothing was moved.").format(
				reserved, flt(record["qty"], 3), record["batch_no"], target_warehouse
			)
		)
	return new.name


def validate_delivery_not_under_inspection(doc, method=None):
	"""Delivery Note: stock of a QC line still in a QC warehouse has not been
	accepted. A note follows the reservation's warehouse, which for a QC hold
	is the QC warehouse."""
	if cint(doc.get("is_return")) or doc.docstatus == 2:
		return
	for row in doc.get("items") or []:
		if not row.get("so_detail") or not is_qc_warehouse(row.get("warehouse")):
			continue
		if line_quality_required(row.so_detail, row.get("against_sales_order")):
			frappe.throw(
				_(
					"Row #{0}: {1} in {2} is Under Inspection for {3}. Accept it by Stock Transfer to "
					"Finished Goods before delivering it."
				).format(row.idx, row.item_code, row.warehouse, row.get("against_sales_order") or ""),
				title=_("Under Inspection"),
			)


# ----------------------------------------------------------------------
# Pending holds (MAD-134): held in QC for an order line, not reserved
# ----------------------------------------------------------------------

def pending_holds(sales_order=None, sales_order_items=None, warehouse=None, batch_nos=None,
		stock_entries=None, include_closed=False):
	"""Stock the tool, a Party Transfer or a Stock Upload moved to QC for a QC order line,
	without a reservation: one row per move, with what Stock Transfers have
	accepted or rejected of it and what is still Under Inspection (open_qty,
	open_pieces). Fully decided moves only with include_closed.

	A move whose row was reserved in QC (made before MAD-134) is a QC hold
	reservation instead, and is left out here.
	"""
	if not frappe.get_meta("Stock Entry").has_field("qc_for_doctype"):
		return []
	qc_whs = qc_warehouses()
	if not qc_whs:
		return []
	so_sql = "coalesce(sbr.sales_order, pt.to_sales_order, sui.sales_order)"
	line_sql = "coalesce(sbr.sales_order_item, pt.to_sales_order_item, sui.sales_order_item)"
	# The document row the hold is for: a Stock Upload's entry names no row,
	# its batch does (one batch per upload row).
	detail_sql = "coalesce(se.qc_for_detail, sui.name)"
	conditions = []
	params = {"sources": PENDING_HOLD_SOURCES, "qc_whs": tuple(qc_whs)}
	for value, sql, key in (
		(sales_order_items, f"{line_sql} in %(lines)s", "lines"),
		(batch_nos, "sed.batch_no in %(batches)s", "batches"),
		(stock_entries, "se.name in %(moves)s", "moves"),
	):
		if value is None:
			continue
		value = tuple(v for v in value if v)
		if not value:
			return []
		conditions.append(sql)
		params[key] = value
	if sales_order:
		conditions.append(f"{so_sql} = %(so)s")
		params["so"] = sales_order
	if warehouse:
		conditions.append("sed.t_warehouse = %(wh)s")
		params["wh"] = warehouse
	tolerance = (
		"ifnull(sbr.is_tolerance, 0)"
		if frappe.db.has_column("Staged Batch Reservations Verification", "is_tolerance")
		else "0"
	)
	rows = frappe.db.sql(
		f"""
		select se.name as stock_entry, se.company, se.posting_date, se.qc_for_doctype, se.qc_for_name,
			{detail_sql} as qc_for_detail, sed.item_code, sed.batch_no, sed.t_warehouse as warehouse, sed.qty,
			ifnull(sed.pieces, 0) as pieces, ifnull(sed.average_length, 0) as length,
			ifnull(sed.section_weight, 0) as section_weight, sed.stock_uom,
			{so_sql} as sales_order, {line_sql} as sales_order_item, {tolerance} as is_tolerance
		from `tabStock Entry` se
		inner join `tabStock Entry Detail` sed on sed.parent = se.name
		left join `tabStaged Batch Reservations Verification` sbr
			on se.qc_for_doctype = 'Batch Wise Reservation Tool' and sbr.name = se.qc_for_detail
		left join `tabParty Transfer` pt
			on se.qc_for_doctype = 'Party Transfer' and pt.name = se.qc_for_name
		left join `tabStock Upload Item` sui
			on se.qc_for_doctype = 'Stock Upload' and sui.parent = se.qc_for_name
				and sui.batch_no = sed.batch_no and sui.item_code = sed.item_code
				and (ifnull(se.qc_for_detail, '') = '' or sui.name = se.qc_for_detail)
		where se.docstatus = 1
			and se.qc_for_doctype in %(sources)s
			and sed.t_warehouse in %(qc_whs)s
			and not exists (
				select 1 from `tabStock Reservation Entry` sre
				where sre.from_voucher_type = se.qc_for_doctype
					and sre.from_voucher_no = se.qc_for_name
					and sre.from_voucher_detail_no = {detail_sql}
					and sre.warehouse = sed.t_warehouse
					and sre.docstatus > 0
			)
			{"".join(" and " + c for c in conditions)}
		order by se.creation, sed.idx
		""",
		params,
		as_dict=True,
	)
	rows = [r for r in rows if r.sales_order_item]
	if not rows:
		return []

	decisions = defaultdict(list)
	for d in frappe.db.sql(
		"""
		select sti.source_document_name as stock_entry, ifnull(sti.batch, '') as batch, sti.qty, sti.pieces,
			ifnull(nullif(sti.target_warehouse, ''), st.target_warehouse) as target
		from `tabStock Transfer Item` sti
		inner join `tabStock Transfer` st on st.name = sti.parent
		where st.docstatus = 1 and sti.source_document_type = %(move)s
			and sti.source_document_name in %(moves)s
		""",
		{"move": MOVE_DOCTYPE, "moves": tuple({r.stock_entry for r in rows})},
		as_dict=True,
	):
		decisions[(d.stock_entry, d.batch)].append(d)
	rejected_whs = set(frappe.get_all("Warehouse", filters={"is_rejected_warehouse": 1}, pluck="name"))

	out = []
	for r in rows:
		r.pieces = cint(flt(r.pieces))
		r.accepted_qty = r.rejected_qty = 0.0
		r.accepted_pieces = r.rejected_pieces = 0
		for d in decisions.get((r.stock_entry, r.batch_no or ""), ()):
			if d.target in rejected_whs:
				r.rejected_qty += flt(d.qty)
				r.rejected_pieces += cint(flt(d.pieces))
			else:
				r.accepted_qty += flt(d.qty)
				r.accepted_pieces += cint(flt(d.pieces))
		r.open_qty = max(0.0, flt(flt(r.qty) - r.accepted_qty - r.rejected_qty, 3))
		r.open_pieces = max(0, r.pieces - r.accepted_pieces - r.rejected_pieces)
		if r.open_qty <= QTY_EPSILON and not include_closed:
			continue
		out.append(r)
	return out


def held_by_line(sales_order=None, sales_order_items=None):
	"""Open held qty and pieces per order line: {line: {base, tolerance, pieces}}.

	Counted for the line wherever its reservations are (the tool's limits, the
	order's 20 %, planning), so the stock can't be given twice while in QC."""
	out = {}
	for h in pending_holds(sales_order=sales_order, sales_order_items=sales_order_items):
		cur = out.setdefault(h.sales_order_item, frappe._dict(base=0.0, tolerance=0.0, pieces=0, base_pieces=0))
		if cint(h.is_tolerance):
			cur.tolerance += h.open_qty
		else:
			cur.base += h.open_qty
			cur.base_pieces += h.open_pieces
		cur.pieces += h.open_pieces
	return out


def held_qty(sales_order=None, sales_order_item=None, tolerance=None):
	"""Open held qty of an order or a line; tolerance None = both kinds."""
	if not sales_order and not sales_order_item:
		return 0.0
	lines = held_by_line(sales_order=sales_order, sales_order_items=[sales_order_item] if sales_order_item else None)
	total = 0.0
	for v in lines.values():
		if tolerance is None or not cint(tolerance):
			total += v.base
		if tolerance is None or cint(tolerance):
			total += v.tolerance
	return flt(total, 6)


def held_batch_map(warehouse, batch_nos):
	"""{batch: {qty, pieces, sales_orders}} held (not reserved) in a QC warehouse."""
	if not warehouse or not is_qc_warehouse(warehouse):
		return {}
	out = {}
	for h in pending_holds(warehouse=warehouse, batch_nos=batch_nos or []):
		cur = out.setdefault(h.batch_no, {"qty": 0.0, "pieces": 0.0, "sales_orders": set()})
		cur["qty"] += h.open_qty
		cur["pieces"] += h.open_pieces
		cur["sales_orders"].add(h.sales_order)
	return out


def is_move_hold(stock_entry):
	"""Is this Stock Entry a pending hold's move to QC (open or decided)?"""
	return bool(stock_entry) and bool(pending_holds(stock_entries=[stock_entry], include_closed=True))


def get_pending_hold(stock_entry, batch_no):
	"""The pending hold of one move and batch (decided ones too), or None."""
	return next(
		(h for h in pending_holds(stock_entries=[stock_entry], include_closed=True) if (h.batch_no or "") == (batch_no or "")),
		None,
	)


def get_pending_hold_rows(warehouse, item_name=None, from_date=None, to_date=None):
	"""Stock held in a QC warehouse for an order line, one row per move, for
	Stock Transfer Fetch Details (the source is the move to QC)."""
	if not is_qc_warehouse(warehouse):
		return []
	out = []
	for h in pending_holds(warehouse=warehouse):
		if from_date and to_date and not (str(from_date) <= str(h.posting_date) <= str(to_date)):
			continue
		name = frappe.get_cached_value("Item", h.item_code, "item_name")
		if item_name and item_name.lower() not in (name or "").lower():
			continue
		so = frappe.db.get_value("Sales Order", h.sales_order, ["customer", "customer_name", "po_no"], as_dict=True) or {}
		out.append(
			frappe._dict(
				batch_no=h.batch_no,
				item_code=h.item_code,
				item_name=name,
				qty=h.open_qty,
				pieces=h.open_pieces,
				average_length=flt(h.length) or flt(frappe.db.get_value("Batch", h.batch_no, "average_length")),
				section_weight=flt(h.section_weight) or flt(frappe.db.get_value("Batch", h.batch_no, "section_weight")),
				reference_doctype=MOVE_DOCTYPE,
				reference_name=h.stock_entry,
				sales_order=h.sales_order,
				sales_order_item=h.sales_order_item,
				customer=so.get("customer"),
				customer_name=so.get("customer_name"),
				customer_po_no=so.get("po_no"),
				qc_hold=1,
			)
		)
	return out


def accept_pending_hold(hold, qty, pieces, length, section_weight, target_warehouse):
	"""Reserve stock a Stock Transfer accepted out of a pending hold, for the
	hold's line, in the target warehouse. The reservation keeps the hold's
	source (tool / Party Transfer row), so it counts as reserved free stock,
	as before."""
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	qty = flt(qty, 3)
	line = frappe.db.get_value(
		"Sales Order Item", hold.sales_order_item, ["stock_qty", "qty", "conversion_factor"], as_dict=True
	) or frappe._dict()
	sre = frappe.new_doc(HOLD_DOCTYPE)
	sre.item_code = hold.item_code
	sre.warehouse = target_warehouse
	sre.company = hold.company
	sre.stock_uom = hold.stock_uom or frappe.get_cached_value("Item", hold.item_code, "stock_uom")
	sre.voucher_type = "Sales Order"
	sre.voucher_no = hold.sales_order
	sre.voucher_detail_no = hold.sales_order_item
	sre.voucher_qty = flt(line.stock_qty) or flt(line.qty) * (flt(line.conversion_factor) or 1)
	sre.from_voucher_type = hold.qc_for_doctype
	sre.from_voucher_no = hold.qc_for_name
	sre.from_voucher_detail_no = hold.qc_for_detail
	if frappe.db.has_column(HOLD_DOCTYPE, "custom_is_tolerance"):
		sre.custom_is_tolerance = cint(hold.is_tolerance)
	sre.reserved_qty = qty
	sre.available_qty_to_reserve = qty
	sre.available_qty = flt(get_available_qty_to_reserve(hold.item_code, target_warehouse), 3)
	if hold.batch_no:
		sre.has_batch_no = 1
		sre.has_serial_no = 0
		sre.reservation_based_on = "Serial and Batch"
		sre.use_serial_batch_fields = 1
		sre.append(
			"sb_entries",
			{
				"batch_no": hold.batch_no,
				"qty": qty,
				"warehouse": target_warehouse,
				"pieces": cint(pieces),
				"length": flt(length) or flt(hold.length),
				"section_weight": flt(section_weight) or flt(hold.section_weight),
			},
		)
	else:
		sre.reservation_based_on = "Qty"
	sre.flags.ignore_permissions = True
	sre.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	sre.insert()
	# The reservation's validate writes to its own row (db_set), so submit
	# the saved version (as accept_hold does).
	sre.reload()
	sre.flags.ignore_permissions = True
	sre.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	sre.submit()
	reserved = flt(frappe.db.get_value(HOLD_DOCTYPE, sre.name, "reserved_qty"), 3)
	if reserved < qty - QTY_EPSILON:
		frappe.throw(
			_("Only {0} of {1} accepted from batch {2} could be reserved for {3} in {4}. Nothing was moved.").format(
				reserved, qty, hold.batch_no or "-", hold.sales_order, target_warehouse
			)
		)
	return sre.name


def refuse_qc_line_from_qc_warehouse(sales_order_item, warehouse, sales_order=None, idx=None):
	"""A QC line is reserved only after QC acceptance (MAD-134). Stock already
	in a QC warehouse has no move to QC to hold it for the line, so it can't
	be given to a QC line from there."""
	if not is_qc_warehouse(warehouse) or not line_quality_required(sales_order_item, sales_order):
		return
	prefix = _("Row #{0}: ").format(idx) if idx else ""
	frappe.throw(
		prefix
		+ _(
			"{0} has QC and this stock is in {1}. A line with QC is reserved only after QC acceptance: "
			"accept the stock by Stock Transfer first, or take stock from another warehouse."
		).format(frappe.bold(sales_order or ""), warehouse),
		title=_("Under Inspection"),
	)


def _row_batches(row):
	"""(batch, qty in stock UOM) of a stock row: its Batch No, else its bundle."""
	qty = abs(flt(row.get("transfer_qty") or row.get("stock_qty") or row.get("qty")))
	if row.get("batch_no"):
		return [(row.batch_no, qty)]
	if row.get("serial_and_batch_bundle"):
		return [
			(e.batch_no, abs(flt(e.qty)))
			for e in frappe.get_all(
				"Serial and Batch Entry", filters={"parent": row.serial_and_batch_bundle}, fields=["batch_no", "qty"]
			)
			if e.batch_no
		]
	return []


def validate_held_stock_not_taken(doc, method=None):
	"""Stock Entry / Delivery Note: stock held in QC for an order line is not
	reserved (MAD-134), so ERPNext's reserved-stock check does not guard it.
	It leaves Quality Inspection only by a Stock Transfer that accepts or
	rejects it, or by cancelling the tool or Party Transfer that sent it."""
	if doc.doctype == "Stock Entry" and doc.get("stock_transfer"):
		return  # the Stock Transfer checks its own rows
	if cint(doc.get("is_return")) or doc.docstatus == 2:
		return
	need, first_idx = defaultdict(float), {}
	for row in doc.get("items") or []:
		warehouse = row.get("s_warehouse") if doc.doctype == "Stock Entry" else row.get("warehouse")
		if not warehouse or not is_qc_warehouse(warehouse):
			continue
		for batch, qty in _row_batches(row):
			key = (row.item_code, warehouse, batch)
			need[key] += qty
			first_idx.setdefault(key, row.idx)
	if not need:
		return
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_batch_available_qty,
	)

	for (item_code, warehouse, batch), qty in need.items():
		held = held_batch_map(warehouse, [batch]).get(batch)
		if not held or held["qty"] <= QTY_EPSILON:
			continue
		free = get_batch_available_qty(item_code, warehouse, batch)
		if qty > flt(free) + QTY_EPSILON:
			frappe.throw(
				_(
					"Row #{0}: {1} of batch {2} in {3} is Under Inspection for {4} and is not reserved yet. "
					"It leaves Quality Inspection only by a Stock Transfer that accepts or rejects it."
				).format(
					first_idx[(item_code, warehouse, batch)], flt(held["qty"], 3), frappe.bold(batch), warehouse,
					", ".join(sorted(held["sales_orders"])),
				),
				title=_("Under Inspection"),
			)
