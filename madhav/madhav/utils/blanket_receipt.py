"""Purchase Receipt against Blanket Orders: ingot rate + processing charge (MAD-247, team,
22 Dec 2026).

"The ingot rate will be specified in the Blanket PO, and processing charges must be added at the
time of Purchase Receipt." "Further option should be provided to fetch multiple blanket orders in a
purchase receipt."

* Purchase Receipt > Get Items From > Blanket Order lists the supplier's open Blanket Order lines
  with rate and balance (``open_lines``). Several are ticked; every receipt row without a Purchase
  Order gets one of them (proposed by size, order date and balance; the user can change it), and
  the dialog shows ingot rate + charge = rate before anything is applied (``preview``, ``apply``).
* The row keeps its Blanket Order line, the two parts of the rate and a sentence saying how the rate
  was made. On Save the rate is made again only when something it depends on has changed (item,
  line, charge, unit); a rate typed by hand is kept and the row says so (``set_rates``).
* The charge is the one valid on the day the Blanket Order was made, not on the receipt's date: a
  changed charge applies only to Blanket Orders made on or after its Valid From (team feedback 23,
  24 Dec 2026; ``charge_date``).
* No charge found: the rate is left as it is, the row and a message say why.
* Rows from a Purchase Order, returns and rows without a Blanket Order are never touched.
* The Blanket Order counts these receipts as ordered (``received_without_order``, used by
  ``BlanketOrder.update_ordered_qty``): there is no Purchase Order to count, and every limit and
  balance ERPNext and Madhav already have reads Ordered Qty. It is counted again from the submitted
  receipts on Submit and Cancel; a return gives its qty back.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money, getdate

from madhav.madhav.utils.blanket_order import (
	STATUS_FIELD,
	STOPPED_STATUSES,
	has_status_field,
	open_filter,
)
from madhav.madhav.utils.trading_charge import find_charge, fits_order_line, read_item

ORDER = "madhav_blanket_order"
LINE = "madhav_blanket_order_item"
INGOT = "madhav_ingot_rate"
CHARGE = "madhav_processing_charge"
NOTE = "madhav_rate_note"
BASIS = "madhav_rate_basis"
FIELDS = (ORDER, LINE, INGOT, CHARGE, NOTE, BASIS)

CHARGE_UOM = "Tonne"
QTY_EPSILON = 0.0005


def money(value):
	return fmt_money(flt(value), precision=2)


def has_fields():
	return frappe.get_meta("Purchase Receipt Item").has_field(ORDER)


def from_purchase_order(row):
	return bool(row.get("purchase_order") or row.get("purchase_order_item"))


def row_stock_qty(row):
	return flt(row.get("qty")) * (flt(row.get("conversion_factor")) or 1)


# ----------------------------------------------------------------------
# Blanket Order lines
# ----------------------------------------------------------------------

def draft_qty(lines, exclude=None):
	"""{Blanket Order Item: stock qty on draft receipts other than ``exclude``}."""
	if not lines or not has_fields():
		return {}
	return dict(
		frappe.db.sql(
			f"""select pri.{LINE}, sum(pri.qty * ifnull(nullif(pri.conversion_factor, 0), 1))
			from `tabPurchase Receipt Item` pri
			join `tabPurchase Receipt` pr on pr.name = pri.parent
			where pri.{LINE} in %(lines)s and pr.docstatus = 0 and pr.is_return = 0 and pr.name != %(exclude)s
			group by pri.{LINE}""",
			{"lines": tuple(lines), "exclude": exclude or ""},
		)
	)


@frappe.whitelist()
def open_lines(supplier, company, posting_date=None, exclude_receipt=None, keep=None):
	"""Lines of the supplier's submitted Blanket Orders that are not On Hold / Closed and have a
	balance (or no qty limit). ``keep``: lines the receipt already uses, shown whatever their balance."""
	frappe.has_permission("Blanket Order", "read", throw=True)
	if not supplier:
		frappe.throw(_("Choose the Supplier first."))
	keep = set(frappe.parse_json(keep) or [])
	orders = {
		o.name: o
		for o in frappe.get_list(
			"Blanket Order",
			filters=[
				["docstatus", "=", 1],
				["blanket_order_type", "=", "Purchasing"],
				["supplier", "=", supplier],
				["company", "=", company],
				*open_filter(),
			],
			fields=["name", "from_date", "to_date", "supplier", "creation"],
			limit_page_length=0,
		)
	}
	if not orders:
		return []
	out = []
	for line in frappe.get_all(
		"Blanket Order Item",
		filters={"parent": ["in", list(orders)], "parenttype": "Blanket Order"},
		fields=["name", "parent", "idx", "item_code", "item_name", "qty", "ordered_qty", "rate"],
	):
		order = orders[line.parent]
		line.no_limit = not flt(line.qty)
		line.balance = flt(flt(line.qty) - flt(line.ordered_qty), 3)
		if not line.no_limit and line.balance <= QTY_EPSILON and line.name not in keep:
			continue
		line.from_date, line.to_date = order.from_date, order.to_date
		line.supplier, line.order_creation = order.supplier, order.creation
		line.ended = bool(order.to_date and getdate(order.to_date) < getdate(posting_date))
		out.append(line)
	drafts = draft_qty([line.name for line in out], exclude_receipt)
	for line in out:
		line.draft_qty = flt(drafts.get(line.name), 3)
	return sorted(out, key=lambda line: (getdate(line.from_date), line.parent, line.idx))


def propose(rows, lines, choices=None):
	"""{row name: line name or None}. ``choices`` (row name -> line name, or "" for none) are kept.
	The other rows get the line that suits the item best, oldest order first, that still has the
	row's qty; when none has, the one with the largest balance left. A row is never split."""
	choices = choices or {}
	by_name = {line.name: line for line in lines}
	left = {line.name: float("inf") if line.no_limit else flt(line.balance) for line in lines}
	out = {}
	for row in rows:
		if row.name in choices:
			chosen = choices[row.name] if choices[row.name] in by_name else None
			out[row.name] = chosen
			if chosen:
				left[chosen] -= row_stock_qty(row)
	for row in rows:
		if row.name in out:
			continue
		item_name = frappe.get_cached_value("Item", row.item_code, "item_name")
		fits = [
			(3 if line.item_code == row.item_code else fits_order_line(line.item_name, item_name), line.name)
			for line in lines
		]
		best = max((fit for fit, _name in fits), default=0)
		names = [name for fit, name in fits if fit == best] if best else []
		enough = [name for name in names if left[name] >= row_stock_qty(row) - QTY_EPSILON]
		chosen = enough[0] if enough else max(names, key=lambda name: left[name], default=None)
		out[row.name] = chosen
		if chosen:
			left[chosen] -= row_stock_qty(row)
	return out


# ----------------------------------------------------------------------
# The rate of a row
# ----------------------------------------------------------------------

def charge_date(line):
	"""The day the line's Blanket Order was made. An order older than the supplier's first charge
	takes that first charge (there is no older one)."""
	made = getdate(line.get("order_creation"))
	starts = frappe.get_all(
		"Trading Processing Charge", filters={"supplier": line.supplier, "disabled": 0}, pluck="valid_from"
	)
	if starts and all(starts):
		return max(made, min(getdate(d) for d in starts))
	return made


def row_rate(supplier, date, row, order, ingot_rate):
	"""{ingot, charge, rate, reason, note, basis} of a receipt row against a Blanket Order line.
	``date``: which charge applies (``charge_date``).
	``rate`` (in the row's unit) is None when there is no charge, with the ``reason``."""
	out = frappe._dict(ingot=flt(ingot_rate), charge=None, rate=None, reason=None)
	stock_uom = row.get("stock_uom") or frappe.get_cached_value("Item", row.item_code, "stock_uom")
	factor = flt(row.get("conversion_factor")) or 1
	found = frappe._dict()
	if stock_uom != CHARGE_UOM:
		out.reason = _("the item's stock unit is {0}, the charge is per {1}").format(stock_uom, CHARGE_UOM)
	elif not out.ingot:
		out.reason = _("the Blanket Order has no rate")
	else:
		found = find_charge(supplier, row.item_code, date)
		out.reason = found.reason
	if found.charge is None:
		out.note = _("Ingot rate {0} ({1}). No processing charge added: {2}. The rate was left as it is.").format(
			money(out.ingot), order, out.reason
		)
	else:
		out.charge = found.charge
		out.rate = flt((out.ingot + out.charge) * factor, 2)
		out.note = _("Ingot rate {0} ({1}) + processing charge {2} ({3} {4} {5}, {6}) = {7} per {8}").format(
			money(out.ingot), order, money(out.charge), found.grade, _(found.section), found.sizes,
			found.freight_term or "-", money(out.ingot + out.charge), CHARGE_UOM,
		)
	out.basis = "|".join(
		str(v) for v in (row.item_code, order, out.ingot, out.charge, row.get("uom") or "", factor)
	)
	return out


def order_lines(names):
	"""{line name: line with its order's supplier, company, status}."""
	if not names:
		return {}
	status = f"bo.{STATUS_FIELD}" if has_status_field() else "'Open'"
	return {
		r.name: r
		for r in frappe.db.sql(
			f"""select boi.name, boi.parent, boi.item_code, boi.item_name, boi.rate, boi.qty, boi.ordered_qty,
				bo.supplier, bo.company, bo.creation as order_creation, bo.docstatus, bo.blanket_order_type, {status} as status
			from `tabBlanket Order Item` boi
			join `tabBlanket Order` bo on bo.name = boi.parent
			where boi.name in %(names)s""",
			{"names": tuple(names)},
			as_dict=True,
		)
	}


def check_line(doc, row, line):
	"""Refuse a Blanket Order that cannot be received against."""
	where = _("Row {0}: Blanket Order {1}").format(row.idx, frappe.bold(row.get(ORDER)))
	choose = _("Choose it again with Get Items From > Blanket Order.")
	if not line or line.parent != row.get(ORDER) or line.docstatus != 1 or line.blanket_order_type != "Purchasing":
		frappe.throw(where + " " + _("is not a submitted purchase Blanket Order.") + " " + choose)
	if line.supplier != doc.supplier or line.company != doc.company:
		frappe.throw(where + " " + _("is of {0}, {1}.").format(line.supplier, line.company) + " " + choose)
	if line.status in STOPPED_STATUSES:
		frappe.throw(
			where + " " + _("is {0}. Re-open it first (Blanket Order > Status > Re-open), or choose another.").format(
				_(line.status)
			),
			title=_("Blanket Order on hold or closed"),
		)


def set_rates(doc, method=None):
	"""Purchase Receipt before_validate (before the totals): the rate of each row that has a Blanket
	Order. See the module notes for what is left alone."""
	if cint(doc.get("is_return")):
		return
	rows = [d for d in doc.get("items") or [] if d.get(ORDER) and not from_purchase_order(d)]
	if not rows:
		return
	lines = order_lines({d.get(LINE) for d in rows if d.get(LINE)})
	changed, missing, typed = [], [], []
	for row in rows:
		line = lines.get(row.get(LINE))
		check_line(doc, row, line)
		made = row_rate(doc.supplier, charge_date(line), row, line.parent, line.rate)
		same = row.get(BASIS) == made.basis
		label = _("Row {0}, {1}").format(row.idx, row.get("item_name") or row.item_code)
		row.set(INGOT, made.ingot)
		row.set(CHARGE, flt(made.charge))
		if made.rate is None:
			missing.append(f"{label}: {made.reason}")
		elif same and flt(row.rate) and abs(flt(row.rate) - made.rate) >= 0.01:
			made.note = _("Rate {0} typed by hand. From the Blanket Order: {1}").format(money(row.rate), made.note)
			typed.append(f"{label}: {made.note}")
		else:
			if row.get(BASIS) and abs(flt(row.rate) - made.rate) >= 0.01:
				changed.append(f"{label}: {money(row.rate)} > {money(made.rate)}")
			set_row_rate(row, made.rate)
		row.set(NOTE, made.note)
		row.set(BASIS, made.basis)

	over = over_balance(doc, rows, lines)
	for title, messages, colour in (
		(_("No processing charge: rate left as it is"), missing, "orange"),
		(_("Rate typed by hand kept"), typed, "orange"),
		(_("Rate made again from the Blanket Order"), changed, "blue"),
		(_("More than the Blanket Order's balance"), over, "orange"),
	):
		if messages:
			frappe.msgprint("<br>".join(messages), title=title, indicator=colour)


def set_row_rate(row, rate):
	"""As ERPNext prices a Purchase Order row from a Blanket Order: no discount or margin on top."""
	row.rate = rate
	row.price_list_rate = rate
	for field in ("discount_percentage", "discount_amount", "margin_rate_or_amount", "rate_with_margin"):
		row.set(field, 0)


def over_balance(doc, rows, lines):
	"""Messages for the lines this receipt takes past their balance. Not refused: what arrives is
	often more than what was asked for (the team, MAD-256)."""
	taken = {}
	for row in rows:
		taken[row.get(LINE)] = taken.get(row.get(LINE), 0) + row_stock_qty(row)
	out = []
	for name, qty in taken.items():
		line = lines[name]
		balance = flt(flt(line.qty) - flt(line.ordered_qty), 3)
		if flt(line.qty) and qty > balance + QTY_EPSILON:
			out.append(
				_("Blanket Order {0}: {1} on this receipt, balance {2}").format(line.parent, flt(qty, 3), balance)
			)
	return out


# ----------------------------------------------------------------------
# The dialog: preview and apply
# ----------------------------------------------------------------------

def _plan(doc, lines, choices):
	"""(the ticked lines, the receipt rows they may go on, {row name: line})."""
	names = frappe.parse_json(lines) or []
	choices = frappe.parse_json(choices) or {}
	ticked = [
		line
		for line in open_lines(
			doc.supplier, doc.company, doc.get("posting_date"),
			None if doc.is_new() else doc.name, [d.get(LINE) for d in doc.get("items") or [] if d.get(LINE)],
		)
		if line.name in names
	]
	rows = [d for d in doc.get("items") or [] if d.get("item_code") and not from_purchase_order(d)]
	for i, row in enumerate(rows):
		row.name = row.name or f"row-{i}"
	return ticked, rows, propose(rows, ticked, choices)


def _new_row_lines(ticked, plan):
	"""Ticked lines no row uses whose item is a real size: a row is added for each, as ERPNext's
	Get Items does. "A 40 To 100" is only the ingot rate, so it adds no row."""
	used = set(plan.values())
	return [line for line in ticked if line.name not in used and read_item(line.item_name)]


@frappe.whitelist()
def preview(doc, lines, choices=None):
	"""What ``apply`` would do: a line per receipt row (Purchase Order rows are left out), the rows it
	would add, and the ticked lines nothing uses."""
	from madhav.madhav.utils.mr_receipt import _target

	doc = _target(doc)
	ticked, rows, plan = _plan(doc, lines, choices)
	by_name = {line.name: line for line in ticked}
	out = []
	for row in rows:
		line = by_name.get(plan[row.name])
		made = row_rate(doc.supplier, charge_date(line), row, line.parent, line.rate) if line else frappe._dict()
		out.append(
			{
				"name": row.name,
				"idx": row.idx,
				"item_code": row.item_code,
				"item_name": row.get("item_name") or row.item_code,
				"qty": flt(row.qty),
				"uom": row.get("uom"),
				"line": line.name if line else "",
				"ingot": made.ingot,
				"charge": made.charge,
				"rate": made.rate,
				"reason": made.reason,
				"current_rate": flt(row.get("rate")),
			}
		)
	added = _new_row_lines(ticked, plan)
	unused = set(by_name) - set(plan.values()) - {line.name for line in added}
	return {
		"rows": out,
		"added": [{"order": x.parent, "item_name": x.item_name, "qty": max(x.balance, 0)} for x in added],
		"unused": [x.parent for x in ticked if x.name in unused],
		"order_rows": len([d for d in doc.get("items") or [] if from_purchase_order(d)]),
	}


@frappe.whitelist()
def apply(doc, lines, choices=None):
	"""The receipt with the ticked Blanket Orders on its rows and the rates made. Not saved."""
	from madhav.madhav.utils.mr_receipt import _target

	doc = _target(doc)
	if cint(doc.get("is_return")) or cint(doc.docstatus):
		frappe.throw(_("Blanket Orders are chosen on a draft Purchase Receipt, not on a return."))
	ticked, rows, plan = _plan(doc, lines, choices)
	by_name = {line.name: line for line in ticked}
	for row in rows:
		line = by_name.get(plan[row.name])
		had = row.get(ORDER)
		if line or had:
			for field in FIELDS:
				row.set(field, None)
		if line:
			row.set(ORDER, line.parent)
			row.set(LINE, line.name)

	added = _new_row_lines(ticked, plan)
	if added:
		doc.set("items", [d for d in doc.get("items") or [] if d.get("item_code")])
	for line in added:
		item = frappe.get_cached_doc("Item", line.item_code)
		row = doc.append(
			"items",
			{
				"item_code": item.name, "item_name": item.item_name, "description": item.description,
				"uom": item.stock_uom, "stock_uom": item.stock_uom, "conversion_factor": 1,
				"qty": max(line.balance, 0), "received_qty": max(line.balance, 0),
				"stock_qty": max(line.balance, 0), ORDER: line.parent, LINE: line.name,
			},
		)
		for field in ("branch", "cost_center"):
			if doc.get(field) and row.meta.has_field(field):
				row.set(field, doc.get(field))
	for i, row in enumerate(doc.items, 1):
		row.idx = i

	doc.run_method("set_missing_values")
	set_rates(doc)
	doc.run_method("calculate_taxes_and_totals")
	return doc


# ----------------------------------------------------------------------
# Counting on the Blanket Order
# ----------------------------------------------------------------------

def received_without_order(blanket_order):
	"""{Blanket Order Item: stock qty on submitted receipts without a Purchase Order}, returns taken
	off. A return of rejected material is left out: rejected qty was never counted."""
	if not has_fields():
		return {}
	return {
		name: flt(qty)
		for name, qty in frappe.db.sql(
			f"""select pri.{LINE}, sum(pri.stock_qty)
			from `tabPurchase Receipt Item` pri
			join `tabPurchase Receipt` pr on pr.name = pri.parent
			where pri.{ORDER} = %s and pr.docstatus = 1 and ifnull(pri.purchase_order_item, '') = ''
				and ifnull(pri.purchase_order, '') = ''
				and ifnull(pri.return_qty_from_rejected_warehouse, 0) = 0
			group by pri.{LINE}""",
			blanket_order,
		)
	}


def update_blanket_orders(doc, method=None):
	"""Purchase Receipt on_submit / on_cancel: count its Blanket Orders again."""
	for name in sorted({d.get(ORDER) for d in doc.get("items") or [] if d.get(ORDER)}):
		frappe.get_doc("Blanket Order", name, for_update=True).update_ordered_qty()
