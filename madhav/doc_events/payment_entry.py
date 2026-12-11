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


def unallocated_receipt_message(doc, submitted=False):
	"""The warning text, or None: more than ₹1 of a customer receipt is unallocated while the
	customer has an outstanding invoice posted on or before it. A real advance (nothing
	outstanding) gets no warning."""
	if not _is_customer_receipt(doc) or flt(doc.get("unallocated_amount")) <= UNALLOCATED_TOLERANCE:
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
