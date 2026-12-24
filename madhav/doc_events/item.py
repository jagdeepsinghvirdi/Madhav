# Copyright (c) 2026, Finbyz pvt. ltd. and Contributors
# See license.txt

"""Item rules.

MAD-244 (team, 21 Dec 2026): "Inspection Required before Purchase option should be with Admin".
The tick was switched off and on again about 35 times since August so that raw-material
receipts and Purchase Invoices with Update Stock could be booked without a Quality Inspection.

* Only a System Manager may change the tick on an existing item; for everyone else Save is
  refused with a message naming the role, and the form shows the tick read-only (item.js).
* A new item may be saved with the tick on or off by anyone who can create items: nothing has
  been bought against it yet, and the tick cannot be changed afterwards.
* Patches, migrate and install are not checked.
"""

import frappe
from frappe import _

ADMIN_ROLE = "System Manager"
LOCKED_FIELD = "inspection_required_before_purchase"


def can_change_inspection(user=None):
	return ADMIN_ROLE in frappe.get_roles(user)


def lock_inspection_required(doc, method=None):
	"""Item validate: refuse a change of Inspection Required before Purchase by a non-admin."""
	if doc.is_new() or frappe.flags.in_patch or frappe.flags.in_migrate or frappe.flags.in_install:
		return
	saved = frappe.db.get_value("Item", doc.name, LOCKED_FIELD)
	if saved is None:  # not in the database yet (e.g. a rename in progress)
		return
	if bool(frappe.utils.cint(saved)) == bool(frappe.utils.cint(doc.get(LOCKED_FIELD))):
		return
	if can_change_inspection():
		return
	label = _(doc.meta.get_label(LOCKED_FIELD))
	frappe.throw(
		_("Only a {0} (admin) can change {1} on an item. It stays {2} on {3}.").format(
			frappe.bold(ADMIN_ROLE),
			frappe.bold(label),
			_("ticked") if frappe.utils.cint(saved) else _("not ticked"),
			frappe.bold(doc.name),
		)
		+ "<br><br>"
		+ _("Raw material that needs inspection is received with a Quality Inspection; ask an admin if the item really should not need one."),
		title=_("Inspection setting is with the admin"),
	)


def tick_round_and_flat(doc, method=None):
	"""Item before_insert (MAD-252, team, 22 Dec 2026): a new round or flat trading item is Sold by
	Weight Only, like the ones on the team's lists. It can be unticked after."""
	from madhav.madhav.utils.weight_only import ITEM_FIELD, is_round_or_flat_trading_item

	if doc.meta.has_field(ITEM_FIELD) and is_round_or_flat_trading_item(doc):
		doc.set(ITEM_FIELD, 1)
