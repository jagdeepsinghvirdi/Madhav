frappe.ui.form.on("Purchase Order", {
    setup: function(frm) {
        madhav_set_blanket_order_queries(frm);
    },
    onload: function(frm) {
        // ERPNext sets the item rows' query in its own setup, which runs after this
        // file's setup: set ours again here.
        madhav_set_blanket_order_queries(frm);
    },
    blanket_order: function(frm){
        madhav_set_blanket_order_queries(frm);
    },
    cost_center: function (frm) {
        update_taxes_fields(frm);
    },
    branch: function (frm) {
        update_taxes_fields(frm);
    },
    validate(frm) {
        update_taxes_fields(frm);
    },
    refresh: function (frm) {
    // MAD-243: what Create > Purchase Order left out of the Material Request
    // (the message dialog is closed when the new order opens).
    const mr_note = frm.is_new() && frm.doc.__onload && frm.doc.__onload.madhav_mr_note;
    if (mr_note) {
        // A refused Save refreshes the form without clearing its notes: show the note once.
        const flat = (s) => String(s || "").replace(/\s+/g, "");
        const text = flat($("<div>").html(mr_note).text());
        const shown = $(frm.wrapper).find(".form-message").toArray()
            .some((el) => flat(el.textContent).includes(text));
        if (!shown) frm.set_intro(mr_note, "blue");
    }
    if (frm.doc.docstatus === 0) {
        frm.add_custom_button(__('Blanket Order'), function () {
            erpnext.utils.map_current_doc({
                method: "madhav.doc_events.purchase_order.make_purchase_order_from_blanket",
                source_doctype: "Blanket Order",
                target: frm,
                setters: {
                    supplier: frm.doc.supplier || undefined,
                    company: frm.doc.company,
                },
                allow_child_item_selection: true,
                child_fieldname: "items",
                child_columns: ["item_code", "item_name", "qty", "ordered_qty", "rate"],
                get_query: function () {
                    return {
                        query: "madhav.doc_events.purchase_order.get_blanket_order_items",
                        filters: {
                            supplier: frm.doc.supplier,
                            company: frm.doc.company
                        }
                    };
                }
            });
        }, __('Get Items From'));
    }
}

});
// Team item 7 (16 Dec 2026): the trading team knows a Blanket Order by its rate, so both
// drop-downs (the order's "Against Blanket Order" field and the item rows' Blanket Order)
// show the rate, the end date and the supplier.
function madhav_set_blanket_order_queries(frm) {
    frm.set_query("blanket_order", function () {
        return {
            query: "madhav.madhav.utils.blanket_order.blanket_order_query",
            filters: {
                blanket_order_type: "Purchasing",
                party: frm.doc.supplier,
            },
        };
    });
    frm.set_query("blanket_order", "items", function (doc, cdt, cdn) {
        const row = locals[cdt][cdn];
        return {
            query: "madhav.madhav.utils.blanket_order.blanket_order_query",
            filters: {
                blanket_order_type: "Purchasing",
                party: doc.supplier,
                company: doc.company,
                item: row.item_code,
            },
        };
    });
}

function update_taxes_fields(frm) {
    if (!frm.doc.taxes) return;

    frm.doc.taxes.forEach(row => {
        if (frm.doc.cost_center) {
            row.cost_center = frm.doc.cost_center;
        }

        // If you have branch field in taxes table
        if (frm.doc.branch && row.branch !== undefined) {
            row.branch = frm.doc.branch;
        }
    });

    frm.refresh_field('taxes');
}
