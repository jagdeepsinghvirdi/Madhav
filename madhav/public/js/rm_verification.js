// MAD-244 (team, 17 Dec 2026): raw-material rows of a Purchase Receipt / Purchase Invoice are
// checked by a user with the role "Raw Material Verifier" (Tilak ji) before Submit.
// Server side: madhav/madhav/utils/rm_verification.py
(function () {
	// Loaded with both forms: register the handlers once.
	if (window.madhav_rm_verification_loaded) return;
	window.madhav_rm_verification_loaded = true;
	const ROLE = "Raw Material Verifier";
	const METHOD = "madhav.madhav.utils.rm_verification.";

	function setup(frm) {
		if (frm.doc.docstatus !== 0 || frm.is_new() || !frm.doc.madhav_rm_check_needed) return;
		if (frm.doc.madhav_rm_verified_by) return;
		frm.set_intro(
			__("Raw-material rows must be checked before Submit: a user with the role {0} opens this and clicks Verify.", [ROLE]),
			"orange"
		);
		if (!frappe.user.has_role(ROLE)) return;
		frm.add_custom_button(__("Verify"), () => open_dialog(frm));
	}

	function open_dialog(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Save the document first."));
			return;
		}
		frappe.call({
			method: METHOD + "rows_to_verify",
			args: { doctype: frm.doctype, name: frm.doc.name },
		}).then((r) => {
			const data = r.message || {};
			const rows = data.rows || [];
			const body = rows
				.map(
					(d) => `<tr>
						<td>${d.idx}</td>
						<td><b>${frappe.utils.escape_html(d.item_code)}</b></td>
						<td>${frappe.utils.escape_html(d.item_name || "")}</td>
						<td class="text-right">${format_number(d.qty)} ${frappe.utils.escape_html(d.uom || "")}</td>
						<td>${frappe.utils.escape_html(d.warehouse || "")}</td>
						<td>${d.needs_check ? __("To check") : __("From checked receipt {0}", [frappe.utils.escape_html(d.purchase_receipt || "")])}</td>
					</tr>`
				)
				.join("");
			const dialog = new frappe.ui.Dialog({
				title: __("Verify raw-material rows"),
				size: "large",
				fields: [
					{
						fieldtype: "HTML",
						options: `<p>${__("Check that each row has the right item code for the material received.")}</p>
							<table class="table table-bordered table-sm">
								<thead><tr>
									<th>${__("Row")}</th><th>${__("Item Code")}</th><th>${__("Item Name")}</th>
									<th class="text-right">${__("Qty")}</th><th>${__("Warehouse")}</th><th></th>
								</tr></thead>
								<tbody>${body}</tbody>
							</table>
							<p class="text-muted">${__("If an item code is wrong, do not verify: ask the person who made this to correct it.")}</p>`,
					},
				],
				primary_action_label: __("Items are correct: Verify"),
				primary_action() {
					dialog.hide();
					frappe.call({
						method: METHOD + "verify",
						args: { doctype: frm.doctype, name: frm.doc.name },
						freeze: true,
					}).then(() => {
						frappe.show_alert({ message: __("Verified"), indicator: "green" });
						frm.reload_doc();
					});
				},
			});
			dialog.show();
		});
	}

	["Purchase Receipt", "Purchase Invoice"].forEach((doctype) => {
		frappe.ui.form.on(doctype, { refresh: setup });
	});
})();
