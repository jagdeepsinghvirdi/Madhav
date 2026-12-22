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

// MAD-247 (team, 22 Dec 2026): the ingot rate is on the Blanket Order, the processing charge
// (Trading Processing Charge: supplier, grade, section, size) is added on the Purchase Receipt.
// Get Items From > Blanket Order: tick one or more orders; each receipt row without a Purchase
// Order gets one, with its rate shown before it is applied.
// Server: madhav/madhav/utils/blanket_receipt.py
frappe.ui.form.on("Purchase Receipt", {
    refresh(frm) {
        if (frm.doc.docstatus === 0 && !frm.doc.is_return && frappe.model.can_read("Blanket Order")) {
            frm.add_custom_button(__("Blanket Order"), () => madhav_blanket_receipt_dialog(frm), __("Get Items From"));
        }
    },
});

function madhav_blanket_receipt_dialog(frm) {
    if (!frm.doc.supplier) {
        frappe.msgprint(__("Choose the Supplier first."));
        return;
    }
    const METHOD = "madhav.madhav.utils.blanket_receipt.";
    const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
    const money = (v) => (v == null ? "" : format_number(flt(v), null, 2));
    const choices = {}; // receipt row name -> Blanket Order line ("" for none), chosen by hand or already on the row
    const ticked = new Set();
    let lines = [];
    let request = 0;

    (frm.doc.items || []).forEach((row) => {
        if (row.madhav_blanket_order_item) {
            choices[row.name] = row.madhav_blanket_order_item;
            ticked.add(row.madhav_blanket_order_item);
        }
    });

    const d = new frappe.ui.Dialog({
        title: __("Get Items From Blanket Order: {0}", [frm.doc.supplier_name || frm.doc.supplier]),
        size: "extra-large",
        fields: [
            { fieldtype: "HTML", fieldname: "orders_html" },
            { fieldtype: "Section Break", label: __("Rate of each receipt row") },
            { fieldtype: "HTML", fieldname: "rows_html" },
        ],
        primary_action_label: __("Apply"),
        primary_action() {
            // nothing ticked is allowed only to take the Blanket Orders off the rows again
            if (!ticked.size && !(frm.doc.items || []).some((row) => row.madhav_blanket_order)) {
                frappe.msgprint(__("Tick the Blanket Orders to receive against."));
                return;
            }
            frappe.call({
                method: METHOD + "apply",
                args: args(),
                freeze: true,
                freeze_message: __("Making the rates..."),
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

    const args = () => ({ doc: frm.doc, lines: Array.from(ticked), choices: choices });

    function load() {
        frappe.call({
            method: METHOD + "open_lines",
            args: {
                supplier: frm.doc.supplier,
                company: frm.doc.company,
                posting_date: frm.doc.posting_date,
                exclude_receipt: frm.is_new() ? null : frm.doc.name,
                keep: Array.from(ticked),
            },
            callback(r) {
                lines = r.message || [];
                const open = new Set(lines.map((line) => line.name));
                // an order put On Hold or Closed since is no longer offered
                Array.from(ticked).forEach((name) => open.has(name) || ticked.delete(name));
                Object.keys(choices).forEach((row) => open.has(choices[row]) || delete choices[row]);
                render_orders();
                refresh_rows();
            },
        });
    }

    function render_orders() {
        const $wrapper = d.fields_dict.orders_html.$wrapper;
        if (!lines.length) {
            $wrapper.html(`<p class="text-muted">${__("This supplier has no open Blanket Order with a balance (On Hold and Closed orders are not listed).")}</p>`);
            return;
        }
        $wrapper.html(`<div style="max-height:35vh;overflow:auto"><table class="table table-bordered table-condensed">
            <thead><tr><th style="width:28px"></th><th>${__("Blanket Order")}</th><th>${__("From")}</th><th>${__("To")}</th>
            <th>${__("Item")}</th><th class="text-right">${__("Ingot Rate")}</th><th class="text-right">${__("Qty")}</th>
            <th class="text-right">${__("Ordered / Received")}</th><th class="text-right">${__("Balance")}</th>
            <th class="text-right">${__("On Draft Receipts")}</th></tr></thead><tbody>${lines
                .map((line) => `<tr>
                    <td><input type="checkbox" class="madhav-bo-line" data-name="${esc(line.name)}" ${ticked.has(line.name) ? "checked" : ""}></td>
                    <td>${esc(line.parent)}</td><td>${esc(frappe.datetime.str_to_user(line.from_date))}</td>
                    <td>${esc(frappe.datetime.str_to_user(line.to_date))}${line.ended ? ` <span class="text-warning">${__("ended")}</span>` : ""}</td>
                    <td>${esc(line.item_name)} <span class="text-muted">${esc(line.item_code)}</span></td>
                    <td class="text-right"><b>${money(line.rate)}</b></td>
                    <td class="text-right">${line.no_limit ? __("No limit") : esc(flt(line.qty, 3))}</td>
                    <td class="text-right">${esc(flt(line.ordered_qty, 3))}</td>
                    <td class="text-right">${line.no_limit ? "" : esc(flt(line.balance, 3))}</td>
                    <td class="text-right">${line.draft_qty ? esc(line.draft_qty) : ""}</td></tr>`)
                .join("")}</tbody></table></div>`);
        $wrapper.find(".madhav-bo-line").on("change", function () {
            const name = $(this).attr("data-name");
            if ($(this).prop("checked")) {
                ticked.add(name);
            } else {
                ticked.delete(name);
                Object.keys(choices).forEach((row) => choices[row] === name && delete choices[row]);
            }
            refresh_rows();
        });
    }

    function refresh_rows() {
        const mine = ++request;
        frappe.call({
            method: METHOD + "preview",
            args: args(),
            callback(r) {
                if (mine === request && r.message) render_rows(r.message);
            },
        });
    }

    function render_rows(plan) {
        const chosen = lines.filter((line) => ticked.has(line.name));
        const options = (selected) =>
            [`<option value="">${__("None")}</option>`]
                .concat(chosen.map((line) => `<option value="${esc(line.name)}" ${line.name === selected ? "selected" : ""}>${esc(line.parent)} · ${money(line.rate)}</option>`))
                .join("");
        const table = plan.rows.length
            ? `<div style="max-height:40vh;overflow:auto"><table class="table table-bordered table-condensed">
                <thead><tr><th>#</th><th>${__("Item")}</th><th class="text-right">${__("Qty")}</th><th>${__("Blanket Order")}</th>
                <th class="text-right">${__("Ingot Rate")}</th><th class="text-right">${__("Processing Charge")}</th>
                <th class="text-right">${__("Rate")}</th><th class="text-right">${__("Rate Now")}</th></tr></thead><tbody>${plan.rows
                    .map((row) => `<tr>
                        <td>${esc(row.idx)}</td><td>${esc(row.item_name)} <span class="text-muted">${esc(row.item_code)}</span></td>
                        <td class="text-right">${esc(flt(row.qty, 3))} ${esc(row.uom)}</td>
                        <td><select class="form-control input-xs madhav-bo-choice" data-name="${esc(row.name)}">${options(row.line)}</select></td>
                        <td class="text-right">${row.line ? money(row.ingot) : ""}</td>
                        ${row.reason
                            ? `<td colspan="2" class="text-danger">${__("No charge: {0}. The rate is left as it is.", [esc(row.reason)])}</td>`
                            : `<td class="text-right">${row.line ? "+ " + money(row.charge) : ""}</td><td class="text-right"><b>${row.line ? money(row.rate) : ""}</b></td>`}
                        <td class="text-right text-muted">${money(row.current_rate)}</td></tr>`)
                    .join("")}</tbody></table></div>`
            : `<p class="text-muted">${__("The receipt has no rows yet that are not from a Purchase Order. Add what was received (for example Get Items From > Material Request), then choose the Blanket Orders.")}</p>`;
        const notes = plan.added
            .map((x) => __("A row will be added: {0}, {1}, balance {2}.", [esc(x.item_name), esc(x.order), esc(x.qty)]))
            .concat(plan.unused.map((order) => __("{0} is ticked but no row uses it.", [esc(order)])));
        if (plan.order_rows) notes.push(__("{0} rows from a Purchase Order are not changed.", [plan.order_rows]));
        d.fields_dict.rows_html.$wrapper.html(
            table + (notes.length ? `<p class="text-muted">${notes.join("<br>")}</p>` : "") +
            `<p class="text-muted">${__("Processing charges are in the list")}
                <a href="/app/trading-processing-charge?supplier=${encodeURIComponent(frm.doc.supplier)}" target="_blank">${__("Trading Processing Charge")}</a>.</p>`
        );
        d.fields_dict.rows_html.$wrapper.find(".madhav-bo-choice").on("change", function () {
            choices[$(this).attr("data-name")] = $(this).val();
            refresh_rows();
        });
    }

    d.show();
    load();
}
