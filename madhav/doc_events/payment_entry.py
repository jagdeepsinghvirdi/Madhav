import json

import frappe
from frappe import _
from frappe.utils import flt, fmt_money, formatdate, get_link_to_form, getdate

def validate_cash_limit(doc, method):
    # Run only for Supplier, Cash account, and Pay type
    if doc.party_type != "Supplier" or doc.payment_type != "Pay":
        return

    if not doc.paid_from or not doc.party:
        frappe.throw("Please select both Party and Paid From account before saving the Payment Entry.")

    # Get company-specific Cash and Creditors accounts
    cash_account = frappe.db.get_value("Account", {"company": doc.company, "account_type": "Cash"})
    creditors_account = frappe.db.get_value("Account", {"company": doc.company, "account_type": "Payable"})

    # Ensure we only check if payment is from Cash
    if doc.paid_from != cash_account:
        return

    # Get is_transporter flag
    is_transporter = frappe.db.get_value("Supplier", doc.party, "is_transporter") or 0

    # Get total paid today for same supplier (excluding current draft/cancelled)
    total_paid_today = frappe.db.sql("""
        SELECT SUM(paid_amount)
        FROM `tabPayment Entry`
        WHERE 
            party_type = 'Supplier'
            AND paid_from = %s
            AND party = %s
            AND company = %s
            AND posting_date = %s
            AND name != %s
            AND docstatus < 2
    """, (cash_account, doc.party, doc.company, getdate(doc.posting_date), doc.name))

    total_paid_today = flt(total_paid_today[0][0]) if total_paid_today and total_paid_today[0][0] else 0
    total_with_current = total_paid_today + flt(doc.paid_amount)

    # Apply the limit
    limit = 35000 if is_transporter else 10000

    if total_with_current > limit:
        frappe.throw(
            f"⚠️ Total Cash payments for Supplier '{doc.party}' in company '{doc.company}' "
            f"on {getdate(doc.posting_date)} exceed ₹{limit:,})"
        )


# ----------------------------------------------------------------------
# Money left unallocated on a receipt (audit 12 Dec 2026, gap 4; MAD-160)
# ----------------------------------------------------------------------

UNALLOCATED_TOLERANCE = 1  # rupees
SHOW_INVOICES = 5


def outstanding_invoices_left(company, customer, posting_date, allocated=None):
	"""Submitted Sales Invoices of the customer posted on or before the receipt that still have
	more than ₹1 outstanding once the receipt's own allocations (``allocated``: {invoice: amount},
	for a draft) are taken off. Newest first."""
	allocated = allocated or {}
	rows = frappe.db.sql(
		"""select name, posting_date, outstanding_amount
		from `tabSales Invoice`
		where docstatus = 1 and company = %s and customer = %s and posting_date <= %s
			and outstanding_amount > %s
		order by posting_date desc, name desc""",
		(company, customer, getdate(posting_date), UNALLOCATED_TOLERANCE),
		as_dict=True,
	)
	left = []
	for r in rows:
		r.outstanding_amount = flt(r.outstanding_amount) - flt(allocated.get(r.name))
		if r.outstanding_amount > UNALLOCATED_TOLERANCE:
			left.append(r)
	return left


def _is_customer_receipt(doc):
	return doc.get("payment_type") == "Receive" and doc.get("party_type") == "Customer" and doc.get("party")


# ----------------------------------------------------------------------
# A receipt whose Paid Amount includes the deductions (MAD-160 / MAD-217, 15 Dec 2026)
# ----------------------------------------------------------------------


def _total_deductions(doc):
	"""Deductions in company currency, as ERPNext counts them for the unallocated amount
	(exchange gain / loss rows left out)."""
	return flt(
		sum(flt(d.get("amount")) for d in doc.get("deductions") or [] if not d.get("is_exchange_gain_loss")),
		2,
	)


def deductions_left_unallocated(doc):
	"""The Paid Amount of a customer receipt includes the deductions, or None.

	Demo receipt RDCA-26-27-04800: Paid Amount 9,00,812, allocated 9,00,812 to MU/RM/26-27/4027,
	deductions TDS 901 + discount 10,000. ERPNext credits the customer Paid Amount + deductions,
	so 10,901 is left unallocated: an advance the customer never paid. The money received was
	9,00,812 - 10,901 = 8,89,911.

	Caught when: Receive from a Customer, deductions other than 0, at least one reference with
	an allocated amount, and the unallocated amount (more than ₹1) equals the deductions within ₹1.
	All in company currency. Returns {paid_amount, received_amount, base_paid_amount,
	base_received_amount, deductions, allocated, unallocated, message}."""
	if not _is_customer_receipt(doc):
		return None
	deductions = _total_deductions(doc)
	if abs(deductions) < 0.01:
		return None
	references = [r for r in doc.get("references") or [] if flt(r.get("allocated_amount")) > 0]
	if not references:
		return None
	source_rate = flt(doc.get("source_exchange_rate")) or 1
	target_rate = flt(doc.get("target_exchange_rate")) or 1
	unallocated = flt(doc.get("unallocated_amount")) * source_rate
	if unallocated <= UNALLOCATED_TOLERANCE or abs(unallocated - deductions) > UNALLOCATED_TOLERANCE:
		return None
	allocated = flt(doc.get("base_total_allocated_amount")) or flt(
		sum(flt(r.get("allocated_amount")) for r in references) * source_rate
	)
	base_paid = flt(allocated - deductions, 2)
	if base_paid <= 0:
		return None

	currency = frappe.get_cached_value("Company", doc.get("company"), "default_currency") or "INR"
	money = lambda amount: fmt_money(amount, currency=currency)  # noqa: E731
	base_paid_now = flt(doc.get("base_paid_amount")) or flt(doc.get("paid_amount")) * source_rate
	rows = ", ".join(
		"{0} {1}".format(d.get("account") or "", money(d.get("amount")))
		for d in doc.get("deductions") or []
		if flt(d.get("amount")) and not d.get("is_exchange_gain_loss")
	)
	message = _(
		"The Paid Amount {0} and the deductions {1} ({2}) together are more than the {3} allocated "
		"to the invoices, so {4} is left unallocated: {5} would be credited {1} more than it paid, "
		"as an advance that does not exist.<br><br>"
		"The Paid Amount must be the money received: allocated {3} minus deductions {1} = {6}. "
		"Set the Paid Amount to {6}.<br><br>"
		"(If the bank really received {0}, allocate {7} to the invoices instead.)"
	).format(
		money(base_paid_now),
		money(deductions),
		rows,
		money(allocated),
		money(unallocated),
		frappe.bold(doc.get("party")),
		frappe.bold(money(base_paid)),
		money(base_paid_now + deductions),
	)
	return frappe._dict(
		paid_amount=flt(base_paid / source_rate, 2),
		received_amount=flt(base_paid / target_rate, 2),
		base_paid_amount=base_paid,
		base_received_amount=base_paid,
		deductions=deductions,
		allocated=allocated,
		unallocated=unallocated,
		message=message,
	)


def refuse_deductions_left_unallocated(doc, method=None):
	"""Payment Entry validate (so Save and Submit): a customer receipt whose Paid Amount includes
	the deductions is refused. The form offers to set the Paid Amount (public/js/payment_entry.js).
	Validate runs on Save and on Submit (docstatus already 1 then), so a draft saved before this
	check is caught on Submit; Cancel runs no validate."""
	problem = deductions_left_unallocated(doc)
	if problem:
		frappe.throw(problem.message, title=_("Paid Amount includes the deductions"))


@frappe.whitelist()
def get_receipt_deduction_fix(doc):
	"""For the form: the message and the Paid Amount to set, or None."""
	if isinstance(doc, str):
		doc = json.loads(doc)
	doc = frappe.get_doc(doc)
	doc.check_permission("write")
	return deductions_left_unallocated(doc)


# ----------------------------------------------------------------------
# The split of a receipt in its remarks (MAD-160 / MAD-217, team 17 Dec 2026)
# ----------------------------------------------------------------------

SPLIT_PREFIXES = ("Received in bank ", "Received in cash ")
SPLIT_MARK = "; customer credited "


def _deduction_label(account):
	name = (account or "").lower()
	if "tds" in name:
		return _("TDS")
	if "discount" in name:
		return _("Discount")
	return _("Deduction")


def receipt_split_line(doc):
	"""One line with the split of a customer receipt that has deductions, or None.

	Demo MUBA-26-27-03274-1: "Received in bank ₹ 24,72,500.00; TDS ₹ 2,500.00 (TDS Receivable -
	MUPL); Discount ₹ 25,000.00 (DISCOUNT (PAID) - MUPL); customer credited ₹ 25,00,000.00".
	The General Ledger filtered by the customer shows only the customer's row (one credit of
	the whole 25,00,000); with Show Remarks this line is on it. Company currency."""
	if not _is_customer_receipt(doc):
		return None
	rows = [
		d for d in doc.get("deductions") or []
		if flt(d.get("amount")) and not d.get("is_exchange_gain_loss")
	]
	if not rows:
		return None
	currency = frappe.get_cached_value("Company", doc.get("company"), "default_currency") or "INR"
	money = lambda amount: fmt_money(amount, currency=currency)  # noqa: E731
	source_rate = flt(doc.get("source_exchange_rate")) or 1
	target_rate = flt(doc.get("target_exchange_rate")) or 1
	received = flt(doc.get("base_received_amount")) or flt(doc.get("received_amount")) * target_rate
	paid = flt(doc.get("base_paid_amount")) or flt(doc.get("paid_amount")) * source_rate
	is_cash = doc.get("paid_to") and frappe.get_cached_value("Account", doc.get("paid_to"), "account_type") == "Cash"
	parts = [(_("Received in cash {0}") if is_cash else _("Received in bank {0}")).format(money(received))]
	for d in rows:
		parts.append("{0} {1} ({2})".format(_deduction_label(d.get("account")), money(d.get("amount")), d.get("account")))
	credited = flt(paid + sum(flt(d.get("amount")) for d in rows), 2)
	return "; ".join(parts) + SPLIT_MARK + money(credited)


def _is_split_line(line):
	return line.startswith(SPLIT_PREFIXES) and SPLIT_MARK in line


def set_receipt_split_remark(doc, method=None):
	"""Payment Entry validate, after ERPNext's own remarks: the split line goes first in the
	Remarks, which every GL row of the receipt carries (General Ledger > Show Remarks). The
	user's own remarks (Custom Remarks ticked) are kept under it. No amount or account changes."""
	lines = [line for line in (doc.get("remarks") or "").split("\n") if not _is_split_line(line)]
	split = receipt_split_line(doc)
	if split:
		lines.insert(0, split)
	remarks = "\n".join(lines).strip("\n")
	if remarks != (doc.get("remarks") or ""):
		doc.remarks = remarks


def unallocated_receipt_message(doc, submitted=False):
	"""The warning text, or None: more than ₹1 of a customer receipt is unallocated while the
	customer has an outstanding invoice posted on or before it. A real advance (nothing
	outstanding) gets no warning."""
	if not _is_customer_receipt(doc) or flt(doc.get("unallocated_amount")) <= UNALLOCATED_TOLERANCE:
		return None
	if deductions_left_unallocated(doc):
		# Not money left over: the Paid Amount includes the deductions, refused on validate
		# with its own message (one pop-up, not two).
		return None
	allocated = {}
	if not submitted:  # a draft has not reduced the invoices' outstanding yet
		for ref in doc.get("references") or []:
			if ref.reference_doctype == "Sales Invoice":
				allocated[ref.reference_name] = allocated.get(ref.reference_name, 0) + flt(ref.allocated_amount)
	invoices = outstanding_invoices_left(doc.company, doc.party, doc.posting_date, allocated)
	if not invoices:
		return None
	total = sum(r.outstanding_amount for r in invoices)
	shown = "".join(
		"<li>{0} ({1}): {2}</li>".format(
			get_link_to_form("Sales Invoice", r.name), formatdate(r.posting_date), fmt_money(r.outstanding_amount, currency="INR")
		)
		for r in invoices[:SHOW_INVOICES]
	)
	if len(invoices) > SHOW_INVOICES:
		shown += "<li>" + _("and {0} more").format(len(invoices) - SHOW_INVOICES) + "</li>"
	how = (
		_("If it pays them, allocate it now with Payment Reconciliation (customer {0}).").format(doc.party)
		if submitted
		else _("If it pays them, allocate it: Get Outstanding Invoices, in the Payment References table.")
	)
	return _(
		"{0} of this receipt is not allocated to any invoice, but {1} has {2} outstanding invoice(s) "
		"up to {3}, {4} in all:<ul>{5}</ul>{6} If it is an advance, leave it unallocated."
	).format(
		frappe.bold(fmt_money(doc.unallocated_amount, currency="INR")),
		frappe.bold(doc.party),
		len(invoices),
		formatdate(doc.posting_date),
		fmt_money(total, currency="INR"),
		shown,
		how,
	)


def warn_unallocated_receipt(doc, method=None):
	"""Payment Entry on_submit: a warning, not a refusal. Not shown again when the user already
	answered the form's confirm dialog (``__unallocated_confirmed``)."""
	if doc.get("__unallocated_confirmed"):
		return
	message = unallocated_receipt_message(doc, submitted=True)
	if message:
		frappe.msgprint(message, title=_("Receipt not allocated"), indicator="orange")


@frappe.whitelist()
def get_unallocated_receipt_warning(doc):
	"""For the form's confirm dialog before Submit."""
	if isinstance(doc, str):
		doc = json.loads(doc)
	doc = frappe.get_doc(doc)
	doc.check_permission("submit")
	return unallocated_receipt_message(doc)
