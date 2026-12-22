frappe.ui.form.on("Trading Processing Charge", {
	setup(frm) {
		frm.set_query("supplier", () => ({ filters: { disabled: 0 } }));
	},
});
