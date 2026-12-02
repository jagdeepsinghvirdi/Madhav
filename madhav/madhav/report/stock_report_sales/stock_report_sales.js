// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Stock Report-Sales"] = {
    "filters": [
        {
            fieldname: "warehouse",
            label: __("Warehouse"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.db.get_link_options("Warehouse", txt);
            }
        },
        {
            fieldname: "customer",
            label: __("Customer Name"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.db.get_link_options("Customer", txt);
            },
            description: __("With a customer chosen, free stock (no order) is not shown")
        },
        {
            fieldname: "sales_order",
            label: __("Sales Order"),
            fieldtype: "Link",
            options: "Sales Order",
            description: __("With an order filter set, free stock (no order) is not shown")
        },
        {
            fieldname: "po_no",
            label: __("Customer PO No"),
            fieldtype: "Data"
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
            fieldname: "item_code",
            label: __("Item"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.db.get_link_options("Item", txt);
            }
        },
        {
            fieldname: "show_batch_no",
            label: __("Show Batch No"),
            fieldtype: "Check",
            default: 0
        }
    ]
};
