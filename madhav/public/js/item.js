// MAD-244 (team, 21 Dec 2026): "Inspection Required before Purchase option should be with Admin".
// Only a System Manager may change the tick on an existing item (checked again on Save, server
// side: madhav/doc_events/item.py). A new item may be saved with either value.
frappe.ui.form.on("Item", {
	refresh(frm) {
		madhav_lock_inspection_required(frm);
	},
	onload_post_render(frm) {
		madhav_lock_inspection_required(frm);
	},
});

function madhav_lock_inspection_required(frm) {
	const field = "inspection_required_before_purchase";
	if (!frm.get_field(field)) return;
	const locked = !frm.is_new() && !frappe.user.has_role("System Manager");
	frm.set_df_property(field, "read_only", locked ? 1 : 0);
	frm.set_df_property(
		field,
		"description",
		locked ? __("Only a System Manager (admin) can change this.") : ""
	);
}
