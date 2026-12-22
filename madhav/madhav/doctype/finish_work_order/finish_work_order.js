// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Finish Work Order", {
    setup(frm) {
        // Apply custom formatters directly to the child docfields
        frm.ignore_doctypes_on_cancel_all = ["Work Order"];
        const set_df_grid_formatter = (doctype, fieldname, title_field, link_doctype) => {
            let df = frappe.meta.get_docfield(doctype, fieldname);
            if (df) {
                df.formatter = function(value, df, options, doc) {
                    if (!value) return value;

                    let title = "";

                    if (doc && title_field && doc[title_field]) {
                        title = doc[title_field];
                    }

                    if (!title) {
                        title = frappe.utils.get_link_title(link_doctype, value) || "";
                    }

                    return title && title !== value
                        ? `${value}: ${title}`
                        : value;
                };
            }
        };

        [
            ["Pending Work Orders", "item", "item_name", "Item"],
            ["Pending Work Orders", "party_name", "party", "Customer"],
            ["Raw Material Items", "item_code", "item_name", "Item"],
            ["Scrap Items", "item", "item_name", "Item"]
        ].forEach(([dt, field, title, link]) => {
            set_df_grid_formatter(dt, field, title, link);
        });
        keep_rm_available_column(frm);
    },

    refresh(frm) {
        add_correct_button(frm);
        set_unplanned_checkbox_lock(frm);
        set_batch_query(frm);
        apply_work_order_filters(frm);
        set_warehouse_filter(frm, "pending_work_orders", "target_warehouse");
        set_warehouse_filter(frm, "raw_materials", "source_warehouse");

        fetch_missing_titles(frm);

        frm.refresh_field("pending_work_orders");
        frm.refresh_field("raw_materials");
        frm.refresh_field("scrap_items");

        // ── FIX: hijack the button so only a real mouse-click sets the flag ──
        frm._fetch_btn_clicked = false;

        const $btn = frm.get_field("fetch_pending_work_orders").$input;
        if ($btn && $btn.length) {
            $btn.off("mousedown.fetch_guard click.fetch_guard");

            // mousedown fires before Frappe's click handler
            $btn.on("mousedown.fetch_guard", function () {
                frm._fetch_btn_clicked = true;
                // safety reset in case something swallows the click
                setTimeout(() => { frm._fetch_btn_clicked = false; }, 1000);
            });
        }
    },

    onload(frm) {
        apply_work_order_filters(frm);
    },

    date(frm) {
        apply_work_order_filters(frm);
    },

    company(frm) {
        set_warehouse_filter(frm, "pending_work_orders", "target_warehouse");
        set_warehouse_filter(frm, "raw_materials", "source_warehouse");
    },

    fetch_pending_work_orders(frm) {
        // ── FIX: block every call that didn't come from a real button click ──
        if (!frm._fetch_btn_clicked) return;
        frm._fetch_btn_clicked = false;
        // ─────────────────────────────────────────────────────────────────────

        if (!frm.doc.company) {
            frappe.throw(__('Company field is mandatory'));
            return;
        }

        frappe.call({
            method: "madhav.api.populate_pending_work_orders",
            args: {
                filters: {
                    date: frm.doc.date,
                    item_name: frm.doc.item_name,
                    wo_number: frm.doc.wo_number,
                    sales_order: frm.doc.sales_order,
                    company: frm.doc.company,
                    current_doc: frm.doc.name || ""
                }
            },
            freeze: true,

            callback(r) {
                if (!r.exc && r.message) {
                    frm.clear_table("pending_work_orders");

                    r.message.forEach(wo => {
                        let row = frm.add_child("pending_work_orders");

                        row.work_order = wo.name;
                        row.party_name = wo.customer_name;
                        row.party = wo.customer;
                        row.customer_name = wo.customer_name;
                        row.quality_required = wo.quality_required;

                        row.sales_order_qty = wo.qty;

                        row.target_warehouse = wo.fg_warehouse;

                        row.item = wo.production_item;
                        row.item_name = wo.item_name;
                        row.assorted_length = wo.assorted_length;

                        row.stock_uom = wo.stock_uom;

                        row.grade = wo.item_name;

                        row.pieces = wo.pending_pcs;

                        row.length_size = wo.length;
                        row.actual_average_length = wo.length;

                        row.ready_pieces = wo.pending_pcs;

                        row.variation = wo.variation_allowed;
                        row.remarks = wo.remarks;
                        row.po_no = wo.po_no;

                        row.actual_weight = wo.weight_per_meter;
                        row.standard_weight = wo.weight_per_meter;
                        row.actual_section_weight = wo.weight_per_meter;

                        row.qty = wo.qty - wo.produced_qty;
                        row.ready_qty = wo.qty - wo.produced_qty;
                        row.remaining_qty = wo.qty - wo.produced_qty;

                        row.sales_order = wo.sales_order;
                        row.deliver_as_qty = cint(wo.deliver_as_qty);
                        clear_for_mill_party(row);
                        if (fwo_prefills_section_weight(row)) {
                            // A starting value only: type the scale weight.
                            row.ready_qty = fwo_section_weight_qty(row);
                        }

                        set_fwo_row_calculations(row);

                        if (wo.customer && wo.customer_name) {
                            frappe.utils.add_link_title(
                                "Customer",
                                wo.customer,
                                wo.customer_name
                            );
                        }
                    });

                    frm.refresh_field("pending_work_orders");
                    update_fwo_work_order_totals(frm);
                    // Explicitly leave Raw Materials untouched / empty — never
                    // auto-fill from BOM on this button (cached clients used to).
                    frm.clear_table("raw_materials");
                    frm.refresh_field("raw_materials");
                    frm.dirty();

                    const fetched_count = (r.message || []).length;
                    frappe.show_alert({
                        message: __("Fetched {0} Work Orders", [fetched_count]),
                        indicator: "green",
                    });

                    // New FWO only: first Fetch silently auto-saves (QI WH
                    // persist). No business errors here — those wait for the
                    // user's manual Save click.
                    const is_new_doc = frm.is_new() || cint(frm.doc.__islocal);
                    if (
                        is_new_doc &&
                        !frm._fwo_auto_saved_after_fetch &&
                        fetched_count > 0
                    ) {
                        frm._fwo_auto_saved_after_fetch = true;
                        setTimeout(() => {
                            if (!(frm.is_new() || cint(frm.doc.__islocal))) {
                                return;
                            }
                            frappe.call({
                                method:
                                    "madhav.madhav.doctype.finish_work_order.finish_work_order.silent_autosave_after_fetch",
                                args: { doc: frm.doc },
                                freeze: true,
                                freeze_message: __("Saving..."),
                                callback(save_r) {
                                    if (save_r.exc || !save_r.message) {
                                        frm._fwo_auto_saved_after_fetch = false;
                                        return;
                                    }
                                    // Bind the form to the inserted name so the
                                    // UI does not stay on new-… after autosave.
                                    frappe.model.sync(save_r.message);
                                    frappe.set_route(
                                        "Form",
                                        save_r.message.doctype,
                                        save_r.message.name
                                    );
                                },
                            });
                        }, 400);
                    }
                }
            }
        });
    },

    pending_work_orders_remove(frm) {
        update_fwo_work_order_totals(frm);
    }
});

frappe.ui.form.on('Raw Material Items', {
    item_code: function(frm, cdt, cdn) {
        frappe.model.set_value(cdt, cdn, 'batch_no', '');
        set_batch_query(frm, cdt, cdn);
        fetch_batch_qty(frm, cdt, cdn);
        fetch_rm_available_qty(frm, cdt, cdn);
    },
    source_warehouse: function(frm, cdt, cdn) {
        fetch_batch_qty(frm, cdt, cdn);
        set_batch_query(frm, cdt, cdn);
        fetch_rm_available_qty(frm, cdt, cdn);
    },
    supplier: function(frm, cdt, cdn) {
        fetch_rm_available_qty(frm, cdt, cdn);
    },

    batch_no(frm, cdt, cdn) {
        let row = locals[cdt][cdn];
        if (!row.batch_no) return;

        frappe.db.get_value(
            'Batch',
            row.batch_no,
            ['pieces', 'average_length', 'section_weight', 'reference_doctype', 'reference_name']
        ).then((res) => {
            let data = res.message;
            if (!data) return;

            frappe.model.set_value(cdt, cdn, 'pieces', data.pieces);
            frappe.model.set_value(cdt, cdn, 'length', data.average_length);
            frappe.model.set_value(cdt, cdn, 'section_weight', data.section_weight);

            if (
                data.reference_doctype === "Purchase Receipt" &&
                data.reference_name
            ) {
                frappe.db.get_value(
                    "Purchase Receipt",
                    data.reference_name,
                    ["supplier", "supplier_name"]
                ).then((pr) => {
                    let pr_data = pr.message;
                    if (!pr_data) return;

                    frappe.model.set_value(cdt, cdn, 'supplier', pr_data.supplier);
                    frappe.model.set_value(cdt, cdn, 'supplier_name', pr_data.supplier_name);
                });
            }
        });

        fetch_batch_qty(frm, cdt, cdn);
    }
});

function set_batch_query(frm, cdt, cdn) {
    frm.fields_dict.raw_materials.grid.get_field("batch_no").get_query = function(doc, cdt, cdn) {
        let row = locals[cdt][cdn];

        return {
            query: "madhav.madhav.doctype.finish_work_order.finish_work_order.get_available_batches",
            filters: {
                item_code: row.item_code,
                warehouse: row.source_warehouse,
                supplier: row.supplier
            }
        };
    };
}

function fetch_missing_titles(frm) {
    let missing_customers = [];
    let missing_items = [];

    const check_missing = (rows, link_field, title_field, missing_list) => {
        (rows || []).forEach(row => {
            if (row[link_field] && !row[title_field]) {
                missing_list.push(row[link_field]);
            }
        });
    };

    check_missing(frm.doc.pending_work_orders, "party_name", "party", missing_customers);
    check_missing(frm.doc.pending_work_orders, "item", "item_name", missing_items);
    check_missing(frm.doc.raw_materials, "item_code", "item_name", missing_items);
    check_missing(frm.doc.scrap_items, "item", "item_name", missing_items);

    missing_customers = [...new Set(missing_customers)];
    missing_items = [...new Set(missing_items)];

    if (missing_customers.length > 0) {
        frappe.call({
            method: "frappe.client.get_list",
            args: {
                doctype: "Customer",
                filters: { name: ["in", missing_customers] },
                fields: ["name", "customer_name"]
            },
            callback: function(r) {
                if (r.message) {
                    r.message.forEach(c => {
                        frappe.utils.add_link_title("Customer", c.name, c.customer_name);
                        (frm.doc.pending_work_orders || []).forEach(row => {
                            if (row.party_name === c.name) {
                                frappe.model.set_value(row.doctype, row.name, "party", c.customer_name);
                            }
                        });
                    });
                    frm.refresh_field("pending_work_orders");
                }
            }
        });
    }

    if (missing_items.length > 0) {
        frappe.call({
            method: "frappe.client.get_list",
            args: {
                doctype: "Item",
                filters: { name: ["in", missing_items] },
                fields: ["name", "item_name"]
            },
            callback: function(r) {
                if (r.message) {
                    r.message.forEach(i => {
                        frappe.utils.add_link_title("Item", i.name, i.item_name);

                        (frm.doc.pending_work_orders || []).forEach(row => {
                            if (row.item === i.name) {
                                frappe.model.set_value(row.doctype, row.name, "item_name", i.item_name);
                                frappe.model.set_value(row.doctype, row.name, "grade", i.item_name);
                            }
                        });

                        (frm.doc.raw_materials || []).forEach(row => {
                            if (row.item_code === i.name) {
                                frappe.model.set_value(row.doctype, row.name, "item_name", i.item_name);
                            }
                        });

                        (frm.doc.scrap_items || []).forEach(row => {
                            if (row.item === i.name) {
                                frappe.model.set_value(row.doctype, row.name, "item_name", i.item_name);
                            }
                        });
                    });
                    frm.refresh_field("pending_work_orders");
                    frm.refresh_field("raw_materials");
                    frm.refresh_field("scrap_items");
                }
            }
        });
    }
}

frappe.ui.form.on("Pending Work Orders", {
    ready_qty(frm, cdt, cdn) {
        let row = locals[cdt][cdn];
        update_fwo_work_order_totals(frm);

        fwo_row_limit(row).then((limit) => {
            if (flt(row.ready_qty, 3) > flt(limit.max_qty, 3)) {
                frappe.msgprint(limit.order_left === undefined
                    ? __('Ready Qty cannot be greater than Qty by more than {0}%', [limit.percentage])
                    : __("Ready Qty can be at most {0} t: only {1} t is left of the 20% extra of Sales Order {2}.",
                        [limit.max_qty, limit.order_left, row.sales_order])
                );
                frappe.model.set_value(cdt, cdn, 'ready_qty', row.qty);
            }

            check_weight_variance(frm, cdt, cdn);
            update_fwo_work_order_totals(frm);
        });
    },

    ready_pieces(frm, cdt, cdn) {
        let row = locals[cdt][cdn];

        fwo_row_limit(row).then((limit) => {
            // An order's row is limited by weight only (the order's 20%).
            if (limit.order_left === undefined && flt(row.ready_pieces) > limit.max_pieces) {
                frappe.msgprint(
                    __('Ready Pieces cannot be greater than Pieces by more than {0}%', [limit.percentage])
                );
                frappe.model.set_value(cdt, cdn, 'ready_pieces', row.pieces);
            }

            check_weight_variance(frm, cdt, cdn);
            update_fwo_work_order_totals(frm);
        });
        frappe.model.set_value(cdt, cdn, "calculated_qty", row.ready_pieces * row.length_size * row.standard_weight / 1000);
        update_fwo_work_order_totals(frm);
    },

    length_size(frm, cdt, cdn) {
        check_weight_variance(frm, cdt, cdn);
    },

    make_it_unplanned(frm, cdt, cdn) {
        let row = locals[cdt][cdn];
        if (row.make_it_unplanned) {
            row.old_work_order = row.work_order;
            row.work_order = "";
            row.old_sales_order = row.sales_order;
            row.sales_order = "";
            row.variation = 1;
        } else {
            row.work_order = row.old_work_order || "";
            row.old_work_order = "";
            row.sales_order = row.old_sales_order;
            row.old_sales_order = "";
            row.variation = 0;
            // Team feedback 12 (MAD-197): back on the order, the row keeps the
            // Work Order's Variation Allowed (any length is then reserved).
            if (row.work_order) {
                frappe.db.get_value("Work Order", row.work_order, "variation_allowed").then((r) => {
                    row.variation = cint(r.message && r.message.variation_allowed);
                    frm.refresh_field("pending_work_orders");
                });
            }
        }
        frm.refresh_field("pending_work_orders");
    },

    form_render(frm, cdt, cdn) {
        let row = locals[cdt][cdn];
        let grid = frm.fields_dict.pending_work_orders.grid;
        let grid_row = grid.grid_rows_by_docname[cdn];

        if (row.make_it_unplanned) {
            grid_row.toggle_editable("make_it_unplanned", false);
        }
    },

    // MAD-253 (team, 21 Dec 2026): For Mill (EXTRA) is free stock. A row sent
    // there (a duplicated order row too) loses its customer and order; sent
    // back to another warehouse, it takes them again from its Work Order.
    target_warehouse(frm, cdt, cdn) {
        let row = locals[cdt][cdn];
        if (is_for_mill(row.target_warehouse)) {
            FOR_MILL_CLEARED_FIELDS.forEach((f) => {
                if (row[f]) frappe.model.set_value(cdt, cdn, f, "");
            });
            return;
        }
        if (row.party || row.sales_order || row.old_sales_order) return;
        let wo = cint(row.make_it_unplanned) ? row.old_work_order : row.work_order;
        if (!wo) return;
        frappe.call({
            method: "madhav.madhav.doctype.finish_work_order.finish_work_order.work_order_party",
            args: { work_order: wo },
            callback(r) {
                let now = locals[cdt] && locals[cdt][cdn];
                let d = r.message;
                if (!now || !d || !d.sales_order || is_for_mill(now.target_warehouse)) return;
                frappe.model.set_value(cdt, cdn, {
                    party: d.party,
                    party_name: d.party_name,
                    po_no: d.po_no,
                    [cint(now.make_it_unplanned) ? "old_sales_order" : "sales_order"]: d.sales_order,
                });
            },
        });
    },

    pending_work_orders_add: function(frm, cdt, cdn) {
        frappe.model.set_value(cdt, cdn, 'target_warehouse', null);
        update_fwo_work_order_totals(frm);
    },

    pending_work_orders_remove: function(frm) {
        update_fwo_work_order_totals(frm);
    }
});

// Team feedback 22 (22 Dec 2026), point 4: extra production on an order's row is limited by what is left of the
// order's 20%, as in the Batch-Wise Reservation Tool; every other row by the over-production % as before.
// The server decides which (production_allowance.py) and checks the order's rows together on Save.
async function fwo_row_limit(row) {
    if (row.sales_order && row.work_order && !cint(row.make_it_unplanned)) {
        const r = await frappe.call({
            method: "madhav.madhav.utils.production_allowance.row_limit",
            args: { row: { work_order: row.work_order, sales_order: row.sales_order, qty: row.qty,
                make_it_unplanned: row.make_it_unplanned, target_warehouse: row.target_warehouse } },
        });
        if (r.message) return { max_qty: r.message.max_qty, order_left: r.message.left };
    }
    const percentage = flt(await frappe.db.get_single_value("Manufacturing Settings",
        "overproduction_percentage_for_work_order"));
    const multiplier = 1 + percentage / 100;
    return { percentage, max_qty: flt(row.qty) * multiplier, max_pieces: flt(row.pieces) * multiplier };
}

// MAD-253: the same fields the server clears (finish_work_order.py).
const FOR_MILL_CLEARED_FIELDS = ["party", "party_name", "po_no", "sales_order", "old_sales_order"];

function is_for_mill(warehouse) {
    // "For Mill (EXTRA) - MUPL" (warehouse name + company abbreviation)
    return !!warehouse && (warehouse === "For Mill (EXTRA)" || warehouse.startsWith("For Mill (EXTRA) - "));
}

function clear_for_mill_party(row) {
    // Direct assign (Fetch fills rows this way; Save clears them again on the server).
    if (!row || !is_for_mill(row.target_warehouse)) return;
    FOR_MILL_CLEARED_FIELDS.forEach((f) => { row[f] = ""; });
}

// Team feedback 12 (10 Dec 2026), MAD-188 / MAD-198: Actual Ready Qty is the
// actual (scale) weight on every row and can be typed again (team feedback 9,
// Q9-3 had locked it to the section weight). Fetch fills a Sales Order row
// with Deliver as Qty off with the section weight as a starting value.
function fwo_prefills_section_weight(row) {
    return !!(row && row.sales_order && !cint(row.deliver_as_qty) && !cint(row.make_it_unplanned));
}

function fwo_section_weight_qty(row) {
    return flt((flt(row.ready_pieces) * flt(row.length_size) * flt(row.standard_weight)) / 1000, 3);
}

function set_fwo_row_calculations(row) {
    // Mirror server validate() (finish_work_order.py): same formula and the
    // same guard, so Fetch shows Calculated Qty / Section Weight at once
    // instead of 0 until a save. Direct assign - no set_value, so no
    // overproduction popup or other row triggers fire here. Save recomputes.
    if (!flt(row.ready_qty) || !flt(row.ready_pieces) || !flt(row.length_size)) {
        return;
    }
    row.calculated_section_weight =
        (flt(row.ready_qty) * 1000) / (flt(row.ready_pieces) * flt(row.length_size));
    row.calculated_qty =
        (flt(row.ready_pieces) * flt(row.standard_weight) * flt(row.length_size)) / 1000;
}

function update_fwo_work_order_totals(frm) {
    // Mirror server update_totals(): header Total WO Qty/Pieces = sum of
    // Actual Ready Qty / Ready Pieces. Display only — Save still overwrites
    // from the same formula. Do not use calculated_qty (that is Sales FG qty).
    // Direct assign so Fetch silent-autosave sees the totals immediately
    // (frm.set_value is async and would race the 400ms autosave).
    let total_qty = 0;
    let total_pieces = 0;
    (frm.doc.pending_work_orders || []).forEach((row) => {
        total_qty += flt(row.ready_qty);
        total_pieces += flt(row.ready_pieces);
    });
    frm.doc.total_work_order_qty = total_qty;
    frm.doc.total_work_order_pieces = total_pieces;
    frm.refresh_field("total_work_order_qty");
    frm.refresh_field("total_work_order_pieces");
}

function check_weight_variance(frm, cdt, cdn) {
    let row = locals[cdt][cdn];

    if (!row || !row.ready_qty || !row.ready_pieces || !row.length_size || !row.standard_weight) {
        return;
    }

    let calculated = flt(row.ready_qty) * 1000 / (flt(row.ready_pieces) * flt(row.length_size));
    let max_allowed = flt(row.standard_weight) * 1.20;
    let min_allowed = flt(row.standard_weight) * 0.80;
    frappe.model.set_value(cdt, cdn, 'calculated_section_weight', calculated);

    let grid = frm.fields_dict["pending_work_orders"].grid;
    let grid_row = grid.grid_rows_by_docname[cdn];

    if (!grid_row || !grid_row.row) return;

    // fb12 fixes2: the grid shows only as many columns as fit (and the user
    // can change them), so on_grid_fields may hold fewer than 9 fields, or
    // fields with no $input yet. Colour only those that exist; reading
    // on_grid_fields[n].$input of a missing column threw a JS error.
    let colour = (calculated > max_allowed || calculated < min_allowed) ? "#fff0f0" : "";
    (grid_row.on_grid_fields || []).forEach((field) => {
        if (field && field.$input) {
            $(field.$input).css({ "background-color": colour });
        }
    });
    $(grid_row.row).css({ "background-color": colour, "border-left": "" });
}

function set_warehouse_filter(frm, child_table, warehouse) {
    frm.set_query(warehouse, child_table, function(doc, cdt, cdn) {
        if (!frm.doc.company) return {};
        return {
            filters: { company: frm.doc.company }
        };
    });
}

function set_unplanned_checkbox_lock(frm) {
    let grid = frm.fields_dict.pending_work_orders?.grid;
    if (!grid) return;

    (frm.doc.pending_work_orders || []).forEach(row => {
        let grid_row = grid.grid_rows_by_docname[row.name];
        if (!grid_row) return;
        if (row.make_it_unplanned) {
            grid_row.toggle_editable("make_it_unplanned", false);
        }
    });
}

// MAD-235: the item's free stock in the Source Warehouse, as soon as the item is picked
// (before a batch), so the user sees whether there is enough raw material.
function fetch_rm_available_qty(frm, cdt, cdn) {
    let row = locals[cdt][cdn];
    if (!row || !row.item_code || !row.source_warehouse) {
        if (row && flt(row.item_available_qty)) {
            frappe.model.set_value(cdt, cdn, 'item_available_qty', 0);
        }
        return;
    }
    const asked = [row.item_code, row.source_warehouse, row.supplier || ''].join('|');
    frappe.call({
        method: "madhav.madhav.doctype.finish_work_order.finish_work_order.rm_available_qty",
        args: { item_code: row.item_code, warehouse: row.source_warehouse, supplier: row.supplier || null },
        callback: function(r) {
            let now = locals[cdt] && locals[cdt][cdn];
            // the row changed again while this call was out: a newer call fills it
            if (!now || [now.item_code, now.source_warehouse, now.supplier || ''].join('|') !== asked) return;
            frappe.model.set_value(cdt, cdn, 'item_available_qty', flt(r.message));
        }
    });
}

// MAD-235: users who arranged the Raw Materials columns themselves (gear icon) have their own
// column list, which leaves out a new column. Keep "Available in Warehouse" in it, after Qty,
// narrowing the widest column (the last of equals) when the row is full (a grid row holds 10 column widths).
function keep_rm_available_column(frm) {
    const grid = frm.fields_dict.raw_materials && frm.fields_dict.raw_materials.grid;
    if (!grid || grid.__madhav_rm_available) return;
    grid.__madhav_rm_available = true;
    const original = grid.setup_user_defined_columns.bind(grid);
    grid.setup_user_defined_columns = function() {
        original();
        const cols = this.user_defined_columns;
        if (!cols || !cols.length || cols.some(c => c.fieldname === 'item_available_qty')) return;
        const df = (this.docfields || []).find(d => d.fieldname === 'item_available_qty')
            || frappe.meta.get_docfield(this.doctype, 'item_available_qty');
        if (!df) return;
        df.in_list_view = 1;
        df.columns = 1;
        const at = cols.findIndex(c => c.fieldname === 'qty');
        cols.splice(at >= 0 ? at + 1 : cols.length, 0, df);
        const width = () => cols.reduce((total, c) => total + (cint(c.columns) || 2), 0);
        while (width() > 10) {
            let widest = null;
            cols.forEach(c => {
                if (c !== df && (cint(c.columns) || 2) > 1 && (!widest || (cint(c.columns) || 2) >= (cint(widest.columns) || 2))) {
                    widest = c;
                }
            });
            if (!widest) break;
            widest.columns = (cint(widest.columns) || 2) - 1;
        }
    };
}

function fetch_batch_qty(frm, cdt, cdn) {
    let row = locals[cdt][cdn];

    if (row.source_warehouse && row.item_code && row.batch_no) {
        frappe.call({
            method: "erpnext.stock.doctype.batch.batch.get_batch_qty",
            args: {
                batch_no: row.batch_no,
                warehouse: row.source_warehouse,
                item_code: row.item_code
            },
            callback: function(r) {
                let available = flt(r.message);
                frappe.model.set_value(cdt, cdn, 'available_qty', available);
                // Only fill qty when empty — never overwrite BOM/required qty
                // with full batch stock, and never overwrite with 0 (that
                // produced Manufacture SE "qty cannot be zero" on FWO submit).
                if (available > 0 && !flt(row.qty)) {
                    frappe.model.set_value(cdt, cdn, 'qty', available);
                } else if (available > 0 && flt(row.qty) > available) {
                    frappe.msgprint({
                        title: __('Qty Exceeds Batch Stock'),
                        indicator: 'orange',
                        message: __(
                            'Row {0}: batch {1} has only {2} of {3} in {4}, but qty is {5}. Submit will fail until this is corrected.',
                            [row.idx, row.batch_no, available, row.item_code, row.source_warehouse, flt(row.qty)]
                        )
                    });
                } else if (available <= 0) {
                    frappe.msgprint({
                        title: __('No Batch Stock'),
                        indicator: 'orange',
                        message: __(
                            'Batch {0} has 0 qty for item {1} in {2}. Keep a positive Raw Material qty, or pick another batch that matches this item.',
                            [row.batch_no, row.item_code, row.source_warehouse]
                        )
                    });
                }
            }
        });
    }
}

function apply_work_order_filters(frm) {
    if (!frm.doc.date) {
        set_empty_filters(frm);
        return;
    }

    // Server side, so it leaves out Work Orders of Closed / Completed orders,
    // exactly like Fetch Pending Work Orders (Observation 7).
    frappe.call({
        method: 'madhav.api.pending_work_order_pick_lists',
        args: { date: frm.doc.date },
        callback(r) {
            if (!r.message) {
                set_empty_filters(frm);
                return;
            }
            const { sales_orders, wo_numbers, customers } = r.message;

            frm.set_query('sales_order', () => ({
                filters: { name: ['in', sales_orders.length ? sales_orders : ['']] }
            }));

            frm.set_query('wo_number', () => ({
                filters: { name: ['in', wo_numbers.length ? wo_numbers : ['']] }
            }));

            frm.set_query('customer', () => ({
                filters: { name: ['in', customers.length ? customers : ['']] }
            }));
        }
    });
}

function set_empty_filters(frm) {
    frm.set_query('sales_order', () => ({ filters: { name: ['in', ['']] } }));
    frm.set_query('wo_number',   () => ({ filters: { name: ['in', ['']] } }));
    frm.set_query('customer',    () => ({ filters: { name: ['in', ['']] } }));
}
// Team feedback 12, MAD-208: "Correction should be allowed upto 72 hours to
// change quantity, pieces, length, batch." Correct cancels this order's own
// entries and opens an amended copy to correct and submit again.
function add_correct_button(frm) {
    if (frm.doc.docstatus !== 1 || frm.is_new()) return;
    const method = "madhav.madhav.doctype.finish_work_order.correction";
    frappe.call({
        method: `${method}.get_correction_status`,
        args: { name: frm.doc.name },
        callback(r) {
            const s = r.message || {};
            if (!s.allowed || frm.doc.docstatus !== 1) return;
            const left = s.hours_left == null ? "" : __(" ({0} h left)", [s.hours_left]);
            frm.add_custom_button(__("Correct") + left, () => correct_with_plan(frm, method));
            frm.add_custom_button(__("Roll back rows"), () => roll_back_rows(frm));
        },
    });
    show_rolled_back_rows(frm);
}

// MAD-208 (team feedback 17): "alternatively we can plan to roll back the
// production entry to reduce the production of FG, Scrap and to reduce
// consumption of RM connected with this Finish work order." Roll back takes
// back the rows whose batch is not used; the others show why not.
function roll_back_rows(frm) {
    const method = "madhav.madhav.doctype.finish_work_order.roll_back";
    frappe.call({
        method: `${method}.get_roll_back_plan`,
        args: { name: frm.doc.name },
        freeze: true,
        callback(r) {
            const p = r.message || {};
            const rows = p.rows || [];
            const allowed = rows.filter((x) => x.allowed);
            const refused = rows.filter((x) => !x.allowed);
            const esc = frappe.utils.escape_html;
            const label = (x) => __("Row {0}: {1}, batch {2}, {3} t, {4} pcs, in {5}",
                [x.idx, esc(x.item_name || x.item_code || ""), esc(x.batch || ""), x.qty, x.pieces, esc(x.warehouse || "")]);
            let html = "";
            if (allowed.length) {
                html += `<p>${__("Tick the rows to roll back. For each row the stock entry takes the batch out, takes out its scrap and gives back its raw material, at the same value. The Work Order is pending again: make a new Finish Work Order with the right figures.")}</p>`;
                html += allowed.map((x) => `
                    <div class="checkbox" style="margin-bottom: 8px">
                        <label><input type="checkbox" class="roll-back-row" data-row="${esc(x.row)}">
                        <b>${label(x)}</b></label>
                        <ul class="text-muted small" style="margin: 2px 0 0 20px">${(x.effects || []).map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
                    </div>`).join("");
            } else {
                html += `<p>${__("No row of {0} can be rolled back.", [esc(frm.doc.name)])}</p>`;
            }
            if (refused.length) {
                html += `<p style="margin-top: 12px"><b>${__("Not offered:")}</b></p><ul>`
                    + refused.map((x) => (x.reasons || []).map((t) => `<li>${esc(t)}</li>`).join("")).join("")
                    + "</ul>";
            }
            const d = new frappe.ui.Dialog({
                title: __("Roll back rows of {0}", [frm.doc.name]),
                size: "large",
                fields: [{ fieldtype: "HTML", fieldname: "rows_html" }],
                primary_action_label: allowed.length ? __("Roll back") : __("Close"),
                primary_action() {
                    if (!allowed.length) { d.hide(); return; }
                    const picked = d.$wrapper.find("input.roll-back-row:checked").map((i, el) => $(el).attr("data-row")).get();
                    if (!picked.length) {
                        frappe.msgprint(__("Tick the rows to roll back."));
                        return;
                    }
                    const idx = allowed.filter((x) => picked.includes(x.row)).map((x) => "#" + x.idx).join(", ");
                    frappe.confirm(__("Roll back row {0} of {1}? A Disassemble stock entry is made for each row; cancel it to put the row back.", [idx, frm.doc.name]), () => {
                        d.hide();
                        frappe.call({
                            method: `${method}.roll_back_rows`,
                            args: { name: frm.doc.name, rows: picked, confirmed: p.signature || [] },
                            freeze: true,
                            freeze_message: __("Rolling back..."),
                            callback() { frm.reload_doc(); },
                        });
                    });
                },
            });
            d.fields_dict.rows_html.$wrapper.html(html);
            d.show();
        },
    });
}

function show_rolled_back_rows(frm) {
    const rolled = (frm.doc.pending_work_orders || []).filter((r) => r.rolled_back_by);
    if (!rolled.length) return;
    frm.dashboard.add_comment(
        __("Rolled back: {0}. Cancel the stock entry to put a row back.",
            [rolled.map((r) => __("row #{0} by {1}", [r.idx, r.rolled_back_by])).join(", ")]),
        "orange", true);
}

// MAD-208 (15 Dec 2026): Correct also takes back the QC step. The confirm
// lists what will be cancelled or changed; the server refuses if that has
// changed by the time the user confirms.
function correct_with_plan(frm, method) {
    frappe.call({
        method: `${method}.get_correction_plan`,
        args: { name: frm.doc.name },
        freeze: true,
        callback(r) {
            const p = r.message || {};
            const list = (items) => "<ul>" + items.map((t) => `<li>${t}</li>`).join("") + "</ul>";
            if ((p.blockers || []).length) {
                frappe.msgprint({
                    title: __("Production already used"),
                    indicator: "red",
                    message: __("{0} can't be corrected because the stock it made has been used:", [frm.doc.name])
                        + list(p.blockers) + __("Cancel or change those first.")
                        + "<br>" + __("To fix only the rows whose stock is not used, use <b>Roll back rows</b>."),
                });
                return;
            }
            let msg = __("Correct {0}? Its stock entries and reservations are cancelled, and an amended copy opens. Correct quantity, pieces, length or batch there and submit it to book the production again.", [frm.doc.name]);
            if ((p.changes || []).length) {
                msg += "<br><br><b>" + __("Correct will also:") + "</b>" + list(p.changes);
            }
            frappe.confirm(msg, () => frappe.call({
                method: `${method}.correct_finish_work_order`,
                args: { name: frm.doc.name, confirmed: p.signature || [] },
                freeze: true,
                freeze_message: __("Cancelling and making the amended copy..."),
                callback(res) {
                    if (res.message) frappe.set_route("Form", "Finish Work Order", res.message);
                },
            }));
        },
    });
}
