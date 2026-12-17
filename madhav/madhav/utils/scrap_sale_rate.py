"""Scrap valued at its sale rate on the Manufacture Stock Entry (MAD-220, 15 Dec 2026).

Until now Madhav's Stock Entry validate (``doc_events.stock_entry.calculate_rate_and_amount``)
spread the raw material cost over every incoming row by weight, so a scrap row got the same rate
as the finished good (e.g. demo MUST26-11085: RM 47,912.76 a tonne in, scrap SC000001 and
finished good FG000567 both at 49,145.18). The team wants scrap and by-products valued at what
they sell for, and the finished good to carry the rest.

From the date set in Manufacturing Settings ("Scrap at Sale Rate From"; empty = off), a
Manufacture Stock Entry of MADHAV UDYOG PRIVATE LIMITED posted on or after that date values each
scrap row at the rate of the last submitted Sales Invoice (not a return, not a debit note) of the
company in the previous calendar month for the item set in "Scrap Item Sale Rate From" (default:
the scrap item itself): base net amount / stock qty, so per stock UOM in company currency.

Branch (MAD-220/223, team 17 Dec: "it should check the rate of that particular branch"): the
sale is looked up among the invoices of the scrap row's branch (the row's Branch, else the entry's;
an invoice row's Branch, else its invoice's). When that branch has no such sale in the month, the
whole company's last sale is used, with a message saying so. A row with no branch uses the whole
company, as before.

The finished good then takes ERPNext's own Manufacture rate: (raw material cost - scrap value) /
finished qty, with the additional costs on it, so the entry's value in = value out. A scrap row
with no such sale keeps today's rate, with a message naming the item. Nothing already posted is
revalued: only entries being saved or submitted are touched (reposting keeps the stored rate).
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate, get_first_day, getdate

COMPANY = "MADHAV UDYOG PRIVATE LIMITED"
SETTINGS = "Manufacturing Settings"
START_FIELD = "madhav_scrap_sale_rate_from"
TABLE_FIELD = "madhav_scrap_sale_rate_items"

ROW_FIELDS = ("basic_rate", "basic_amount", "additional_cost", "amount", "valuation_rate")
DOC_FIELDS = ("total_incoming_value", "total_outgoing_value", "value_difference", "total_additional_costs", "total_amount")


def get_settings():
	"""(start date, {scrap item: item whose sale rate values it}); (None, {}) when off."""
	if not frappe.get_meta(SETTINGS).has_field(START_FIELD):
		return None, {}
	settings = frappe.get_cached_doc(SETTINGS)
	start = settings.get(START_FIELD)
	if not start:
		return None, {}
	mapping = {
		r.scrap_item: (r.price_item or r.scrap_item) for r in (settings.get(TABLE_FIELD) or []) if r.scrap_item
	}
	return getdate(start), mapping


def previous_month(posting_date):
	first_of_month = get_first_day(getdate(posting_date))
	last_of_previous = add_days(first_of_month, -1)
	return get_first_day(last_of_previous), getdate(last_of_previous)


def last_sale_rate(item_code, company, posting_date, branch=None):
	"""The rate (per stock UOM, base net) of the last submitted, non-return Sales Invoice of the
	company in the calendar month before posting_date, for this item. None when there is none.

	With a branch, only invoice rows of that branch count (the row's Branch, else the invoice's).

	"Last" is the latest posting date and time (then creation). When that invoice has several rows
	of the item, their amounts and quantities are added up.
	"""
	from_date, to_date = previous_month(posting_date)
	branch_cond = " and coalesce(sii.branch, si.branch) = %(branch)s" if branch else ""
	values = {"company": company, "from_date": from_date, "to_date": to_date, "item": item_code, "branch": branch}
	invoice = frappe.db.sql(
		f"""
		select si.name, si.posting_date
		from `tabSales Invoice` si
		where si.docstatus = 1 and si.is_return = 0 and ifnull(si.is_debit_note, 0) = 0
			and si.company = %(company)s
			and si.posting_date between %(from_date)s and %(to_date)s
			and exists (
				select 1 from `tabSales Invoice Item` sii
				where sii.parent = si.name and sii.item_code = %(item)s
					and sii.stock_qty > 0 and sii.base_net_amount > 0{branch_cond}
			)
		order by si.posting_date desc, si.posting_time desc, si.creation desc
		limit 1
		""",
		values,
		as_dict=True,
	)
	if not invoice:
		return None
	values["invoice"] = invoice[0].name
	amount, qty = frappe.db.sql(
		f"""select sum(sii.base_net_amount), sum(sii.stock_qty)
		from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
		where sii.parent = %(invoice)s and sii.item_code = %(item)s
			and sii.stock_qty > 0 and sii.base_net_amount > 0{branch_cond}""",
		values,
	)[0]
	if not flt(qty) or flt(amount) <= 0:
		return None
	return frappe._dict(
		rate=flt(amount) / flt(qty),
		invoice=invoice[0].name,
		posting_date=invoice[0].posting_date,
		item_code=item_code,
		branch=branch,
	)


def branch_sale_rate(item_code, company, posting_date, branch=None):
	"""(sale, fell_back): the branch's last sale of the previous month; when the branch has none,
	the whole company's (fell_back True). Without a branch, the whole company's."""
	if branch:
		sale = last_sale_rate(item_code, company, posting_date, branch=branch)
		if sale:
			return sale, False
		sale = last_sale_rate(item_code, company, posting_date)
		return sale, bool(sale)
	return last_sale_rate(item_code, company, posting_date), False


def applies(doc, start):
	if not start or doc.get("purpose") != "Manufacture" or doc.get("company") != COMPANY:
		return False
	if getdate(doc.posting_date) < start:
		return False
	# Never revalue a posted entry (validate runs on save and on its own submit only, but a
	# script could call it again on a submitted entry).
	if not doc.is_new() and frappe.db.get_value("Stock Entry", doc.name, "docstatus") != 0:
		return False
	return True


def _scrap_rows(doc):
	return [
		d
		for d in doc.get("items")
		if d.is_scrap_item
		and d.t_warehouse
		and not d.s_warehouse
		and flt(d.transfer_qty) > 0
		and not d.set_basic_rate_manually
		and not d.allow_zero_valuation_rate
	]


def _finished_rows(doc):
	return [d for d in doc.get("items") if d.is_finished_item and d.t_warehouse and not d.s_warehouse]


def _snapshot(doc):
	return (
		[(d, {f: d.get(f) for f in ROW_FIELDS}) for d in doc.get("items")],
		{f: doc.get(f) for f in DOC_FIELDS},
	)


def _restore(doc, snapshot):
	rows, totals = snapshot
	for d, values in rows:
		d.update(values)
	doc.update(totals)


def apply_scrap_sale_rate(doc, method=None):
	"""End of Madhav's Stock Entry validate: scrap rows at their sale rate, FG takes the rest."""
	start, mapping = get_settings()
	if not applies(doc, start):
		return
	scrap_rows = _scrap_rows(doc)
	if not scrap_rows or not _finished_rows(doc):
		return

	snapshot = _snapshot(doc)
	try:
		_apply(doc, scrap_rows, mapping)
	except Exception:
		_restore(doc, snapshot)
		frappe.log_error(title=f"Scrap at sale rate: {doc.name}")
		_message(
			doc,
			_("Scrap could not be valued at its sale rate (see Error Log); the usual rates are kept."),
		)


def _apply(doc, scrap_rows, mapping):
	sales, priced, missing, company_wide = {}, [], [], []
	for d in scrap_rows:
		price_item = mapping.get(d.item_code) or d.item_code
		branch = d.get("branch") or doc.get("branch") or None
		key = (price_item, branch)
		if key not in sales:
			sales[key] = branch_sale_rate(price_item, doc.company, doc.posting_date, branch)
		sale, fell_back = sales[key]
		if sale:
			priced.append((d, sale))
			if fell_back:
				company_wide.append((d, price_item, branch, sale))
		else:
			missing.append((d, price_item))

	if priced:
		snapshot = _snapshot(doc)
		for d, sale in priced:
			d.basic_rate = sale.rate
			d.basic_amount = flt(flt(d.transfer_qty) * flt(d.basic_rate), d.precision("basic_amount"))
		# ERPNext's own Manufacture valuation: outgoing rows keep their rates, scrap rows keep the
		# rate set (sale rate, or today's for a row without a sale), the finished good takes
		# (raw material cost - scrap value) / qty, and the additional costs go on the finished
		# good. The same calculation runs again when the entry is posted, so it posts these rates.
		doc.calculate_rate_and_amount(reset_outgoing_rate=False, raise_error_if_no_rate=False)
		if any(flt(d.basic_rate) < 0 for d in _finished_rows(doc)):
			_restore(doc, snapshot)
			_message(
				doc,
				_("Scrap at its sale rate would be worth more than the raw material used; the usual rates are kept."),
			)
			return

	from_date, _to = previous_month(doc.posting_date)
	month = formatdate(from_date, "MMM yyyy")
	if company_wide:
		lines = [
			_("Row {0} {1}: no sale of {2} by {3} in {4}; the whole company's last sale is used ({5})").format(
				d.idx, frappe.bold(d.item_code), frappe.bold(p) if p != d.item_code else _("it"), frappe.bold(branch),
				month, sale.invoice,
			)
			for d, p, branch, sale in company_wide
		]
		_message(doc, _("Scrap at the whole company's sale rate, not the branch's:") + "<br>" + "<br>".join(lines))

	if missing:
		lines = [
			_("Row {0} {1}: no Sales Invoice of {2} in {3}").format(d.idx, frappe.bold(d.item_code), frappe.bold(p), month)
			if p != d.item_code
			else _("Row {0} {1}: no Sales Invoice of it in {2}").format(d.idx, frappe.bold(d.item_code), month)
			for d, p in missing
		]
		_message(
			doc,
			_("Scrap kept at the usual rate (not its sale rate):") + "<br>" + "<br>".join(lines),
		)


def _message(doc, text):
	"""Non-blocking; once per entry and text in a request (save and submit can both validate)."""
	key = (doc.name, text)
	shown = frappe.flags.setdefault("madhav_scrap_sale_rate_messages", set())
	if key in shown:
		return
	shown.add(key)
	frappe.msgprint(text, title=_("Scrap rate"), indicator="orange")
