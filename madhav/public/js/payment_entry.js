// Audit 12 Dec 2026, gap 4 (MAD-160): a customer receipt submitted with money left unallocated
// while the customer has outstanding invoices. Ask before Submit; the server warns again after
// Submit only when this dialog was not answered (API, list Submit).
//
// MAD-160 / MAD-217 (15 Dec 2026): a receipt whose Paid Amount includes the deductions (TDS,
// discount) leaves the deductions unallocated, a false advance. The server refuses it on Save;
// here the user gets the same message with a button that sets the Paid Amount to the money
// received (allocated - deductions). The server's unallocated warning is not shown for such a
// receipt, so there is one pop-up, not two.

function madhav_may_include_deductions(doc) {
	const deductions = (doc.deductions || []).reduce(
		(sum, d) => sum + (d.is_exchange_gain_loss ? 0 : flt(d.amount)),
		0
	);
	return (
		doc.payment_type === "Receive" &&
		doc.party_type === "Customer" &&
		doc.party &&
		Math.abs(deductions) >= 0.01 &&
		(doc.references || []).some((r) => flt(r.allocated_amount) > 0) &&
		flt(doc.unallocated_amount) > 1
	);
}

function madhav_set_paid_amount(frm, fix) {
	// Set the amounts directly: ERPNext's Paid Amount trigger would allocate the references
	// again (or clear them), and the allocations are right as they are.
	frm.doc.paid_amount = flt(fix.paid_amount, precision("paid_amount"));
	frm.doc.base_paid_amount = flt(fix.base_paid_amount, precision("base_paid_amount"));
	frm.doc.received_amount = flt(fix.received_amount, precision("received_amount"));
	frm.doc.base_received_amount = flt(fix.base_received_amount, precision("base_received_amount"));
	frm.refresh_fields();
	frm.dirty();
	frm.events.set_unallocated_amount(frm);
}

function madhav_check_deductions(frm) {
	if (!madhav_may_include_deductions(frm.doc)) {
		return;
	}
	return new Promise((resolve) => {
		frappe.call({
			method: "madhav.doc_events.payment_entry.get_receipt_deduction_fix",
			args: { doc: frm.doc },
			callback(r) {
				const fix = r.message;
				if (fix) {
					frappe.validated = false;
					const currency = frm.doc.paid_from_account_currency || frm.doc.currency;
					const dialog = new frappe.ui.Dialog({
						title: __("Paid Amount includes the deductions"),
						fields: [{ fieldtype: "HTML", fieldname: "message", options: fix.message }],
						primary_action_label: __("Set Paid Amount to {0}", [
							format_currency(fix.paid_amount, currency),
						]),
						primary_action() {
							madhav_set_paid_amount(frm, fix);
							dialog.hide();
							frappe.show_alert(
								{
									message: __("Paid Amount set to {0}. Check it, then Save.", [
										format_currency(fix.paid_amount, currency),
									]),
									indicator: "green",
								},
								7
							);
						},
						secondary_action_label: __("Go back"),
						secondary_action() {
							dialog.hide();
						},
					});
					dialog.show();
				}
				resolve();
			},
			error() {
				resolve(); // the server refuses it on Save anyway
			},
		});
	});
}

frappe.ui.form.on("Payment Entry", {
	validate(frm) {
		return madhav_check_deductions(frm);
	},

	before_submit(frm) {
		const doc = frm.doc;
		if (
			doc.payment_type !== "Receive" ||
			doc.party_type !== "Customer" ||
			!doc.party ||
			flt(doc.unallocated_amount) <= 1
		) {
			return;
		}
		return new Promise((resolve) => {
			frappe.call({
				method: "madhav.doc_events.payment_entry.get_unallocated_receipt_warning",
				args: { doc: doc },
				callback(r) {
					if (!r.message) {
						resolve();
						return;
					}
					frappe.confirm(
						r.message + "<br><br>" + __("Submit it with this amount unallocated?"),
						() => {
							doc.__unallocated_confirmed = 1;
							resolve();
						},
						() => {
							frappe.validated = false;
							resolve();
						},
						__("Submit"),
						__("Go back")
					);
				},
				error() {
					resolve(); // the server warns after Submit
				},
			});
		});
	},
});
