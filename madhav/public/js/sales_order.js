frappe.ui.form.on('Sales Order', {
    setup(frm) {
        // Audit 8 Dec 2026 (MAD-172): Create > Work Order was never used (every Work Order
        // comes from a Production Plan), and its sync would give every Work Order of the item,
        // Completed ones too, the last line's pieces and length. Work Orders come from the plan.
        // ERPNext adds the button in its own refresh, which runs after this file's refresh;
        // Frappe runs cscript.custom_refresh after both.
        frm.cscript.custom_refresh = () => frm.remove_custom_button(__("Work Order"), __("Create"));
    },
    cost_center: function(frm) {
        update_taxes_fields(frm);
    },
    branch: function(frm) {
        update_taxes_fields(frm);
    },

    refresh(frm) {
        madhav_confirm_close_with_reserved_stock(frm);
        frm.remove_custom_button(__("Update Items"));

		// Add custom button
		frm.add_custom_button(__("Update Items"), () => {
			madhav_update_sales_items({ frm: frm });
		});
        frm.remove_custom_button(__('Material Request'), __('Create'));

        frm.add_custom_button(
            __('Material Request'),
            () => frm.events.make_material_request(frm),
            __('Create')
        );

        frm.remove_custom_button(__('Purchase Order'), __('Create'));
        frm.add_custom_button(
            __("Purchase Order"),
            () => frm.events.make_purchase_order(frm),
            __("Create")
        );

        // Stock Reservation > Reserve button should only be visible if the SO has unreserved stock and no Pick List is created against the SO.
        if (
            frm.doc.docstatus === 1 &&
            frm.doc.__onload &&
            frm.doc.__onload.has_unreserved_stock &&
            flt(frm.doc.per_picked) === 0
        ) {
            frm.remove_custom_button(__("Reserve"), __("Stock Reservation"));
            frm.add_custom_button(
                __("Reserve"),
                () => frm.events.create_stock_reservation_entries(frm),
                __("Stock Reservation")
            );
        }
    },
    make_purchase_order(frm) {

        // ✅ FIX: this.frm → frm
        let pending_items = frm.doc.items.some((item) => {
            const effective_stock_qty =
                flt(item.stock_qty) - flt(item.stock_reserved_qty || 0);

            const pending_qty =
                effective_stock_qty -
                frm.cscript.get_ordered_qty(item, frm.doc);
            return pending_qty > 0;
        });

        if (!pending_items) {
            frappe.throw({
                message: __("Purchase Order already created for all Sales Order items"),
                title: __("Note"),
            });
        }

        var dialog = new frappe.ui.Dialog({
            title: __("Select Items"),
            size: "large",
            fields: [
                {
                    fieldtype: "Check",
                    label: __("Against Default Supplier"),
                    fieldname: "against_default_supplier",
                    default: 0,
                },
                {
                    fieldname: "items_for_po",
                    fieldtype: "Table",
                    label: __("Select Items"),
                    fields: [
                        { fieldtype: "Data", fieldname: "item_code", label: __("Item"), read_only: 1, in_list_view: 1 },
                        { fieldtype: "Data", fieldname: "item_name", label: __("Item name"), read_only: 1, in_list_view: 1 },
                        { fieldtype: "Float", fieldname: "pending_qty", label: __("Pending Qty"), read_only: 1, in_list_view: 1 },
                        { fieldtype: "Link", fieldname: "uom", label: __("UOM"), options: "UOM", read_only: 1, in_list_view: 1 },
                        { fieldtype: "Data", fieldname: "supplier", label: __("Supplier"), read_only: 1, in_list_view: 1 },
                    ],
                },
            ],

            primary_action_label: __("Create Purchase Order"),
            primary_action: (args) => {

                let selected_items = dialog.fields_dict.items_for_po.grid
                    .get_selected_children()
                    .filter(row => {
                        let so_item = frm.doc.items.find(d => d.name === row.name);
                        return so_item && !so_item.is_manufacture;
                    });
                if (!selected_items.length) {
                    frappe.throw({
                        message: "Please select Items from the Table",
                        title: __("Items Required"),
                        indicator: "blue",
                    });
                }

                dialog.hide();

                var method = args.against_default_supplier
                    ? "make_purchase_order_for_default_supplier"
                    : "make_purchase_order";

                return frappe.call({
                    method: "madhav.api." + method,
                    freeze_message: __("Creating Purchase Order ..."),
                    args: {
                        source_name: frm.doc.name,
                        selected_items: selected_items,
                    },
                    freeze: true,
                    callback: function (r) {
                        if (!r.exc) {
                            if (!args.against_default_supplier) {
                                frappe.model.sync(r.message);
                                frappe.set_route("Form", r.message.doctype, r.message.name);
                            } else {
                                frappe.route_options = {
                                    sales_order: frm.doc.name,
                                };
                                frappe.set_route("List", "Purchase Order");
                            }
                        }
                    },
                });
            },
        });

        dialog.fields_dict["against_default_supplier"].df.onchange = () => set_po_items_data();

        const set_po_items_data = () => {

            let against_default_supplier = dialog.get_value("against_default_supplier");

            let po_items = [];

            frm.doc.items.forEach((d) => {

                if (d.is_manufacture) return;

                let ordered_qty =
                    frm.cscript.get_ordered_qty(d, frm.doc);

                let effective_stock_qty =
                    flt(d.stock_qty) - flt(d.stock_reserved_qty || 0);

                let pending_qty =
                    (effective_stock_qty - ordered_qty) /
                    flt(d.conversion_factor);

                if (pending_qty > 0) {
                    po_items.push({
                        name: d.name,
                        item_name: d.item_name,
                        item_code: d.item_code,
                        pending_qty: pending_qty,
                        uom: d.uom,
                        supplier: d.supplier,
                    });
                }
            });

            if (against_default_supplier) {
                po_items = po_items.filter(d => d.supplier);
            }

            // ✅ overwrite grid data completely
            dialog.fields_dict.items_for_po.df.data = po_items;
            dialog.get_field("items_for_po").refresh();

            // ✅ select ONLY visible rows
            dialog.wrapper
                .find(".grid-heading-row .grid-row-check")
                .prop("checked", true)
                .trigger("click");
        };

        set_po_items_data();
        dialog.get_field("items_for_po").grid.only_sortable();
        dialog.get_field("items_for_po").refresh();
        dialog.show();
    },
    
    create_stock_reservation_entries(frm) {
        const dialog = new frappe.ui.Dialog({
            title: __("Stock Reservation"),
            size: "extra-large",
            fields: [
                {
                    fieldname: "set_warehouse",
                    fieldtype: "Link",
                    label: __("Set Warehouse"),
                    options: "Warehouse",
                    default: frm.doc.set_warehouse,
                    get_query: () => {
                        return {
                            filters: [["Warehouse", "is_group", "!=", 1]],
                        };
                    },
                    onchange: () => {
                        if (dialog.get_value("set_warehouse")) {
                            dialog.fields_dict.items.df.data.forEach((row) => {
                                row.warehouse = dialog.get_value("set_warehouse");
                            });
                            dialog.fields_dict.items.grid.refresh();

                        }
                    },
                },
                { fieldtype: "Column Break" },
                {
                    fieldname: "add_item",
                    fieldtype: "Link",
                    label: __("Add Item"),
                    options: "Sales Order Item",
                    get_query: () => {
                        return {
                            query: "erpnext.controllers.queries.get_filtered_child_rows",
                            filters: {
                                parenttype: frm.doc.doctype,
                                parent: frm.doc.name,
                                reserve_stock: 1,
                            },
                        };
                    },
                    onchange: () => {
                        let sales_order_item = dialog.get_value("add_item");

                        if (sales_order_item) {
                            frm.doc.items.forEach((item) => {
                                if (item.name === sales_order_item) {
                                    let unreserved_qty =
                                        (flt(item.stock_qty) -
                                            (item.stock_reserved_qty
                                                ? flt(item.stock_reserved_qty)
                                                : flt(item.delivered_qty) * flt(item.conversion_factor))) /
                                        flt(item.conversion_factor);

                                    if (unreserved_qty > 0) {
                                        dialog.fields_dict.items.df.data.forEach((row) => {
                                            if (row.sales_order_item === sales_order_item) {
                                                unreserved_qty -= row.qty_to_reserve;
                                            }
                                        });
                                    }

                                    frappe.db.get_value("Item", item.item_code, "weight_per_meter").then((r) => {
                                        dialog.fields_dict.items.df.data.push({
                                            __checked: 1,
                                            sales_order_item: item.name,
                                            item_code: item.item_code,
                                            item_name: item.item_name,
                                            warehouse: dialog.get_value("set_warehouse") || item.warehouse,
                                            length_size: item.length_size,
                                            pieces: madhav_pieces_to_reserve(item, Math.max(unreserved_qty, 0)),
                                            total_length: flt(item.pieces) * flt(item.length_size),
                                            section_weight: flt(r.message.weight_per_meter),
                                            max_section_weight: null,
                                            qty_to_reserve: Math.max(unreserved_qty, 0),
                                        });
                                        dialog.fields_dict.items.grid.refresh();
                                        dialog.set_value("add_item", undefined);
                                    });
                                }
                            });
                        }
                    },
                },
                {
                    fieldtype: "Section Break",
                    label: __("Selection Details"),
                },

                {
                    fieldtype: "Section Break",
                    label: __("Items to Reserve"),
                },
                {
                    fieldname: "items",
                    fieldtype: "Table",
                    label: __("Items to Reserve"),
                    allow_bulk_edit: false,
                    cannot_add_rows: true,
                    cannot_delete_rows: true,
                    data: [],
                    fields: [

                        {
                            fieldname: "sales_order_item",
                            fieldtype: "Link",
                            label: __("SO Item"),
                            options: "Sales Order Item",
                            read_only: 1,
                            in_list_view: 0,
                        },
                        {
                            fieldname: "item_code",
                            fieldtype: "Link",
                            label: __("Item Code"),
                            options: "Item",
                            read_only: 1,
                            in_list_view: 1,
                            columns: 2
                        },
                        {
                            fieldname: "item_name",
                            fieldtype: "Data",
                            label: __("Item Name"),
                            read_only: 1,
                            in_list_view: 1,
                            columns: 1
                        },
                        {
                            fieldname: "warehouse",
                            fieldtype: "Link",
                            label: __("Warehouse"),
                            options: "Warehouse",
                            in_list_view: 1,
                            columns: 1
                        },
                        {
                            fieldname: "length_size",
                            fieldtype: "Float",
                            label: __("Length"),
                            in_list_view: 1,
                            columns: 1
                        },
                        {
                            fieldname: "pieces",
                            fieldtype: "Float",
                            label: __("Pieces to Reserve"),
                            read_only: 1,
                            in_list_view: 1,
                            columns: 1
                        },
                        {
                            fieldname: "section_weight",
                            fieldtype: "Float",
                            label: __("Section Weight"),
                            in_list_view: 1,
                            columns: 1
                        },
                        {
                            fieldname: "qty_to_reserve",
                            fieldtype: "Float",
                            label: __("Qty"),
                            reqd: 1,
                            in_list_view: 1,
                            columns: 1
                        }
                    ]
                }
            ],
            primary_action_label: __("Reserve Stock"),
            primary_action: () => {
                var data = { items: dialog.fields_dict.items.grid.get_selected_children() };

                if (data.items && data.items.length > 0) {
                    // Team feedback 9 (4 Dec 2026), point 1: Reserve takes only
                    // the exact ordered length. When that is not enough, the
                    // user ticks batches of other lengths; nothing else is
                    // taken. Closing the list or "Only exact length" reserves
                    // just the exact length. Team feedback 11, 1.3: an F/L /
                    // T/L line takes nothing by itself; the list opens with every
                    // free batch (team feedback 12, MAD-181: no length range).
                    const reserve = (picks) => {
                        const items = data.items.map((row) =>
                            Object.assign({}, row, {
                                min_length: null,
                                max_length: null,
                                picked_batches: picks[row.sales_order_item] || [],
                            })
                        );
                        frappe.call({
                            method: "madhav.api.create_stock_reservation_entries",
                            args: {
                                source_name: frm.doc.name,
                                items_details: items,
                            },
                            freeze: true,
                            freeze_message: __("Reserving Stock..."),
                            callback: (r) => {
                                dialog.hide();
                                frm.reload_doc();
                            },
                        });
                    };

                    frappe.call({
                        method: "madhav.api.preview_stock_reservation",
                        args: {
                            source_name: frm.doc.name,
                            items_details: data.items,
                        },
                        freeze: true,
                        freeze_message: __("Checking stock..."),
                        callback: (r) => {
                            const ask = (r.message || []).filter((row) => row.needs_pick);
                            if (!ask.length) {
                                reserve({});
                                return;
                            }
                            // F/L / T/L rows with nothing ticked reserve nothing: when
                            // that leaves no row at all, don't call the server.
                            const pick_only = (r.message || []).filter((row) => cint(row.pick_only))
                                .map((row) => row.sales_order_item);
                            madhav_pick_other_lengths(ask, (picks) => {
                                const left = data.items.filter((row) => !pick_only.includes(row.sales_order_item)
                                    || (picks[row.sales_order_item] || []).length);
                                if (!left.length) return;
                                reserve(picks);
                            });
                        },
                    });
                } else {
                    frappe.msgprint(__("Please select items to reserve."));
                }
            },
        }); // This closes the frappe.ui.Dialog constructor

        // Store all eligible items initially
        const all_eligible_items = [];
        const item_codes = [...new Set(frm.doc.items.filter(i => i.reserve_stock).map((i) => i.item_code))];

        if (item_codes.length === 0) {
            dialog.fields_dict.items.df.data = all_eligible_items;
            dialog.fields_dict.items.grid.refresh();
            dialog.show();
            return;
        }

        frappe.call({
            method: "frappe.client.get_list",
            args: {
                doctype: "Item",
                filters: { name: ["in", item_codes] },
                fields: ["name", "weight_per_meter"],
            },
            callback: (r) => {
                const weights = {};
                (r.message || []).forEach((item) => {
                    weights[item.name] = flt(item.weight_per_meter);
                });

                frm.doc.items.forEach((item) => {
                    if (item.reserve_stock) {
                        let unreserved_qty =
                            (flt(item.stock_qty) -
                                (item.stock_reserved_qty
                                    ? flt(item.stock_reserved_qty)
                                    : flt(item.delivered_qty) * flt(item.conversion_factor))) /
                            flt(item.conversion_factor);

                        if (unreserved_qty > 0) {
                            all_eligible_items.push({
                                __checked: 1,
                                sales_order_item: item.name,
                                item_code: item.item_code,
                                item_name: item.item_name,
                                warehouse: item.warehouse,
                                length_size: item.length_size,
                                pieces: madhav_pieces_to_reserve(item, unreserved_qty),
                                total_length: flt(item.pieces) * flt(item.length_size),
                                section_weight: flt(weights[item.item_code] || 0),
                                max_section_weight: null,
                                qty_to_reserve: unreserved_qty,
                            });
                        }
                    }
                });

                all_eligible_items.sort((a, b) => {
                    return flt(a.length_size) - flt(b.length_size);
                });
                dialog.fields_dict.items.df.data = all_eligible_items;
                dialog.fields_dict.items.grid.refresh();
                dialog.show();
            },
        });
    },
    make_material_request(frm) {
        frappe.model.open_mapped_doc({
            method: "madhav.api.make_material_request",
            frm: frm,
        });
    },
    async validate(frm) {
        await madhav_mark_weight_only_rows(frm);
        update_taxes_fields(frm);
        if (frm.is_new()) {  // Only set if new
            if (frm.doc.company === "MADHAV UDYOG PRIVATE LIMITED") {
                frm.set_value("naming_series", "MU-SO.YY.-");
            } else if (frm.doc.company === "MADHAV STELCO PRIVATE LIMITED") {
                frm.set_value("naming_series", "MS-SO.YY.-");
            }
        }
    },
    make_work_order(frm) {
        frm.call({
            method: "erpnext.selling.doctype.sales_order.sales_order.get_work_order_items",
            args: {
                sales_order: frm.docname,
            },
            freeze: true,
            callback: function (r) {
                if (!r.message) {
                    frappe.msgprint({
                        title: __("Work Order not created"),
                        message: __("No Items with Bill of Materials to Manufacture"),
                        indicator: "orange",
                    });
                    return;
                } else {
                    const fields = [
                        {
                            label: __("Items"),
                            fieldtype: "Table",
                            fieldname: "items",
                            description: __("Select BOM and Qty for Production"),
                            fields: [
                                {
                                    fieldtype: "Read Only",
                                    fieldname: "item_code",
                                    label: __("Item Code"),
                                    in_list_view: 1,
                                },
                                {
                                    fieldtype: "Link",
                                    fieldname: "bom",
                                    options: "BOM",
                                    reqd: 1,
                                    label: __("Select BOM"),
                                    in_list_view: 1,
                                    get_query: function (doc) {
                                        return { filters: { item: doc.item_code } };
                                    },
                                },
                                {
                                    fieldtype: "Float",
                                    fieldname: "pending_qty",
                                    reqd: 1,
                                    label: __("Qty"),
                                    in_list_view: 1,
                                },
                                {
                                    fieldtype: "Data",
                                    fieldname: "sales_order_item",
                                    reqd: 1,
                                    label: __("Sales Order Item"),
                                    hidden: 1,
                                },
                            ],
                            data: r.message,
                            get_data: () => {
                                return r.message;
                            },
                        },
                    ];
                    var d = new frappe.ui.Dialog({
                        title: __("Select Items to Manufacture"),
                        fields: fields,
                        primary_action: function () {
                            var data = { items: d.fields_dict.items.grid.get_selected_children() };
                            if (!data.items.length) {
                                frappe.throw(__("Please select atleast one item to continue"));
                            }
                            frm.call({
                                method: "make_work_orders",
                                args: {
                                    items: data,
                                    company: frm.doc.company,
                                    sales_order: frm.docname,
                                    project: frm.project,
                                },
                                freeze: true,
                                callback: function (r) {
                                    if (r.message) {
                                        frappe.msgprint({
                                            message: __("Work Orders Created: {0}", [
                                                r.message
                                                    .map(function (d) {
                                                        return repl(
                                                            '<a href="/app/work-order/%(name)s">%(name)s</a>',
                                                            { name: d }
                                                        );
                                                    })
                                                    .join(", "),
                                            ]),
                                            indicator: "green",
                                        });
                                        frappe.call({
                                            method: "madhav.api.sync_work_orders_from_sales_order",
                                            args: {
                                                sales_order: frm.doc.name
                                            },
                                            freeze: true,
                                            callback: function (res) {
                                                if (!res.exc) {

                                                }
                                            }
                                        });
                                    }
                                    d.hide();
                                },
                            });
                        },
                        primary_action_label: __("Create"),
                    });
                    d.show();
                }
            },
        });
    }
});

frappe.ui.form.on('Sales Order Item', {
    qty: function (frm, cdt, cdn) {
        calculate_qty(frm, cdt, cdn);
        update_total_length(frm, cdt, cdn);
    },
    length_size: function (frm, cdt, cdn) {
        calculate_qty(frm, cdt, cdn);
        update_total_length(frm, cdt, cdn);
    },
    pieces: function (frm, cdt, cdn) {
        calculate_qty(frm, cdt, cdn);
        update_total_length(frm, cdt, cdn);
    },
    items_remove: function (frm, cdt, cdn) {
        update_total_length(frm, cdt, cdn);
    },

    item_code: function (frm, cdt, cdn) {
        let row = locals[cdt][cdn];
        if (!row.item_code) return;

        frappe.db.get_value(
            "Item",
            row.item_code,
            "is_manufacture"
        ).then(r => {
            if (r && r.message) {
                frappe.model.set_value(
                    cdt,
                    cdn,
                    "is_manufacture",
                    r.message.is_manufacture || 0
                );
            }
        });
    }
});



function calculate_qty(frm, cdt, cdn) {
    let row = locals[cdt][cdn];
    if (row.length_size && row.qty && row.item_code) {
        frappe.db.get_value("Item", row.item_code, "weight_per_meter")
            .then(r => {
                if (r.message && r.message.weight_per_meter) {
                    let weight_per_meter = r.message.weight_per_meter;
                    let pieces = (row.qty * 1000) / (row.length_size * weight_per_meter);
                    // Set lower integer value
                    pieces = Math.ceil(pieces);
                    frappe.model.set_value(cdt, cdn, "pieces", pieces);
                } else {
                    frappe.msgprint("Weight per meter not found in Item master.");
                }
            });
    }
    if (row.length_size && row.pieces && row.item_code && !row.qty) {
        frappe.db.get_value("Item", row.item_code, "weight_per_meter")
            .then(r => {
                if (r.message && r.message.weight_per_meter) {
                    let weight_per_meter = r.message.weight_per_meter;
                    let qty = (weight_per_meter * row.length_size * row.pieces) / 1000;
                    frappe.model.set_value(cdt, cdn, "qty", qty);
                } else {
                    frappe.msgprint("Weight per meter not found in Item master.");
                }
            });
    }
}

// Pieces of the line still to reserve, shown in the Reserve dialog (team
// feedback 9, point 1: it showed the whole line's pieces, 1,187, next to the
// remaining 93.095 t). Display only: the ERP reserves by weight.
function madhav_pieces_to_reserve(item, unreserved_qty) {
    const qty = flt(item.qty);
    if (!flt(item.pieces) || qty <= 0) return 0;
    return Math.max(0, Math.round((flt(item.pieces) * flt(unreserved_qty)) / qty));
}

// Team feedback 9 (4 Dec 2026), point 1: the exact length does not cover
// these rows. List every free batch of the item at other lengths; the user
// ticks the ones the customer approved and can change the pieces.
// on_done(picks) with picks = {sales_order_item: [{batch_no, pieces}]};
// "Only exact length" or closing the box gives {}.
// Team feedback 11, 1.3: rows with pick_only (F/L / T/L lines) take nothing
// unless ticked; every free batch is listed (team feedback 12, no range).
function madhav_pick_other_lengths(rows, on_done) {
    const esc = frappe.utils.escape_html;
    const fmt = (v) => format_number(flt(v), null, 3);
    const length_label = (b) => {
        if (b.assorted_length) return esc(b.assorted_length);
        return flt(b.length) > 0 ? `${fmt(b.length)} m` : __("not set");
    };
    const per_piece = (b) => (cint(b.pieces) > 0 ? flt(b.qty) / cint(b.pieces) : 0);
    const qty_of = (b, pcs) => {
        pcs = cint(pcs);
        if (pcs <= 0) return 0;
        if (!cint(b.pieces) || pcs >= cint(b.pieces)) return flt(b.qty);
        return Math.floor(per_piece(b) * pcs * 1000) / 1000;
    };

    const body = rows.map((row, ri) => {
        const uom = esc(row.stock_uom || "");
        const lines = (row.other_batches || []).map((b, bi) => `
            <tr>
                <td><input type="checkbox" class="madhav-pick" data-row="${ri}" data-batch="${bi}"></td>
                <td>${esc(b.batch_no)}</td>
                <td>${length_label(b)}</td>
                <td class="text-right">${b.pieces == null ? "" : cint(b.pieces)}</td>
                <td class="text-right">${fmt(b.qty)}</td>
                <td>${esc(b.warehouse || "")}</td>
                <td>${b.batch_date ? frappe.datetime.str_to_user(b.batch_date) : ""}</td>
                <td><input type="number" min="1" step="1" class="form-control input-xs madhav-pick-pcs"
                    data-row="${ri}" data-batch="${bi}" value="${b.pieces == null ? "" : cint(b.pieces)}"
                    ${b.pieces == null ? "disabled" : ""} style="width:80px"></td>
            </tr>`).join("");
        const head = cint(row.pick_only)
            ? `${esc(row.assorted_length || "")}.
                    ${__("Nothing is reserved by itself: tick the batches to reserve.")}
                    ${__("Needed")}: <b>${fmt(row.shortfall)} ${uom}</b>.`
            : `${fmt(row.length_size)} m.
                    ${__("Exact length taken")}: <b>${fmt(row.inside_qty)} ${uom}</b>.
                    ${__("Still needed")}: <b>${fmt(row.shortfall)} ${uom}</b>.`;
        return `
            <div class="madhav-pick-row" style="margin-bottom:16px">
                <p><b>${__("Row")} #${cint(row.idx)}: ${esc(row.item_code)}</b> ${esc(row.item_name || "")},
                    ${head}
                    ${__("Ticked")}: <b class="madhav-picked" data-row="${ri}">0</b> ${uom}</p>
                <table class="table table-bordered table-sm">
                    <thead><tr>
                        <th></th><th>${__("Batch")}</th><th>${__("Length")}</th>
                        <th class="text-right">${__("Free Pcs")}</th><th class="text-right">${__("Weight")}</th>
                        <th>${__("Warehouse")}</th><th>${__("Date")}</th><th>${__("Pieces to Reserve")}</th>
                    </tr></thead>
                    <tbody>${lines}</tbody>
                </table>
            </div>`;
    }).join("");

    let answered = false;
    const collect = () => {
        const picks = {};
        const totals = rows.map(() => 0);
        d.$wrapper.find(".madhav-pick:checked").each(function () {
            const ri = cint($(this).attr("data-row"));
            const bi = cint($(this).attr("data-batch"));
            const b = rows[ri].other_batches[bi];
            const $pcs = d.$wrapper.find(`.madhav-pick-pcs[data-row="${ri}"][data-batch="${bi}"]`);
            const pcs = b.pieces == null ? null : cint($pcs.val());
            const qty = b.pieces == null ? flt(b.qty) : qty_of(b, pcs);
            if (qty <= 0) return;
            totals[ri] += qty;
            const key = rows[ri].sales_order_item;
            (picks[key] = picks[key] || []).push(
                b.pieces == null ? { batch_no: b.batch_no, qty: qty } : { batch_no: b.batch_no, pieces: pcs }
            );
        });
        return { picks, totals };
    };
    const refresh_totals = () => {
        const { totals } = collect();
        totals.forEach((t, ri) => {
            const over = t > flt(rows[ri].shortfall) + 0.0005;
            d.$wrapper.find(`.madhav-picked[data-row="${ri}"]`).text(fmt(t)).css("color", over ? "var(--red-500)" : "");
        });
    };

    const any_pick_only = rows.some((row) => cint(row.pick_only));
    const all_pick_only = rows.every((row) => cint(row.pick_only));
    const d = new frappe.ui.Dialog({
        title: all_pick_only ? __("Pick the batches to reserve") : __("Not enough stock of the exact length"),
        size: "extra-large",
        fields: [{ fieldtype: "HTML", fieldname: "info" }],
        primary_action_label: all_pick_only ? __("Reserve ticked batches") : __("Reserve ticked batches too"),
        primary_action: () => {
            const { picks, totals } = collect();
            const over = rows.findIndex((row, ri) => totals[ri] > flt(row.shortfall) + 0.0005);
            if (over >= 0) {
                frappe.msgprint(__("Row #{0}: the ticked batches are more than still needed ({1}). Reduce the pieces.",
                    [cint(rows[over].idx), fmt(rows[over].shortfall)]));
                return;
            }
            answered = true;
            d.hide();
            on_done(picks);
        },
        secondary_action_label: all_pick_only ? __("Cancel") : __("Only exact length"),
        secondary_action: () => {
            answered = true;
            d.hide();
            on_done({});
        },
    });
    const intro = all_pick_only
        ? __("F/L and T/L lines take nothing by themselves. Tick the batches to reserve, any length; you can change the pieces.")
        : __("Reserve takes only stock of the ordered length. Tick the batches of other lengths the customer accepted; you can change the pieces. Nothing else is taken.")
            + (any_pick_only ? " " + __("F/L and T/L lines take nothing by themselves: tick their batches, any length.") : "");
    const outro = all_pick_only
        ? __("Cancel, or closing this box, reserves nothing on these lines.")
        : __("Only exact length, or closing this box, reserves just the stock of the ordered length.");
    d.fields_dict.info.$wrapper.html(`
        <p>${intro}</p>
        ${body}
        <p class="text-muted">${outro}</p>`);
    d.$wrapper.on("change input", ".madhav-pick, .madhav-pick-pcs", function () {
        if ($(this).hasClass("madhav-pick-pcs") && cint($(this).val()) > 0) {
            d.$wrapper.find(`.madhav-pick[data-row="${$(this).attr("data-row")}"][data-batch="${$(this).attr("data-batch")}"]`)
                .prop("checked", true);
        }
        refresh_totals();
    });
    d.onhide = () => {
        if (!answered) {
            answered = true;
            on_done({});
        }
    };
    d.show();
}

function update_total_length(frm, cdt, cdn) {
    let total_length = 0;

    // Step 1: Calculate total_length_in_meter
    frm.doc.items.forEach(item => {
        let pieces = flt(item.pieces);
        let avg_len = flt(item.length_size);

        if (pieces && avg_len) {
            total_length += pieces * avg_len;
        }
    });

    frm.set_value("total_length_in_meter", total_length.toFixed(2));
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

function madhav_update_sales_items(opts) {
const frm = opts.frm;
const child_meta = frappe.get_meta("Sales Order Item");


const get_precision = (fieldname) => {
    let field = child_meta.fields.find((df) => df.fieldname === fieldname);
    return field ? field.precision : 2;
};

const apply_length_logic = (grid_row, force = false) => {
    if (!grid_row || !grid_row.doc) return;
    if (!force && grid_row.doc.length_size) return;

    let val = (grid_row.doc.assorted_length || "").toString().toLowerCase();
    let new_length;

    if (val.includes("t")) new_length = 6;
    else if (val.includes("f")) new_length = 11;
    else return;

    grid_row.doc.length_size = new_length;
    grid_row.refresh_field("length_size");
};

const calculate_pieces = (grid_row, force = false) => {
    if (!grid_row || !grid_row.doc) return;

    if (!force && grid_row.doc.pieces && grid_row.doc.pieces != 0) return;

    if (!grid_row.doc.qty || !grid_row.doc.length_size || !grid_row.doc.item_code) return;

    frappe.db.get_value(
        "Item",
        grid_row.doc.item_code,
        "weight_per_meter"
    ).then((r) => {
        let section_weight = r.message?.weight_per_meter;

        if (!section_weight) return;

        let qty_kg = flt(grid_row.doc.qty) * 1000;
        let pieces = qty_kg / (
            section_weight * flt(grid_row.doc.length_size)
        );

        grid_row.doc.section_weight = section_weight;
        grid_row.doc.pieces = Math.round(pieces);

        grid_row.refresh_field("section_weight");
        grid_row.refresh_field("pieces");
    });
};

let data = frm.doc.items.map((d) => ({
    docname: d.name,
    name: d.name,
    item_code: d.item_code,
    item_name: d.item_name,
    delivery_date: d.delivery_date,
    conversion_factor: d.conversion_factor,
    qty: d.qty,
    pieces: d.pieces,
    length_size: d.length_size,
    section_weight: d.section_weight,
    rate: d.rate,
    uom: d.uom,
    assorted_length: d.assorted_length,
}));

let dialog = new frappe.ui.Dialog({
    title: __("Update Sales Items"),
    size: "extra-large",

    fields: [
        {
            fieldname: "trans_items",
            fieldtype: "Table",
            label: __("Items"),
            cannot_add_rows: false,
            in_place_edit: false,
            reqd: 1,
            data: data,
            get_data: () => data,

            fields: [
                {
                    fieldtype: "Data",
                    fieldname: "docname",
                    hidden: 1,
                },
                {
                    fieldtype: "Link",
                    fieldname: "item_code",
                    options: "Item",
                    in_list_view: 1,
                    label: __("Item Code"),
                    columns:1
                },
                {
                    fieldtype: "Date",
                    fieldname: "delivery_date",
                    in_list_view: 1,
                    reqd: 1,
                    label: __("Delivery Date"),
                },
                {
                    fieldtype: "Data",
                    fieldname: "item_name",
                    in_list_view: 1,
                    read_only: 1,
                    label: __("Item Name"),
                },
                {
                    fieldtype: "Float",
                    fieldname: "qty",
                    in_list_view: 1,
                    label: __("Qty"),
                    precision: get_precision("qty"),
                    columns:1
                },
                {
                    fieldtype: "Float",
                    fieldname: "pieces",
                    in_list_view: 1,
                    label: __("Pieces"),
                    precision: get_precision("pieces"),
                    columns:1
                },
                {
                    fieldtype: "Float",
                    fieldname: "length_size",
                    in_list_view: 1,
                    label: __("Length / Size"),
                    precision: get_precision("length_size"),
                    columns:1
                },
                {
                    fieldtype: "Select",
                    fieldname: "assorted_length",
                    options: ["", "T/L", "F/L"],
                    in_list_view: 1,
                    label: __("Assorted Length"),
                    columns:1
                },
                {
                    fieldtype: "Float",
                    fieldname: "section_weight",
                    hidden: 1,
                    precision: get_precision("section_weight"),
                },
                {
                    fieldtype: "Currency",
                    fieldname: "rate",
                    in_list_view: 1,
                    label: __("Rate"),
                    precision: get_precision("rate"),
                    columns:1
                },
                {
                    fieldtype: "Link",
                    fieldname: "uom",
                    options: "UOM",
                    label: __("UOM"),
                },
                {
                    fieldtype: "Float",
                    fieldname: "conversion_factor",
                    label: __("Conversion Factor"),
                    precision: get_precision("conversion_factor"),
                },
            ],
        },
    ],

    primary_action_label: __("Update"),

    primary_action(values) {
        frappe.call({
            method: "madhav.api.update_child_qty_rate",
            freeze: true,
            args: {
                parent_doctype: "Sales Order",
                trans_items: JSON.stringify(values.trans_items),
                parent_doctype_name: frm.doc.name,
                child_docname: "items",
            },
            callback() {
                dialog.hide();
                frm.reload_doc();
            },
        });
    },
});

dialog.show();

let grid = dialog.fields_dict.trans_items.grid;
if (!grid) return;

// Initial calculation
grid.grid_rows.forEach((grid_row) => {
    apply_length_logic(grid_row);
    calculate_pieces(grid_row);
});

const get_grid_row = ($el) =>
    $el.closest(".grid-row").data("grid_row");

grid.wrapper.on("change", "input, select", function () {
    let fieldname = $(this).attr("data-fieldname");
    if (!fieldname) return;

    setTimeout(() => {
        let grid_row = get_grid_row($(this));

        if (!grid_row || !grid_row.doc) return;

        if (fieldname === "item_code") {
            if (!grid_row.doc.item_code) return;

            frappe.db.get_value(
                "Item",
                grid_row.doc.item_code,
                [
                    "item_name",
                    "stock_uom",
                    "weight_per_meter",
                ]
            ).then((r) => {
                if (!r.message) return;

                grid_row.doc.item_name = r.message.item_name || "";
                grid_row.doc.uom = r.message.stock_uom || "";
                grid_row.doc.section_weight =
                    r.message.weight_per_meter || 0;

                grid_row.refresh_field("item_name");
                grid_row.refresh_field("uom");
                grid_row.refresh_field("section_weight");

                calculate_pieces(grid_row, true);
            });

            return;
        }

        if (fieldname === "assorted_length") {
            apply_length_logic(grid_row, true);
            calculate_pieces(grid_row, true);
            return;
        }

        if (["qty", "length_size"].includes(fieldname)) {
            calculate_pieces(grid_row, true);
        }
    }, 0);
});

}

// Party Transfer: take reserved stock from another order for this one.
frappe.ui.form.on("Sales Order", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1 || ["Closed", "Completed", "On Hold"].includes(frm.doc.status)) {
			return;
		}
		if (!frappe.model.can_create("Party Transfer")) {
			return;
		}
		frm.add_custom_button(
			__("Party Transfer (take stock from another order)"),
			() => frappe.new_doc("Party Transfer", { to_sales_order: frm.doc.name }),
			__("Create")
		);
	},
});


// Close with reserved stock (team feedback 3, 21 Nov 2026): the server
// unreserves what is still reserved and moves it to For Mill (EXTRA). Say so
// before it happens.
function madhav_confirm_close_with_reserved_stock(frm) {
    if (!frm.cscript || frm.cscript.__madhav_close_wrapped) return;
    frm.cscript.__madhav_close_wrapped = true;
    frm.cscript.close_sales_order = function () {
        const close = () => frm.cscript.update_status("Close", "Closed");
        frappe.call({
            method: "madhav.madhav.utils.close_sales_order.get_close_summary",
            args: { sales_order: frm.doc.name },
        }).then((r) => {
            const s = r.message || {};
            if (!s.reservations && !s.work_orders) {
                close();
                return;
            }
            const lines = [];
            if (s.reservations) {
                lines.push(__("{0} t is still reserved for this order. Closing it will unreserve that stock.", [
                    format_number(s.reserved_qty, null, 3),
                ]));
                if (s.move_qty > 0) {
                    lines.push(__("{0} t ({1} batches) will move to {2}.", [
                        format_number(s.move_qty, null, 3),
                        (s.moves || []).length,
                        s.target || __("For Mill (EXTRA)"),
                    ]));
                }
            }
            // Team feedback 7: closing the order also closes its open Work Orders.
            if (s.work_order_note) lines.push(frappe.utils.escape_html(s.work_order_note));
            let msg = lines.join("<br>") + "<br><br>" + __("Close the order?");
            frappe.confirm(msg, close);
        });
    };
}

// Team feedback 7, Q5 (3 Dec 2026): QC is set per order line. The order's
// "Quality Required" ticks or clears every line; a new line takes the order's value.
frappe.ui.form.on("Sales Order", {
    quality_required(frm) {
        if (frm.doc.docstatus !== 0) return;
        (frm.doc.items || []).forEach((row) => {
            frappe.model.set_value(row.doctype, row.name, "quality_required", cint(frm.doc.quality_required));
        });
    },
});

frappe.ui.form.on("Sales Order Item", {
    items_add(frm, cdt, cdn) {
        if (cint(frm.doc.quality_required)) {
            frappe.model.set_value(cdt, cdn, "quality_required", 1);
        }
    },
});

// Team item 7 (16 Dec 2026): the item rows' Blanket Order drop-down shows each order's
// rate, end date and customer. ERPNext sets its own query in its setup, which runs after
// this file's setup, so ours is set on onload.
frappe.ui.form.on("Sales Order", {
    onload(frm) {
        frm.set_query("blanket_order", "items", function (doc, cdt, cdn) {
            const row = locals[cdt][cdn];
            return {
                query: "madhav.madhav.utils.blanket_order.blanket_order_query",
                filters: {
                    blanket_order_type: "Selling",
                    party: doc.customer,
                    company: doc.company,
                    item: row.item_code,
                },
            };
        });
    },
});

// MAD-246 (team feedback 18, Harsh 19 Dec "go with the line closed tick"): close or re-open single
// lines. Closing a line does what Close does for the order, for that line only: its Work Orders are
// closed and its reserved stock moves to For Mill (EXTRA); the line gets "Line Closed".
frappe.ui.form.on("Sales Order", {
    // setup, not onload: ERPNext sets its Item formatter in setup, and the grid copies the
    // docfields before onload, so a later wrap never reaches the rows.
    setup() {
        madhav_mark_closed_lines_in_grid();
    },
    onload(frm) {
        madhav_mark_closed_lines_in_grid();
        const df = frappe.meta.get_docfield("Sales Order Item", "item_code", frm.doc.name);
        const base = (frappe.meta.docfield_map["Sales Order Item"] || {}).item_code;
        if (df && base && df.formatter !== base.formatter) df.formatter = base.formatter;
    },
    refresh(frm) {
        madhav_show_closed_lines(frm);
        if (frm.doc.docstatus !== 1 || ["Closed", "Completed", "On Hold"].includes(frm.doc.status)) return;
        frm.add_custom_button(__("Close Lines"), () => madhav_close_lines_dialog(frm), __("Status"));
        if ((frm.doc.items || []).some((d) => cint(d.madhav_line_closed))) {
            frm.add_custom_button(__("Re-open Lines"), () => madhav_reopen_lines_dialog(frm), __("Status"));
        }
    },
});

// Team feedback 20 Dec: "In sale order if closed lines information will be available then it will be best".
// A note at the top of the form lists the closed lines (who, when), and in the items grid a closed line's
// Item shows a grey dot and "Line closed" (the grid has no room left for the Line Closed column).
function madhav_show_closed_lines(frm) {
    $(frm.wrapper).find(".madhav-closed-lines-note").closest(".form-message").remove();
    const closed = (frm.doc.items || []).filter((d) => cint(d.madhav_line_closed));
    if (frm.doc.docstatus !== 1 || !closed.length) return;
    const rows = closed.map((d) => {
        const when = d.madhav_line_closed_on ? frappe.datetime.str_to_user(d.madhav_line_closed_on) : "";
        const by = d.madhav_line_closed_by ? frappe.user.full_name(d.madhav_line_closed_by) : "";
        return `<li>#${d.idx} ${frappe.utils.escape_html(d.item_code)} ${frappe.utils.escape_html(d.item_name || "")}: `
            + frappe.utils.escape_html(__("closed {0} by {1}", [when, by])) + `</li>`;
    }).join("");
    frm.set_intro(`<div class="madhav-closed-lines-note">${__("Closed lines (Status › Close Lines): nothing more is made, reserved or delivered for them.")}`
        + `<ul style="margin:4px 0 0 18px">${rows}</ul></div>`, "yellow");
}

function madhav_mark_closed_lines_in_grid() {
    const df = (frappe.meta.docfield_map["Sales Order Item"] || {}).item_code;
    if (!df || !df.formatter || df.formatter.__madhav_closed_line) return;
    const base = df.formatter; // ERPNext's stock indicator on Item
    const formatter = function (value, df2, options, doc) {
        const html = base(value, df2, options, doc);
        if (!value || !doc || !cint(doc.madhav_line_closed)) return html;
        return html.replace(/class="indicator [\w-]+"/, `class="indicator gray" title="${__("Line closed")}"`)
            .replace(/<\/a>\s*$/, ` · ${__("Line closed")}</a>`);
    };
    formatter.__madhav_closed_line = true;
    df.formatter = formatter;
}

function madhav_line_label(r) {
    const len = flt(r.length) ? ` · ${r.length} m` : "";
    return `#${r.idx} ${frappe.utils.escape_html(r.item_code)} ${frappe.utils.escape_html(r.item_name || "")}${len}`
        + ` · ${format_number(r.qty, null, 3)} t, ${format_number(r.delivered_qty, null, 3)} t delivered`;
}

function madhav_close_lines_dialog(frm) {
    frappe.call({
        method: "madhav.madhav.utils.close_lines.get_close_lines_plan",
        args: { sales_order: frm.doc.name },
        freeze: true,
    }).then((r) => {
        const rows = r.message || [];
        const html = rows.map((x) => {
            const box = x.allowed
                ? `<input type="checkbox" class="madhav-close-line" data-row="${x.row}">`
                : `<input type="checkbox" disabled>`;
            const effects = x.allowed
                ? `<ul style="margin:2px 0 8px 22px">${x.effects.map((e) => `<li>${frappe.utils.escape_html(e)}</li>`).join("")}</ul>`
                : `<div class="text-muted" style="margin:0 0 8px 22px">${frappe.utils.escape_html(x.why)}</div>`;
            return `<label style="display:block;font-weight:600">${box} ${madhav_line_label(x)}</label>${effects}`;
        }).join("");
        const d = new frappe.ui.Dialog({
            title: __("Close lines of {0}", [frm.doc.name]),
            size: "large",
            fields: [{
                fieldtype: "HTML", fieldname: "lines",
                options: `<p>${__("Tick the lines to close. For each: its open Work Orders are closed and its reserved stock that is not delivered moves to For Mill (EXTRA), as Close does for the whole order. Reports and planning then leave the line out.")}</p>${html}`,
            }],
            primary_action_label: __("Close Lines"),
            primary_action() {
                const picked = Array.from(d.$wrapper.find(".madhav-close-line:checked")).map((el) => el.dataset.row);
                if (!picked.length) {
                    frappe.msgprint(__("Tick the lines to close."));
                    return;
                }
                frappe.confirm(__("Close {0} line(s) of {1}?", [picked.length, frm.doc.name]), () => {
                    frappe.call({
                        method: "madhav.madhav.utils.close_lines.close_lines",
                        args: { sales_order: frm.doc.name, rows: picked },
                        freeze: true,
                        freeze_message: __("Closing lines…"),
                    }).then(() => {
                        d.hide();
                        frm.reload_doc();
                    });
                });
            },
        });
        d.show();
    });
}

function madhav_reopen_lines_dialog(frm) {
    const closed = (frm.doc.items || []).filter((x) => cint(x.madhav_line_closed));
    const d = new frappe.ui.Dialog({
        title: __("Re-open lines of {0}", [frm.doc.name]),
        fields: [{
            fieldtype: "HTML", fieldname: "lines",
            options: `<p>${__("Nothing comes back reserved and closed Work Orders stay closed; plan or reserve the line again if needed.")}</p>`
                + closed.map((x) => `<label style="display:block"><input type="checkbox" class="madhav-reopen-line" data-row="${x.name}"> `
                    + madhav_line_label({ idx: x.idx, item_code: x.item_code, item_name: x.item_name, length: x.length_size,
                        qty: x.qty, delivered_qty: x.delivered_qty }) + `</label>`).join(""),
        }],
        primary_action_label: __("Re-open"),
        primary_action() {
            const picked = Array.from(d.$wrapper.find(".madhav-reopen-line:checked")).map((el) => el.dataset.row);
            if (!picked.length) return;
            frappe.call({
                method: "madhav.madhav.utils.close_lines.reopen_lines",
                args: { sales_order: frm.doc.name, rows: picked },
                freeze: true,
            }).then(() => {
                d.hide();
                frm.reload_doc();
            });
        },
    });
    d.show();
}

// Team feedback 22 (22 Dec 2026), MAD-252: round and flat items ask for Qty only, no length. "Assorted Length" is
// mandatory on a row without a Length Size, except where the item is Sold by Weight Only. New rows take the tick from
// the item; this covers rows made before, mapped rows and items ticked later, before the mandatory check of Save.
async function madhav_mark_weight_only_rows(frm) {
    const rows = (frm.doc.items || []).filter((d) => d.item_code && !flt(d.length_size) && !d.assorted_length
        && !cint(d.sold_by_weight_only));
    if (!rows.length || !frappe.meta.has_field("Sales Order Item", "sold_by_weight_only")) return;
    const r = await frappe.db.get_list("Item", {
        filters: { name: ["in", [...new Set(rows.map((d) => d.item_code))]], sold_by_weight_only: 1 },
        fields: ["name"], limit: 0,
    });
    const ticked = new Set((r || []).map((d) => d.name));
    rows.forEach((d) => { if (ticked.has(d.item_code)) d.sold_by_weight_only = 1; });
}
