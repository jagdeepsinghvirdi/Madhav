frappe.ui.form.on('Purchase Receipt', {

    onload: function(frm) {
        // set_series(frm);
        check_supplier_series_and_toggle_fields(frm);
    },
    supplier: function(frm) {
        check_supplier_series_and_toggle_fields(frm);
    }
});

function check_supplier_series_and_toggle_fields(frm) {
    if (!frm.doc.supplier) return;

    // Take first 3 letters of the supplier ID
    const prefix = frm.doc.supplier.substring(0, 3).toUpperCase();
    console.log("checking supplier prefix...", prefix);

    if (prefix === "RAW") {
        console.log("yes it's RAW");
        frm.set_df_property('weight_demand', 'hidden', 0);
        frm.set_df_property('weight_received', 'hidden', 0);
        frm.set_df_property('total_length_in_meter', 'hidden', 0);
    } else {
        console.log("not RAW");
        frm.set_df_property('weight_demand', 'hidden', 1);
        frm.set_df_property('weight_received', 'hidden', 1);
        frm.set_df_property('total_length_in_meter', 'hidden', 1);
    }

    frm.refresh_fields(['weight_demand', 'weight_received', 'total_length_in_meter']);
}


// frappe.ui.form.on('Purchase Receipt Item', {
//     pieces: function (frm, cdt, cdn) {
//         update_totals(frm);
//     },
//     average_length: function (frm, cdt, cdn) {
//         update_totals(frm);
//     },
//     rejected_qty: function (frm, cdt, cdn) {
//         update_totals(frm);
//     },
//     items_remove: function (frm, cdt, cdn) {
//         update_totals(frm);
//     }
// });

// frappe.ui.form.on('Purchase Receipt', {
//     weight_received: function(frm) {
//         update_totals(frm);
//     }
// });

// function update_totals(frm) {
//     let total_length = 0;

//     // Step 1: Calculate total_length_in_meter
//     frm.doc.items.forEach(item => {
//         let pieces = flt(item.pieces);
//         let avg_len = flt(item.average_length);

//         if (pieces && avg_len) {
//             total_length += pieces * avg_len;
//         }
//     });

//     frm.set_value("total_length_in_meter", total_length.toFixed(2));

//     // Step 2: Calculate section_weight from weight_received (in tonnes → kg)
//     let weight_received = flt(frm.doc.weight_received);  // in tonnes
//     let weight_received_kg = weight_received * 1000;

//     let section_weight = total_length > 0 ? weight_received_kg / total_length : 0;

//     // Step 3: Update each row
//     frm.doc.items.forEach(item => {
//         let pieces = flt(item.pieces);
//         let avg_len = flt(item.average_length);

//         // Calculate accepted_qty and set values
//         item.section_weight = section_weight.toFixed(2);

//         let accepted_qty_kg = pieces * avg_len * section_weight;
//         item.qty = (accepted_qty_kg / 1000).toFixed(4); // in tonnes

//         item.received_qty = flt(item.qty) + flt(item.rejected_qty);
//     });

//     frm.refresh_field("items");
// }



// MAD-256 (team, 21 Dec 2026): the Trading Division makes the Purchase Receipt straight from the
// Material Request the Sales Department raised for a Sales Order, without a Purchase Order.
// Get Items From > Material Request: rows of several requests, sizes and items ticked together;
// ticked rows stay ticked when the filters change. Server: madhav/madhav/utils/mr_receipt.py
frappe.ui.form.on("Purchase Receipt", {
    refresh(frm) {
        if (frm.doc.docstatus === 0 && !frm.doc.is_return) {
            frm.add_custom_button(__("Material Request"), () => madhav_mr_receipt_dialog(frm), __("Get Items From"));
        }
    },
});

function madhav_mr_receipt_dialog(frm) {
    const METHOD = "madhav.madhav.utils.mr_receipt.";
    const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
    const selected = new Map(); // Material Request Item -> row
    let shown = [];
    let timer = null;

    const d = new frappe.ui.Dialog({
        title: __("Get Items From Material Request"),
        size: "extra-large",
        fields: [
            { fieldtype: "Link", fieldname: "customer", label: __("Customer"), options: "Customer", change: () => reload() },
            { fieldtype: "Column Break" },
            {
                fieldtype: "Link", fieldname: "sales_order", label: __("Sales Order"), options: "Sales Order",
                get_query: () => ({ filters: { docstatus: 1, company: frm.doc.company } }),
                change: () => reload(),
            },
            { fieldtype: "Column Break" },
            { fieldtype: "Link", fieldname: "item_code", label: __("Item"), options: "Item", change: () => reload() },
            { fieldtype: "Column Break" },
            {
                fieldtype: "Link", fieldname: "material_request", label: __("Material Request"), options: "Material Request",
                get_query: () => ({ filters: { docstatus: 1, material_request_type: "Purchase", company: frm.doc.company } }),
                change: () => reload(),
            },
            { fieldtype: "Section Break" },
            { fieldtype: "HTML", fieldname: "rows_html" },
            { fieldtype: "Section Break", label: __("Selected") },
            { fieldtype: "HTML", fieldname: "selected_html" },
        ],
        primary_action_label: __("Get Items"),
        primary_action() {
            if (!selected.size) {
                frappe.msgprint(__("Tick the Material Request rows to receive."));
                return;
            }
            frappe.call({
                method: METHOD + "make_purchase_receipt",
                args: { mr_items: Array.from(selected.keys()), target_doc: frm.doc },
                freeze: true,
                freeze_message: __("Adding the rows..."),
                callback(r) {
                    if (r.exc || !r.message) return;
                    frappe.model.sync(r.message);
                    frm.dirty();
                    frm.refresh();
                    d.hide();
                },
            });
        },
    });

    function in_receipt() {
        return (frm.doc.items || []).map((row) => row.material_request_item).filter(Boolean);
    }

    function reload() {
        clearTimeout(timer);
        timer = setTimeout(load, 250);
    }

    function load() {
        const v = d.get_values(true) || {};
        frappe.call({
            method: METHOD + "pending_rows",
            args: {
                filters: {
                    company: frm.doc.company,
                    customer: v.customer,
                    sales_order: v.sales_order,
                    item_code: v.item_code,
                    material_request: v.material_request,
                },
                exclude_receipt: frm.is_new() ? null : frm.doc.name,
                exclude_rows: in_receipt(),
            },
            callback(r) {
                shown = r.message || [];
                render();
            },
        });
    }

    const header = () => `<tr>
            <th style="width:28px"><input type="checkbox" class="madhav-mr-all"></th>
            <th>${__("Customer Name")}</th><th>${__("Customer Order No")}</th><th>${__("Sales Order")}</th>
            <th>${__("Item Name")}</th><th class="text-right">${__("Length")}</th>
            <th class="text-right">${__("PCS")}</th><th class="text-right">${__("Weight")}</th>
            <th>${__("Material Request")}</th><th>${__("QC")}</th></tr>`;

    const line = (row, box) => `<tr>
            <td>${box}</td>
            <td>${esc(row.customer_name)}</td><td>${esc(row.po_no)}</td><td>${esc(row.sales_order)}</td>
            <td>${esc(row.item_name)} <span class="text-muted">${esc(row.item_code)}</span></td>
            <td class="text-right">${esc(flt(row.length_size))}</td>
            <td class="text-right">${esc(cint(row.pending_pieces))}</td>
            <td class="text-right">${esc(flt(row.pending_qty, 3))} ${esc(row.stock_uom)}</td>
            <td>${esc(row.material_request)}</td><td>${row.line_qc ? __("Yes") : __("No")}</td></tr>`;

    function render() {
        const table = shown.length
            ? `<div style="max-height:45vh;overflow:auto"><table class="table table-bordered table-condensed madhav-mr-rows">
                <thead>${header()}</thead><tbody>${shown
                    .map((row) => line(row, `<input type="checkbox" class="madhav-mr-row" data-name="${esc(row.name)}" ${selected.has(row.name) ? "checked" : ""}>`))
                    .join("")}</tbody></table></div>`
            : `<p class="text-muted">${__("No Material Request rows for an order line are left to receive with these filters.")}</p>`;
        d.fields_dict.rows_html.$wrapper.html(table);
        const $rows = d.fields_dict.rows_html.$wrapper;
        $rows.find(".madhav-mr-all")
            .prop("checked", shown.length && shown.every((row) => selected.has(row.name)))
            .on("change", function () {
                const on = $(this).prop("checked");
                shown.forEach((row) => (on ? selected.set(row.name, row) : selected.delete(row.name)));
                render();
            });
        $rows.find(".madhav-mr-row").on("change", function () {
            const name = $(this).attr("data-name");
            const row = shown.find((r) => r.name === name);
            if ($(this).prop("checked") && row) selected.set(name, row);
            else selected.delete(name);
            render_selected();
        });
        render_selected();
    }

    function render_selected() {
        const rows = Array.from(selected.values());
        const qty = rows.reduce((sum, row) => sum + flt(row.pending_qty), 0);
        const pcs = rows.reduce((sum, row) => sum + cint(row.pending_pieces), 0);
        const html = rows.length
            ? `<p>${__("{0} rows ticked: {1} pcs, {2}. They stay ticked when you change the filters.", [rows.length, pcs, flt(qty, 3)])}</p>
               <div style="max-height:25vh;overflow:auto"><table class="table table-bordered table-condensed">
               <thead>${header().replace('<input type="checkbox" class="madhav-mr-all">', "")}</thead><tbody>${rows
                    .map((row) => line(row, `<a class="madhav-mr-untick" data-name="${esc(row.name)}" title="${__("Remove")}">&times;</a>`))
                    .join("")}</tbody></table></div>`
            : `<p class="text-muted">${__("Nothing ticked yet.")}</p>`;
        d.fields_dict.selected_html.$wrapper.html(html);
        d.fields_dict.selected_html.$wrapper.find(".madhav-mr-untick").on("click", function () {
            selected.delete($(this).attr("data-name"));
            render();
        });
        d.set_primary_action(rows.length ? __("Get Items ({0})", [rows.length]) : __("Get Items"), d.primary_action);
    }

    d.show();
    load();
}
