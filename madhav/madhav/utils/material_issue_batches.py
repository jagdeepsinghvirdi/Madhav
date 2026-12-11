"""Material Issue from For Mill: batches picked by themselves (team feedback 12, MAD-050).

The team (10 Dec 2026): "Such reservations should be released and transferred
to for mill and afterwards will be issued via material issue voucher but in
material issue voucher if batches are selected automatically then it will make
the task easy."

On Save of a Material Issue, a row taken from For Mill (EXTRA) with an item and
a Pieces or Qty but no Batch No gets the oldest free batches of that item there
(Batch production date, then creation), as the Repack's Suggest Batches does.
When one batch is not enough the row splits: the next rows, right after it,
take the next batches. Pieces given: that many bars; else the Qty (t), with
whole bars per batch. Only free stock is taken, never a reserved batch.

A row that already has a batch (typed, or filled on an earlier Save and then
changed) is left as it is. If the free stock is short, Save says how much more
is needed and nothing is saved.

Other warehouses and other entry types are not touched: only For Mill holds the
released steel the team issues out this way.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

QTY_EPSILON = 0.0005

# Fields a split row does not copy from the row it came from.
_NOT_COPIED = {
	"name", "idx", "batch_no", "serial_no", "serial_and_batch_bundle", "qty", "transfer_qty",
	"pieces", "average_length", "section_weight", "actual_qty", "creation", "modified",
	"owner", "modified_by", "docstatus", "parent", "parentfield", "parenttype", "doctype",
	"__islocal", "__unsaved",
}


def _is_material_issue(doc):
	return doc.get("purpose") == "Material Issue" or doc.get("stock_entry_type") == "Material Issue"


def _for_mill(company):
	from madhav.madhav.utils.close_sales_order import for_mill_warehouse

	return for_mill_warehouse(company) if company else None


def _wants_batches(row, warehouse):
	if row.get("batch_no") or row.get("serial_and_batch_bundle") or not row.get("item_code"):
		return False
	if (row.get("s_warehouse") or "") != warehouse:
		return False
	if cint(row.get("pieces")) <= 0 and flt(row.get("qty")) <= QTY_EPSILON:
		return False
	return bool(frappe.get_cached_value("Item", row.item_code, "has_batch_no"))


def _free_pool(item_code, warehouse, taken):
	"""Free batches of the item, oldest first, less what this entry already takes."""
	from madhav.madhav.utils.repack_batches import get_repack_batch_options

	pool = []
	for d in get_repack_batch_options(item_code, warehouse):
		used_qty, used_pieces = taken.get((item_code, d.batch_no), (0.0, 0))
		qty = flt(flt(d.free_qty) - used_qty, 3)
		if qty <= QTY_EPSILON:
			continue
		pieces = max(0, cint(d.free_pieces) - cint(used_pieces))
		pool.append(frappe._dict(
			batch_no=d.batch_no, warehouse=warehouse, qty=qty, pieces=pieces,
			length=d.length, section_weight=d.section_weight,
			batch_date=d.batch_date, creation=d.creation,
		))
	return pool


def fill_material_issue_batches(doc, method=None):
	"""Stock Entry before_validate: fill the For Mill rows of a Material Issue."""
	from madhav.madhav.utils.reserved_length_groups import allocate_pieces_fifo, allocate_qty_fifo

	if doc.docstatus != 0 or not _is_material_issue(doc):
		return
	warehouse = _for_mill(doc.get("company"))
	if not warehouse:
		return
	rows = [r for r in doc.get("items") or [] if _wants_batches(r, warehouse)]
	if not rows:
		return

	# Batches rows already hold (typed by hand or filled before) are not free for the others.
	taken = {}
	for r in doc.get("items") or []:
		if r.get("batch_no") and (r.get("s_warehouse") or "") == warehouse:
			key = (r.item_code, r.batch_no)
			qty, pieces = taken.get(key, (0.0, 0))
			taken[key] = (qty + flt(r.qty) * (flt(r.conversion_factor) or 1), pieces + cint(r.pieces))

	errors = []
	inserts = []
	for row in rows:
		by_pieces = cint(row.pieces) > 0
		pool = _free_pool(row.item_code, warehouse, taken)
		if by_pieces:
			parts, short = allocate_pieces_fifo(pool, cint(row.pieces))
		else:
			parts, short = allocate_qty_fifo(pool, flt(row.qty) * (flt(row.conversion_factor) or 1))
		if short:
			got = sum(cint(p["take_pieces"]) for p in parts) if by_pieces else flt(
				sum(flt(p["take_qty"]) for p in parts), 3
			)
			unit = _("pcs") if by_pieces else _("t")
			errors.append(
				_("Row #{0}: only {1} {2} of {3} is free in {4}; {5} {2} more is needed. "
				  "The rest is reserved: release it first, or lower the row.").format(
					row.idx, got, unit, frappe.bold(row.item_code), frappe.bold(warehouse),
					cint(short) if by_pieces else flt(short, 3),
				)
			)
			continue
		base = {k: v for k, v in row.as_dict().items() if k not in _NOT_COPIED}
		for i, part in enumerate(parts):
			target = row if i == 0 else frappe._dict(base)
			conversion = flt(row.conversion_factor) or 1
			target.batch_no = part["batch_no"]
			target.use_serial_batch_fields = 1
			target.qty = flt(flt(part["take_qty"]) / conversion, 3)
			target.transfer_qty = flt(part["take_qty"], 3)
			target.pieces = cint(part["take_pieces"])
			target.average_length = flt(part["length"])
			target.section_weight = flt(part["section_weight"])
			key = (row.item_code, part["batch_no"])
			qty, pieces = taken.get(key, (0.0, 0))
			taken[key] = (qty + flt(part["take_qty"]), pieces + cint(part["take_pieces"]))
			if i:
				inserts.append((row, target))

	if errors:
		frappe.throw("<br>".join(errors), title=_("Free Stock in For Mill"))

	for after, values in reversed(inserts):
		child = doc.append("items", dict(values))
		# Keep the split rows right after the row they came from.
		doc.items.remove(child)
		doc.items.insert(doc.items.index(after) + 1, child)
	if inserts:
		for i, r in enumerate(doc.items, 1):
			r.idx = i
