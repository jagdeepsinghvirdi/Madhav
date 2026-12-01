// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Stock Upload", {
    setup: function (frm) {
        // Cancelling the upload cancels its reservations and its Material Receipt
        // itself; the form's Cancel All must not cancel the reservations first.
        frm.ignore_doctypes_on_cancel_all = ["Stock Reservation Entry", "Stock Entry"];
    },

    read_file: function (frm) {
        if (!frm.doc.upload_file) {
            frappe.msgprint(__("Please attach the file first."));
            return;
        }
        const read = () => frm.call("read_file").then((r) => {
            frm.reload_doc();
            frappe.show_alert({ message: __("{0} rows read. Check the Result column, then Submit.", [r.message]), indicator: "green" });
        });
        if (frm.is_dirty() || frm.is_new()) {
            frm.save().then(read);
        } else {
            read();
        }
    },

    refresh: function (frm) {
        frm.set_query("for_mill_warehouse", () => ({ filters: { company: frm.doc.company, is_group: 0 } }));
        if (frm.doc.stock_entry) {
            frm.add_custom_button(__("Stock Entry"), () => frappe.set_route("Form", "Stock Entry", frm.doc.stock_entry), __("View"));
            frm.add_custom_button(__("Reservations"), () => frappe.set_route("List", "Stock Reservation Entry",
                { from_voucher_type: "Stock Upload", from_voucher_no: frm.doc.name }), __("View"));
        }
        if (frm.doc.docstatus === 1 && flt(frm.doc.for_mill_qty) > 0) {
            frm.add_custom_button(__("Rows sent to For Mill"), () => frappe.set_route("query-report", "Stock Upload For Mill",
                { stock_upload: frm.doc.name }), __("View"));
        }
        if (frm.doc.__onload && frm.doc.__onload.queued) {
            frm.dashboard.set_headline_alert(
                frm.doc.docstatus === 0
                    ? __("Submitting in the background. The form updates when it is done.")
                    : __("Cancelling in the background. The form updates when it is done."),
                "blue"
            );
        } else if (frm.doc.docstatus === 0 && frm.doc.error_rows) {
            frm.dashboard.set_headline_alert(
                __("{0} rows have errors. Correct them (or the file and Read File again) before Submit.", [frm.doc.error_rows]),
                "red"
            );
        }
    },
});
