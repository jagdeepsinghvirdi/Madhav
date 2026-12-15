// Audit 12 Dec 2026, gap 4 (MAD-160): a customer receipt submitted with money left unallocated
// while the customer has outstanding invoices. Ask before Submit; the server warns again after
// Submit only when this dialog was not answered (API, list Submit).
frappe.ui.form.on("Payment Entry", {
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
