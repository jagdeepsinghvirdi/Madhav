// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["PO Sheet"] = {
    "filters": [
        {   fieldname: "type",
            "label": __("Type"),
            "fieldtype": "Select",
            "options": ["", "Trading", "Manufacturing"],
            "default": "Manufacturing",
        },
        {
            fieldname: "sales_order",
            label: __("Sales Order"),
            fieldtype: "Link",
            options: "Sales Order"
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
            fieldname: "po_no",
            label: __("PO No"),
            fieldtype: "Data"
        },
        {
            "fieldname": "show_batch_wise",
            "label": "Show Batch Wise",
            "fieldtype": "Check",
            "default": 0
        },
        {
            fieldname: "order_status",
            label: __("Order Status"),
            fieldtype: "Select",
            options: ["", "Incomplete", "Complete"],
            description: __("Complete: nothing left to dispatch, or the order is Completed / Closed"),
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
        // Team (30 Nov 2026): open these two from the PO Sheet, with its filters.
        ["FG Pending To Roll", "Pending Sales Order Sheet"].forEach(function (name) {
            report.page.add_inner_button(__(name), function () {
                madhav_open_from_po_sheet(name, report.get_filter_values());
            }, __("Open"));
        });
    }
};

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