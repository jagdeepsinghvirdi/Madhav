"""MAD-228: stock moves between Madhav's own places of business under one GSTIN.

Until now a move from Unit 3 to its godowns (Godown-4 Harbanspura, Godown-5
Talwara Road, all on GSTIN 03AACCM7698B2ZH) was a "transfer challan" Delivery
Note at the sender (to the own-unit customer, booked to Cost of Goods Sold)
plus a Material Receipt at the receiver (booked back as a Stock Adjustment
gain). Under one GSTIN this is not a supply: it is one Material Transfer
(Stock Entry) with a delivery challan to travel with the steel. This module
makes that route safe; the TRF Delivery Note flow is left as it is.

* **Place of business of a warehouse**: the Address linked to the warehouse,
  or to the nearest warehouse group above it (patch
  ``mad228_link_warehouse_addresses`` links Unit 3, Godown-4, Godown-5,
  Unit 1 and Rolling Division; ``mad228_link_unit_2_address`` links Unit 2).
  Its GSTIN is the warehouse's GSTIN. A warehouse with no such address
  (Quality Inspection, For Mill, ...) has no known GSTIN and nothing here
  applies to it.
* **Addresses on the entry** (before_validate): source / target warehouse
  address (ERPNext's own fields, used by the challan print), and, when the
  stock leaves one place for another, India Compliance's Bill From / Bill To,
  so its e-Waybill can be made from the entry as it is made from the TRF
  notes today. Values a user typed are kept.
* **Different GSTINs are refused** (before_submit): between two GSTINs the
  move is a supply and needs the Delivery Note and invoice. Finance Head may
  go ahead, as with the app's other guards. One exception: Unit 2 <-> Unit 3,
  on one site (``SAME_SITE_GROUPS``), move like godowns: allowed, reservations
  move, no Bill From / Bill To (no e-Waybill).
* **Reservations move with the stock**: a Material Transfer that takes
  reserved steel of a Sales Order line (more than the batch's free stock)
  carries that reservation to the target warehouse, so the order can still
  deliver it from there. Free stock goes first; then the reservation. A
  reservation moved whole keeps its name (only its warehouse changes); a part
  is split off into a copy with the same order line and source. Cancelling
  the transfer puts every reservation back where it was; it is refused once a
  Delivery Note has delivered from the moved reservation.

  Before this, with negative stock allowed on the site, ERPNext let a
  Material Transfer take a reserved batch and left the reservation behind in
  the old warehouse, pointing at stock that had gone (checked on the 16 Dec
  copy).

  Only between warehouses of known places under the same GSTIN; never out of
  or into a Quality Inspection or rejected warehouse (QC has its own route:
  ``qc_line``), never for entries made by a Stock Transfer, a Work Order or a
  move to QC.
"""

import json
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

OVERRIDE_ROLE = "Finance Head"
LOG_PREFIX = "MADHAV_SE_MOVED_SRE::"
QTY_EPSILON = 0.0005
PURPOSE = "Material Transfer"
OPEN_STATUSES = ("Reserved", "Partially Reserved", "Partially Delivered")


# ----------------------------------------------------------------------
# Place of business and GSTIN of a warehouse
# ----------------------------------------------------------------------


def warehouse_address(warehouse):
	"""The Address linked to the warehouse or its nearest group, else None."""
	if not warehouse:
		return None
	bounds = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"], as_dict=True)
	if not bounds:
		return None
	rows = frappe.db.sql(
		"""
		select a.name
		from `tabWarehouse` w
		inner join `tabDynamic Link` dl
			on dl.link_name = w.name and dl.link_doctype = 'Warehouse' and dl.parenttype = 'Address'
		inner join `tabAddress` a on a.name = dl.parent and ifnull(a.disabled, 0) = 0
		where w.lft <= %(lft)s and w.rgt >= %(rgt)s
		order by w.lft desc, ifnull(a.is_primary_address, 0) desc, a.name
		limit 1
		""",
		{"lft": bounds.lft, "rgt": bounds.rgt},
	)
	return rows[0][0] if rows else None


def place_of(warehouse):
	"""frappe._dict(address, gstin) of the warehouse's place of business, or None."""
	address = warehouse_address(warehouse)
	if not address:
		return None
	return frappe._dict(address=address, gstin=(frappe.db.get_value("Address", address, "gstin") or "").strip())


def same_gstin_places(source, target):
	"""Both places, when both warehouses have a known GSTIN and it is the same."""
	a, b = place_of(source), place_of(target)
	if a and b and a.gstin and a.gstin == b.gstin:
		return a, b
	return None


# Places on one site under two GSTINs, between which stock moves like between
# godowns (Harsh, 18 Dec: "allow a material transfer between them ... just like
# different godowns"). Unit 2 (03AACCM7698B1ZI) and Unit 3 (03AACCM7698B2ZH)
# are at the same location; the team: no vehicle, "from GST point of view
# movement of goods not exists". Only the places of these warehouse groups
# (Unit 3's own address, not its godowns at other addresses).
SAME_SITE_GROUPS = (("Unit 2 - MUPL", "Unit 3 - MUPL"),)


def same_site(a, b):
	"""True when places a and b are a SAME_SITE_GROUPS pair."""
	if not (a and b) or a.address == b.address:
		return False
	pair = {a.address, b.address}
	return any(pair == {warehouse_address(g1), warehouse_address(g2)} for g1, g2 in SAME_SITE_GROUPS)


def own_places(source, target):
	"""Both places when the move keeps the stock with Madhav: the same GSTIN,
	or a same-site pair (Unit 2 <-> Unit 3)."""
	places = same_gstin_places(source, target)
	if places:
		return places
	a, b = place_of(source), place_of(target)
	if same_site(a, b):
		return a, b
	return None


def is_own_transfer(doc):
	return doc.get("purpose") == PURPOSE and not cint(doc.get("is_return"))


def _only(values):
	values = {v for v in values if v}
	return values.pop() if len(values) == 1 else None


def entry_warehouses(doc):
	"""(source, target) of the entry: the header's, else the one used by all rows."""
	items = doc.get("items") or []
	source = doc.get("from_warehouse") or _only(r.get("s_warehouse") for r in items)
	target = doc.get("to_warehouse") or _only(r.get("t_warehouse") for r in items)
	return source, target


# ----------------------------------------------------------------------
# before_validate: addresses for the challan and the e-Waybill
# ----------------------------------------------------------------------


def set_transfer_addresses(doc, method=None):
	if not is_own_transfer(doc) or cint(doc.docstatus) == 2:
		return
	source, target = entry_warehouses(doc)
	places = own_places(source, target) if source and target else None
	if not places:
		return
	src, tgt = places
	from frappe.contacts.doctype.address.address import get_address_display

	for field, display, address in (
		("source_warehouse_address", "source_address_display", src.address),
		("target_warehouse_address", "target_address_display", tgt.address),
	):
		if doc.meta.has_field(field) and not doc.get(field):
			doc.set(field, address)
			if doc.meta.has_field(display):
				doc.set(display, get_address_display(address))

	# The stock leaves one place for another: India Compliance's e-Waybill
	# needs Bill From / Bill To (both carry the same GSTIN). Not on one site
	# (Unit 2 <-> Unit 3): no vehicle, no e-Waybill.
	if src.address == tgt.address or same_site(src, tgt):
		return
	# Set after Frappe has fetched linked values, so the fields India
	# Compliance fetches from the address are filled here too.
	for prefix, place in (("bill_from", src), ("bill_to", tgt)):
		if not doc.meta.has_field(prefix + "_address") or doc.get(prefix + "_address"):
			continue
		doc.set(prefix + "_address", place.address)
		doc.set(prefix + "_gstin", place.gstin)
		doc.set(prefix + "_gst_category", frappe.db.get_value("Address", place.address, "gst_category"))
	set_place_of_supply(doc)


def set_place_of_supply(doc):
	"""MAD-228 (team feedback 17): the e-Waybill reads Place of Supply.

	India Compliance fills it on save only while its GST API is switched on;
	an entry saved with the API off had none, and its e-Waybill failed
	("'NoneType' object has no attribute 'split'"). Filled here the way India
	Compliance does it for a Stock Entry: the state of Bill To's GSTIN
	("03-Punjab"). A value already there is kept."""
	if not doc.meta.has_field("place_of_supply") or doc.get("place_of_supply"):
		return
	if not (doc.get("bill_to_gstin") or doc.get("bill_from_gstin")):
		return
	from india_compliance.gst_india.utils import get_place_of_supply

	place = get_place_of_supply(doc, "Stock Entry")
	if place:
		doc.place_of_supply = place


# ----------------------------------------------------------------------
# before_submit: not between two GSTINs
# ----------------------------------------------------------------------


def cross_gstin_rows(doc):
	out = []
	for row in doc.get("items") or []:
		s, t = row.get("s_warehouse"), row.get("t_warehouse")
		if not s or not t:
			continue
		a, b = place_of(s), place_of(t)
		if a and b and a.gstin and b.gstin and a.gstin != b.gstin and not same_site(a, b):
			out.append((row, a, b))
	return out


def refuse_cross_gstin_transfer(doc, method=None):
	if not is_own_transfer(doc):
		return
	rows = cross_gstin_rows(doc)
	if not rows:
		return
	listed = "".join(
		"<li>{0}</li>".format(
			_("Row {0}: {1} from {2} (GSTIN {3}) to {4} (GSTIN {5})").format(
				row.idx, frappe.bold(row.item_code), row.s_warehouse, a.gstin, row.t_warehouse, b.gstin
			)
		)
		for row, a, b in rows
	)
	message = _(
		"A Material Transfer moves stock within one GST registration. These rows go to another GSTIN:"
		"<ul>{0}</ul>Between two GSTINs the move is a supply: make the transfer challan "
		"(Delivery Note) and invoice as before."
	).format(listed)
	if OVERRIDE_ROLE in frappe.get_roles():
		frappe.msgprint(
			message + "<br><br>" + _("You have {0}, so this transfer is allowed.").format(OVERRIDE_ROLE),
			title=_("Different GSTIN"),
			indicator="orange",
		)
		return
	frappe.throw(
		message + "<br><br>" + _("Only {0} can submit this transfer.").format(OVERRIDE_ROLE),
		title=_("Different GSTIN"),
	)


# ----------------------------------------------------------------------
# Reservations move with the stock
# ----------------------------------------------------------------------


def _is_qc_or_rejected(warehouse):
	from madhav.madhav.utils.qc_line import is_qc_warehouse, is_rejected_warehouse

	return is_qc_warehouse(warehouse) or is_rejected_warehouse(warehouse)


def reservation_rows(doc):
	"""Rows whose reserved stock follows them: own places, same GSTIN, no QC."""
	if not is_own_transfer(doc):
		return []
	if doc.get("stock_transfer") or doc.get("qc_for_doctype") or doc.get("work_order"):
		return []
	out = []
	for row in doc.get("items") or []:
		s, t = row.get("s_warehouse"), row.get("t_warehouse")
		if not s or not t or s == t or not row.get("item_code"):
			continue
		if _is_qc_or_rejected(s) or _is_qc_or_rejected(t):
			continue
		if own_places(s, t):
			out.append(row)
	return out


def _open_entry(sre_name, batch_no):
	return frappe.db.sql(
		"""select name, qty, ifnull(delivered_qty, 0) as delivered_qty, ifnull(pieces, 0) as pieces,
			ifnull(length, 0) as length, ifnull(section_weight, 0) as section_weight
		from `tabSerial and Batch Entry`
		where parent = %s and parenttype = 'Stock Reservation Entry' and batch_no = %s
		for update""",
		(sre_name, batch_no),
		as_dict=True,
	)


def release_reservations_for_transfer(doc, method=None):
	"""before_submit: take off the source warehouse what the move carries away."""
	from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
		get_batch_available_qty,
	)
	from madhav.madhav.utils.repack_batches import _row_batch_takes, batch_reservations

	rows = reservation_rows(doc)
	doc._madhav_moved_reservations = []
	if not rows:
		return

	need, first_row = defaultdict(float), {}
	for row in rows:
		for batch_no, qty in _row_batch_takes(row):
			if not batch_no:
				continue
			key = (row.item_code, row.s_warehouse, batch_no, row.t_warehouse)
			need[key] += flt(qty)
			first_row.setdefault(key, row)

	free_left, log = {}, []
	for key, qty in need.items():
		item_code, source, batch_no, target = key
		stock_key = (item_code, source, batch_no)
		if stock_key not in free_left:
			free_left[stock_key] = max(0.0, flt(get_batch_available_qty(item_code, source, batch_no)))
		from_free = min(free_left[stock_key], qty)
		free_left[stock_key] -= from_free
		take = flt(qty - from_free, 3)
		if take <= QTY_EPSILON:
			continue
		holders = [h for h in batch_reservations(item_code, source, batch_no) if flt(h.qty) > QTY_EPSILON]
		if not holders:
			continue
		row = first_row[key]
		open_total = sum(flt(h.qty) for h in holders)
		if len(holders) > 1 and take < open_total - QTY_EPSILON:
			frappe.throw(
				_(
					"Row #{0}: batch {1} in {2} is reserved for more than one order ({3}). This transfer "
					"moves {4} of it beyond its free stock, and it is not clear whose. Move all of it, or "
					"unreserve it for one of the orders first."
				).format(
					row.idx, frappe.bold(batch_no), source,
					", ".join("{0} ({1})".format(h.sales_order, flt(h.qty, 3)) for h in holders),
					flt(take, 3),
				),
				title=_("Reserved Stock"),
			)
		for h in holders:
			if take <= QTY_EPSILON:
				break
			part = flt(min(flt(h.qty), take), 3)
			take = flt(take - part, 3)
			log.append(_detach(h.sre, batch_no, part, source, target, row))

	doc._madhav_moved_reservations = log


def _detach(sre_name, batch_no, qty, source, target, row):
	from madhav.madhav.doctype.party_transfer.party_transfer import proportional_pieces, trim_reservation

	sre = frappe.get_doc("Stock Reservation Entry", sre_name)
	header = frappe.db.sql(
		"select reserved_qty, delivered_qty from `tabStock Reservation Entry` where name = %s for update",
		sre_name,
		as_dict=True,
	)[0]
	entry = _open_entry(sre_name, batch_no)[0]
	entry_open = flt(flt(entry.qty) - flt(entry.delivered_qty), 3)
	open_pieces = proportional_pieces(entry_open, entry.qty, entry.pieces)
	pieces = proportional_pieces(qty, entry_open, open_pieces)
	length = flt(entry.length) or flt(frappe.db.get_value("Batch", batch_no, "average_length"))
	section_weight = flt(entry.section_weight) or flt(frappe.db.get_value("Batch", batch_no, "section_weight"))
	whole = (
		len(sre.sb_entries) == 1
		and flt(header.delivered_qty) <= QTY_EPSILON
		and abs(flt(header.reserved_qty) - qty) <= QTY_EPSILON
	)
	record = {
		"sre": sre_name, "batch_no": batch_no, "qty": flt(qty, 3), "pieces": cint(pieces),
		"length": length, "section_weight": section_weight, "from": source, "to": target,
		"item_code": sre.item_code, "sales_order": sre.voucher_no, "row": row.name,
	}
	if whole:
		# The whole reservation moves: same document, new warehouse. Links to
		# it (tool, Party Transfer, Finish Work Order) stay valid.
		_set_reservation_warehouse(sre_name, target)
		record["mode"] = "move"
	else:
		trim_reservation(sre, batch_no, qty, pieces)
		record["mode"] = "split"
	return record


def _set_reservation_warehouse(sre_name, warehouse):
	old_warehouse, item_code = frappe.db.get_value("Stock Reservation Entry", sre_name, ["warehouse", "item_code"])
	frappe.db.set_value("Stock Reservation Entry", sre_name, "warehouse", warehouse, update_modified=False)
	frappe.db.sql(
		"""update `tabSerial and Batch Entry` set warehouse = %s
		where parent = %s and parenttype = 'Stock Reservation Entry'""",
		(warehouse, sre_name),
	)
	# The warehouse it leaves no longer holds the reservation: recount its Bin now, before the
	# stock posts, or ERPNext's reserved-stock check (negative stock is off on live) refuses the
	# move with "Reserved Stock: … needed" (team / Harsh, 19 Dec).
	if old_warehouse and old_warehouse != warehouse:
		_refresh_bin(item_code, old_warehouse)


def _refresh_bin(item_code, warehouse):
	from erpnext.stock.utils import get_or_make_bin

	frappe.get_doc("Bin", get_or_make_bin(item_code, warehouse)).update_reserved_stock()


def reserve_moved_stock(doc, method=None):
	"""on_submit, after the stock is in the target: the split-off parts are
	reserved there; bins of both warehouses are recounted."""
	log = getattr(doc, "_madhav_moved_reservations", None) or []
	if not log:
		return
	for record in log:
		if record["mode"] == "split":
			record["new_sre"] = _create_split_reservation(record)
		_refresh_bin(record["item_code"], record["from"])
		_refresh_bin(record["item_code"], record["to"])
	_write_log(doc, log)
	for name in {r.get("new_sre") or r["sre"] for r in log}:
		frappe.get_doc("Stock Reservation Entry", name).update_reserved_qty_in_voucher()
	for record in log:
		_comment(
			record["sre"],
			_("{0} of batch {1} moved with the stock from {2} to {3} by Stock Entry {4}{5}.").format(
				record["qty"], record["batch_no"], record["from"], record["to"], doc.name,
				(" " + _("as reservation {0}").format(record["new_sre"])) if record.get("new_sre") else "",
			),
		)
	listed = "".join(
		"<li>{0}</li>".format(
			_("{0}: {1} of batch {2} now reserved in {3}").format(
				r["sales_order"], r["qty"], r["batch_no"], r["to"]
			)
		)
		for r in log
	)
	frappe.msgprint(
		_("Reserved stock moved with its reservation:<ul>{0}</ul>").format(listed),
		title=_("Reservations moved"),
		indicator="green",
	)


def _create_split_reservation(record):
	source = frappe.get_doc("Stock Reservation Entry", record["sre"])
	new = frappe.copy_doc(source)
	new.amended_from = None
	new.docstatus = 0
	new.status = "Draft"
	new.warehouse = record["to"]
	new.delivered_qty = 0
	new.reserved_qty = flt(record["qty"], 3)
	new.available_qty_to_reserve = flt(record["qty"], 3)
	new.set("sb_entries", [])
	new.append(
		"sb_entries",
		{
			"batch_no": record["batch_no"],
			"qty": flt(record["qty"], 3),
			"warehouse": record["to"],
			"pieces": cint(record["pieces"]),
			"length": flt(record["length"]),
			"section_weight": flt(record["section_weight"]),
		},
	)
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	new.available_qty = flt(get_available_qty_to_reserve(new.item_code, new.warehouse), 3)
	# The batch is the one that moved; ERPNext / Madhav must not pick another.
	new.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
	# The order line's total does not change (the same quantity left the
	# source reservation in before_submit), so its 20 % is not checked again.
	new.validate_with_allowed_qty = lambda *args, **kwargs: None
	new.flags.ignore_permissions = True
	new.insert()
	new.submit()
	return new.name


# ----------------------------------------------------------------------
# Cancel: every reservation goes back
# ----------------------------------------------------------------------


def _log_comment(doc):
	return frappe.db.get_value(
		"Comment",
		{
			"reference_doctype": doc.doctype, "reference_name": doc.name,
			"content": ["like", LOG_PREFIX + "%"],
		},
		["name", "content"],
		as_dict=True,
	)


def _write_log(doc, log):
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": doc.doctype,
			"reference_name": doc.name,
			"content": LOG_PREFIX + json.dumps(log, default=str),
		}
	).insert(ignore_permissions=True)


def read_log(doc):
	c = _log_comment(doc)
	if not c:
		return []
	try:
		return json.loads(c.content[len(LOG_PREFIX):])
	except Exception:
		return []


def _delivered(sre_name):
	return flt(frappe.db.get_value("Stock Reservation Entry", sre_name, "delivered_qty"))


def take_back_moved_reservations(doc, method=None):
	"""before_cancel: the moved reservations leave the target warehouse first."""
	if not is_own_transfer(doc):
		return
	log = read_log(doc)
	if not log:
		return
	for record in log:
		name = record.get("new_sre") or record["sre"]
		if cint(frappe.db.get_value("Stock Reservation Entry", name, "docstatus")) != 1:
			continue
		if _delivered(name) > QTY_EPSILON:
			frappe.throw(
				_(
					"{0} has already delivered part of the stock this transfer moved to {1} "
					"(reservation {2}). Cancel that Delivery Note first."
				).format(record["sales_order"], record["to"], name),
				title=_("Already delivered"),
			)
	doc._madhav_taken_back = []
	for record in log:
		name = record.get("new_sre") or record["sre"]
		if cint(frappe.db.get_value("Stock Reservation Entry", name, "docstatus")) != 1:
			record["skipped"] = 1
			continue
		if frappe.db.get_value("Stock Reservation Entry", name, "warehouse") != record["to"]:
			record["skipped"] = 1  # moved on since by another transfer; leave it where it is
			continue
		if record["mode"] == "move":
			_set_reservation_warehouse(name, record["from"])
		else:
			sre = frappe.get_doc("Stock Reservation Entry", name)
			sre.flags.ignore_permissions = True
			sre.flags.ignore_links = True
			sre.cancel()
	doc._madhav_taken_back = log


def restore_reservations_after_transfer_cancel(doc, method=None):
	"""on_cancel, with the stock back in the source: the split-off parts go
	back to the reservation they came from."""
	from madhav.madhav.doctype.party_transfer.party_transfer import recreate_reservation, trim_reservation

	log = getattr(doc, "_madhav_taken_back", None)
	if log is None:
		log = read_log(doc) if is_own_transfer(doc) else []
	if not log:
		return
	skipped = []
	for record in reversed(log):
		if record.get("skipped"):
			skipped.append(record)
			continue
		if record["mode"] == "split":
			source = frappe.get_doc("Stock Reservation Entry", record["sre"])
			if source.docstatus == 1:
				trim_reservation(source, record["batch_no"], -flt(record["qty"]), -cint(record["pieces"]))
			else:
				recreate_reservation(
					source,
					frappe._dict(
						transfer_qty=record["qty"], batch_no=record["batch_no"], warehouse=record["from"],
						transfer_pieces=record["pieces"], length=record["length"],
						section_weight=record["section_weight"],
					),
				)
		_refresh_bin(record["item_code"], record["from"])
		_refresh_bin(record["item_code"], record["to"])
		frappe.get_doc("Stock Reservation Entry", record["sre"]).update_reserved_qty_in_voucher()
		_comment(
			record["sre"],
			_("{0} of batch {1} back in {2}: Stock Entry {3} cancelled.").format(
				record["qty"], record["batch_no"], record["from"], doc.name
			),
		)
	if skipped:
		frappe.msgprint(
			_("These reservations were cancelled or moved on after the transfer and were left as they are: {0}").format(
				", ".join(r.get("new_sre") or r["sre"] for r in skipped)
			),
			indicator="orange",
		)


def _comment(sre_name, text):
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": "Stock Reservation Entry",
			"reference_name": sre_name,
			"content": text,
		}
	).insert(ignore_permissions=True)
