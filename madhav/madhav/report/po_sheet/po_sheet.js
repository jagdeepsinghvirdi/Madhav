// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["PO Sheet"] = {
    "filters": [
        {
            // Team feedback 6 (2 Dec 2026): FG Pending To Roll as a view of the PO Sheet.
            fieldname: "view",
            label: __("View"),
            fieldtype: "Select",
            options: ["Lines", "FG Pending To Roll"],
            default: "Lines",
        },
        {   fieldname: "type",
            "label": __("Type"),
            "fieldtype": "Select",
            "options": ["", "Trading", "Manufacturing"],
            "default": "Manufacturing",
        },
        {
            // Team feedback 12 (10 Dec 2026, MAD-202): several orders, as Party Name and Item.
            fieldname: "sales_order",
            label: __("Sales Order"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.db.get_link_options("Sales Order", txt);
            }
        },

        {
            fieldname: "from_date",
            label: __("From Delivery Date"),
            fieldtype: "Date"
        },

        {
            fieldname: "to_date",
            label: __("To Delivery Date"),
            fieldtype: "Date"
        },

        {
            fieldname: "party_name",
            label: __("Party Name"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.db.get_link_options("Customer", txt);
            }
        },

        {
            fieldname: "item_code",
            label: __("Item"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.db.get_link_options("Item", txt);
            }
        },
        
        {
            // Team feedback 13 (14 Dec 2026, MAD-202): several PO numbers, as Sales Order.
            fieldname: "po_no",
            label: __("PO No"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.xcall("madhav.madhav.report.po_sheet.po_sheet.po_number_options", { txt: txt });
            }
        },
        {
            "fieldname": "show_batch_wise",
            "label": "Show Batch Wise",
            "fieldtype": "Check",
            "default": 0,
            // Team feedback 10, 3.3 (8 Dec 2026): the batch view adds a Batch column,
            // so Frappe builds a new table and the filter row under the column
            // headings was cleared. Keep those filters across the toggle.
            on_change: function (report) {
                madhav_po_sheet_remember_column_filters(report);
                report.refresh(true);
            },
        },
        {
            fieldname: "order_status",
            label: __("Order Status"),
            fieldtype: "Select",
            options: ["", "Incomplete", "Complete"],
            description: __("Complete: nothing left to dispatch on every line of the order, or the order is Completed / Closed"),
        },
        {
            fieldname: "sort_by",
            label: __("Sort By"),
            fieldtype: "Select",
            options: ["Sales Order Date", "Sales Order No"],
            default: "Sales Order Date",
        }
    ],

    onload: function (report) {
        // Team (30 Nov 2026): open the order view from the PO Sheet, with its filters.
        // Pending Sales Order Sheet was merged into SO Consolidated Status (feedback 6).
        report.page.add_inner_button(__("SO Consolidated Status"), function () {
            madhav_open_from_po_sheet("SO Consolidated Status", report.get_filter_values());
        }, __("Open"));
        report.page.add_inner_button(__("FG Pending To Roll"), function () {
            report.set_filter_value("view", "FG Pending To Roll");
        }, __("Open"));
    },

    get_datatable_options: function (options) {
        // Team feedback 7 (3 Dec 2026): Total row. With Show Batch Wise a line
        // has a row per batch; its order figures are counted once.
        options.hooks = Object.assign({}, options.hooks, {
            columnTotal: function (values, cell) {
                return madhav_po_sheet_column_total(this, values, cell, frappe.query_report && frappe.query_report.data);
            },
        });
        return options;
    },

    formatter: function (value, row, column, data, default_formatter) {
        if (column && column.fieldname === "rate" && (value === "" || value == null)) {
            return "";
        }
        // Total row (the datatable passes no row data): a total left empty on purpose
        // stays blank; the number formatter would show "" as 0.000.
        if (column && !data && MADHAV_PO_SHEET_MIXED_FIELDS.includes(column.fieldname)
            && (value === "" || value == null)) {
            return "";
        }
        value = default_formatter(value, row, column, data);
        if (data && data.is_group) {
            value = "<b>" + value + "</b>";
        }
        return value;
    },

    after_datatable_render: function (datatable) {
        // FG Pending To Roll view: size + grade rows open, their order lines one level down.
        if (frappe.query_report && frappe.query_report.tree_report) {
            datatable.rowmanager.setTreeDepth(1);
        }
        madhav_po_sheet_restore_column_filters(datatable);
    },
};

// Column filters (the row under the headings) by column, so they survive a new table.
function madhav_po_sheet_remember_column_filters(report) {
    const datatable = report && report.datatable;
    if (!datatable || !datatable.columnmanager) return;
    const applied = datatable.columnmanager.getAppliedFilters();
    const saved = {};
    Object.keys(applied).forEach(function (col_index) {
        const column = datatable.getColumn(cint(col_index));
        const key = column && (column.fieldname || column.id);
        if (key) saved[key] = applied[col_index];
    });
    report.madhav_column_filters = saved;
}

function madhav_po_sheet_restore_column_filters(datatable) {
    const report = frappe.query_report;
    const saved = report && report.madhav_column_filters;
    if (!saved || !datatable || !datatable.columnmanager) return;
    report.madhav_column_filters = null;
    const filters = {};
    datatable.getColumns().forEach(function (column) {
        const key = column.fieldname || column.id;
        if (key && saved[key]) filters[column.colIndex] = saved[key];
    });
    if (!Object.keys(filters).length) return;
    Object.keys(filters).forEach(function (col_index) {
        const input = datatable.header.querySelector(".dt-cell--col-" + col_index + " .dt-filter");
        if (input) input.value = filters[col_index];
    });
    datatable.columnmanager.applyFilter(filters);
}

function madhav_open_from_po_sheet(report_name, values) {
    const keep = ["type", "sales_order", "from_date", "to_date", "party_name", "item_code", "po_no", "order_status"];
    const filters = {};
    keep.forEach(function (key) {
        const v = values[key];
        if (v && !(Array.isArray(v) && !v.length)) {
            filters[key] = v;
        }
    });
    frappe.set_route("query-report", report_name, filters);
}

// The Excel / CSV export builds the same Total row in Python
// (po_sheet.export_total_row): keep these lists in step with it.
// Figures of the order line, the same on every batch row of the line.
// Dispatch is per batch row (team feedback 10, 3.2): it adds up like any column.
const MADHAV_PO_SHEET_LINE_FIELDS = [
    "pcs", "total_weight", "balance_pcs", "balance_weight",
];
// Worked out per batch row against the line's figures: no total when a line has several rows.
const MADHAV_PO_SHEET_MIXED_FIELDS = ["pending_ready_pc", "pending_ready_weight", "rfd_pc", "rfd"];

// No total: lengths and rates don't add up. Return "" (null lets the datatable
// sum the column itself); the formatter keeps an empty Rate blank, not ₹ 0.00.
const MADHAV_PO_SHEET_NO_TOTAL_FIELDS = ["length", "new_length", "assorted_length", "rate"];

function madhav_po_sheet_column_total(datatable, values, cell, data) {
    const fieldname = cell.column.fieldname || cell.column.id;
    if (MADHAV_PO_SHEET_NO_TOTAL_FIELDS.includes(fieldname)) return "";
    const line_field = MADHAV_PO_SHEET_LINE_FIELDS.includes(fieldname);
    const mixed_field = MADHAV_PO_SHEET_MIXED_FIELDS.includes(fieldname);
    if (data && (line_field || mixed_field)) {
        const rows = (datatable.bodyRenderer.visibleRows || [])
            .map((r) => data[r.meta.rowIndex])
            .filter((d) => d);
        const lines = {};
        let total = 0;
        let repeated = false;
        rows.forEach((d, i) => {
            const key = d.sales_order_item || "row-" + i;
            if (lines[key]) {
                repeated = true;
                return;
            }
            lines[key] = true;
            total += flt(d[fieldname]);
        });
        if (line_field) return total;
        if (repeated) return "";
    }
    return frappe.utils.report_column_total(values, cell);
}
