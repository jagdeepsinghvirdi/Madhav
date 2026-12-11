// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["SO Consolidated Status"] = {
    "filters": [
        {
            fieldname: "type",
            label: __("Type"),
            fieldtype: "Select",
            options: ["", "Trading", "Manufacturing"],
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
            fieldname: "po_no",
            label: __("PO No"),
            fieldtype: "Data"
        },
        {
            fieldname: "order_status",
            label: __("Order Status"),
            fieldtype: "Select",
            options: ["", "Incomplete", "Complete"],
            default: "Incomplete",
            description: __("Complete: nothing left to dispatch on any line, or the order is Completed / Closed"),
        },
        {
            fieldname: "sort_by",
            label: __("Sort By"),
            fieldtype: "Select",
            options: ["Sales Order Date", "Sales Order No"],
            default: "Sales Order Date",
        }
    ]
};
