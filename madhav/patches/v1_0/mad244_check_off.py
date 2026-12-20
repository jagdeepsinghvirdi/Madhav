"""MAD-244 (team, 20 Dec 2026): drop the separate raw-material Verify step. Billets and blooms
go through the existing Quality Inspection ("Inspection Required before Purchase" on the item)
instead. Unticks Buying Settings > "Raw material check on" (demo had it on since 18 Dec);
the code stays, switched off."""
import frappe

from madhav.madhav.utils import rm_verification as rv


def execute():
	if frappe.get_meta(rv.SETTINGS).has_field(rv.ON_FIELD):
		frappe.db.set_single_value(rv.SETTINGS, rv.ON_FIELD, 0)
