// Team item 8 (16 Dec 2026): a submitted Blanket Order can be put On Hold, Closed and
// re-opened (Status menu). The change is saved with who and when (version history).
// An order On Hold or Closed is not offered on Purchase / Sales Orders and its
// Create buttons are taken away (the On Hold / Closed indicator comes from
// public/js_list/blanket_order_list.js). Logic: madhav.madhav.utils.blanket_order.
frappe.ui.form.on("Blanket Order", {
    refresh(frm) {
        if (frm.doc.docstatus !== 1 || !frappe.meta.has_field("Blanket Order", "madhav_status")) return;
        const status = frm.doc.madhav_status || "Open";

        const set_status = (new_status, question) => {
            frappe.confirm(question, () => {
                frappe.call({
                    method: "madhav.madhav.utils.blanket_order.set_blanket_order_status",
                    args: { name: frm.doc.name, status: new_status },
                    freeze: true,
                    callback: () => frm.reload_doc(),
                });
            });
        };

        if (status === "Open") {
            frm.add_custom_button(__("Hold"), () =>
                set_status("On Hold", __("Put Blanket Order {0} on hold? It will not be offered on new orders until it is re-opened.", [frm.doc.name]))
            , __("Status"));
            frm.add_custom_button(__("Close"), () =>
                set_status("Closed", __("Close Blanket Order {0}? It will not be offered on new orders until it is re-opened.", [frm.doc.name]))
            , __("Status"));
        } else {
            frm.add_custom_button(__("Re-open"), () =>
                set_status("Open", __("Re-open Blanket Order {0}?", [frm.doc.name]))
            , __("Status"));
            // ERPNext's refresh (which runs before this one) adds the Create buttons.
            ["Purchase Order", "Sales Order", "Quotation"].forEach((label) =>
                frm.remove_custom_button(__(label), __("Create"))
            );
        }
    },
});

// MAD-247 (team feedback 23, 24 Dec 2026): the way to the price list of processing charges, for the supplier.
frappe.ui.form.on("Blanket Order", {
    refresh(frm) {
        if (frm.doc.blanket_order_type !== "Purchasing" || !frm.doc.supplier) return;
        if (!frappe.model.can_read("Trading Processing Charge")) return;
        frm.add_custom_button(__("Processing Charges"), () =>
            frappe.set_route("List", "Trading Processing Charge", { supplier: frm.doc.supplier, disabled: 0 })
        );
    },
});
