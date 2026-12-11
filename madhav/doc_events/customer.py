# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Customer rules.

A GSTIN already held by another active customer is refused (audit 12 Dec 2026, gap 9): an order
under one customer and the invoice under the other can never link. 24 GSTINs are shared by
active customers today; they are left as they are (only a new customer, or a GSTIN changed on
an existing one, is checked). A System Manager may go ahead, for a real second customer on the
same GSTIN (e.g. Madhav's own units). Like India Compliance's own notice in the form, a GSTIN
on a customer's Address counts too.
"""

import frappe
from frappe import _
from frappe.utils import get_link_to_form

OVERRIDE_ROLE = "System Manager"


def customers_with_gstin(gstin, exclude=None):
	"""Active customers holding the GSTIN on the customer itself or on a linked, enabled
	Address (India Compliance keeps a GSTIN in both places and looks in both)."""
	if not gstin:
		return []
	return frappe.db.sql(
		"""select c.name, c.customer_name, min(t.via_address) as via_address
		from (
			select name as customer, 0 as via_address from `tabCustomer` where gstin = %(gstin)s
			union all
			select dl.link_name, 1 from `tabAddress` a
			join `tabDynamic Link` dl on dl.parent = a.name and dl.parenttype = 'Address'
				and dl.link_doctype = 'Customer'
			where a.gstin = %(gstin)s and a.disabled = 0
		) t
		join `tabCustomer` c on c.name = t.customer
		where c.disabled = 0 and c.name != %(exclude)s
		group by c.name, c.customer_name
		order by c.creation""",
		{"gstin": gstin.strip().upper(), "exclude": exclude or ""},
		as_dict=True,
	)


def refuse_duplicate_gstin(doc, method=None):
	"""Customer validate: a new customer, or a GSTIN changed on one, whose GSTIN another active
	customer already has."""
	gstin = (doc.get("gstin") or "").strip().upper()
	if not gstin or doc.get("disabled"):
		return
	if not doc.is_new() and not doc.has_value_changed("gstin"):
		return
	others = customers_with_gstin(gstin, exclude=None if doc.is_new() else doc.name)
	if not others:
		return
	names = ", ".join(
		"{0} ({1}{2})".format(
			get_link_to_form("Customer", c.name), c.customer_name, _(", on its address") if c.via_address else ""
		)
		for c in others
	)
	message = _("GSTIN {0} already belongs to {1}. Use that customer for this party's orders and invoices.").format(
		frappe.bold(gstin), names
	)
	if OVERRIDE_ROLE in frappe.get_roles():
		frappe.msgprint(
			message + "<br><br>" + _("You have {0}, so this customer is allowed.").format(OVERRIDE_ROLE),
			title=_("GSTIN already used"),
			indicator="orange",
		)
		return
	frappe.throw(
		message + "<br><br>" + _("Only a {0} can make a second customer with the same GSTIN.").format(OVERRIDE_ROLE),
		title=_("GSTIN already used"),
	)
