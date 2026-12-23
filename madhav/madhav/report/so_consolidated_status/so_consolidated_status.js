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
            // Team feedback 13 (14 Dec 2026, MAD-202): several PO numbers, as Sales Order.
            fieldname: "po_no",
            label: __("PO No"),
            fieldtype: "MultiSelectList",
            get_data: function(txt) {
                return frappe.xcall("madhav.madhav.report.po_sheet.po_sheet.po_number_options", {
                    txt: txt,
                    // only the chosen parties' PO numbers (team feedback 23)
                    party_name: JSON.stringify(frappe.query_report.get_filter_value("party_name") || []),
                });
            }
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
            // MAD-245 (team feedback 18): one line per party, no order or item lines.
            fieldname: "summarize_party_wise",
            label: __("Summarize Party-Wise"),
            fieldtype: "Check",
            default: 0,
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
