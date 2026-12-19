// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Stock Upload", {
    setup: function (frm) {
        // Cancelling the upload cancels its reservations and its Material Receipt
        // itself; the form's Cancel All must not cancel the reservations first.
        frm.ignore_doctypes_on_cancel_all = ["Stock Reservation Entry", "Stock Entry"];
    },

    onload: function (frm) {
        // Amend copies every field: drop what the cancelled upload's Submit
        // filled in, or Save refuses the cancelled Material Receipt.
        if (frm.is_new() && frm.doc.amended_from) {
            frm.doc.stock_entry = null;
            (frm.doc.items || []).forEach((row) => {
                row.batch_no = row.for_mill_batch_no = row.stock_reservation_entry = null;
            });
        }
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
        frm.set_query("difference_account", () => ({ filters: { company: frm.doc.company, is_group: 0 } }));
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
            // No Submit / Cancel while the job is waiting or running.
            frm.disable_save();
            frm.page.clear_secondary_action();
            // Reload until the job is done: the live update after the job
            // does not always reach the form.
            clearTimeout(frm.__stock_upload_poll);
            frm.__stock_upload_poll = setTimeout(() => {
                if (cur_frm === frm && !frm.is_dirty()) frm.reload_doc();
            }, 10000);
            frm.dashboard.set_headline_alert(
                frm.doc.docstatus === 0
                    ? __("Submitting in the background. The form updates when it is done.")
                    : __("Cancelling in the background. The form updates when it is done."),
                "blue"
            );
        } else if (frm.doc.__onload && frm.doc.__onload.failed) {
            // The background Submit / Cancel failed; Frappe only leaves a comment.
            frm.dashboard.set_headline_alert(
                __("The background {0} failed: {1}", [
                    frm.doc.docstatus === 0 ? __("Submit") : __("Cancel"),
                    frm.doc.__onload.failed,
                ]),
                "red"
            );
        } else if (frm.doc.docstatus === 0 && frm.doc.error_rows) {
            frm.dashboard.set_headline_alert(
                __("{0} rows have errors. Correct them (or the file and Read File again) before Submit.", [frm.doc.error_rows]),
                "red"
            );
        }
    },
});
