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

MAD-147 (9 Dec 2026): a Stock Upload row reserved on a QC line follows the
same rule (it comes in, then moves to QC and is held there). The Sales
Order's own Reserve button is refused on a QC line and points to the tool
(``reserve_button_refusal``): ERPNext's reservation has no document of its
own that could undo a move to QC.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

# Documents whose reservations on a QC line go through the QC warehouse.
QC_ROUTED_SOURCES = ("Batch Wise Reservation Tool", "Party Transfer", "Stock Upload")

HOLD_DOCTYPE = "Stock Reservation Entry"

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
	se.remarks = _("To Quality Inspection for {0} {1}").format(qc_for_doctype, qc_for_name)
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
	"""Put stock moved to QC by this document back where it came from."""
	from madhav.madhav.doctype.stock_transfer.stock_transfer import _cancel_psles_for_voucher

	for name in qc_moves_of(qc_for_doctype, qc_for_name):
		se = frappe.get_doc("Stock Entry", name)
		_cancel_psles_for_voucher(name)
		se.flags.ignore_permissions = True
		se.flags.ignore_links = True
		se.cancel()


# ----------------------------------------------------------------------
# The Sales Order's own Reserve button (MAD-147)
# ----------------------------------------------------------------------

def reserve_button_refusal(so_item):
	"""Why the order's Reserve button may not reserve this line, or None.

	A QC line's reservations go to Quality Inspection first. ERPNext's
	Reserve makes Stock Reservation Entries with no document of their own:
	nothing could undo the move to QC when the reservation is taken back
	(Unreserve cancels the reservation only), or refuse that once a Stock
	Transfer has accepted the stock. So the line is reserved with the Batch
	Wise Reservation Tool (or a Stock Upload / Party Transfer), which do.
	"""
	if not line_quality_required(so_item.get("name"), so_item.get("parent")):
		return None
	return _(
		"Row #{0}: {1} has Quality Required. Its stock goes to Quality Inspection before it is reserved, "
		"which Reserve cannot do. Reserve it with the Batch Wise Reservation Tool."
	).format(so_item.get("idx"), frappe.bold(so_item.get("item_code")))


# ----------------------------------------------------------------------
# QC holds and the decisions taken on them
# ----------------------------------------------------------------------

def decided_holds(from_voucher_type, from_voucher_no):
	"""Submitted Stock Transfers that accepted or rejected stock held in QC
	for this document's reservations: [(stock transfer, hold)]."""
	return frappe.db.sql(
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
