frappe.ui.form.on("Trading Processing Charge", {
	setup(frm) {
		frm.set_query("supplier", () => ({ filters: { disabled: 0 } }));
	},
	refresh(frm) {
		// Team feedback 23 (24 Dec 2026): a changed charge is a new row from its date; Blanket
		// Orders made before that date keep the old one.
		if (frm.is_new() || frm.doc.disabled || !frappe.model.can_create(frm.doctype)) return;
		frm.add_custom_button(__("Change Charge"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Change Charge"),
				fields: [
					{ fieldtype: "Currency", fieldname: "charge", label: __("New Charge per Tonne"), reqd: 1 },
					{ fieldtype: "Data", fieldname: "charge_details", label: __("Charge Details") },
					{
						fieldtype: "Date", fieldname: "valid_from", label: __("For Blanket Orders made from"), reqd: 1,
						default: frappe.datetime.get_today(),
						description: __("Blanket Orders made before this date keep {0}.", [format_currency(frm.doc.charge)]),
					},
				],
				primary_action_label: __("Save"),
				primary_action(values) {
					frappe.call({
						method: "madhav.madhav.doctype.trading_processing_charge.trading_processing_charge.change_charge",
						args: { name: frm.doc.name, ...values },
						freeze: true,
						callback(r) {
							if (!r.message) return;
							d.hide();
							frappe.set_route("Form", frm.doctype, r.message);
						},
					});
				},
			});
			d.show();
		});
	},
});
