// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// MAD-160 (team feedback 18): the party's ledger with each receipt split into bank, TDS and discount.

frappe.query_reports["Customer Ledger Receipt Split"] = {
    filters: [
        {
            fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
            default: frappe.defaults.get_user_default("Company"),
        },
        {
            fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
            default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
        },
        {
            fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
            default: frappe.datetime.get_today(),
        },
        {
            fieldname: "party_type", label: __("Party Type"), fieldtype: "Select",
            options: ["Customer", "Supplier"], default: "Customer", reqd: 1,
            on_change: () => frappe.query_report.set_filter_value("party", ""),
        },
        {
            fieldname: "party", label: __("Party"), fieldtype: "Dynamic Link", reqd: 1,
            get_options: () => frappe.query_report.get_filter_value("party_type") || "Customer",
        },
        {
            fieldname: "account", label: __("Account"), fieldtype: "Link", options: "Account",
            get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company"), is_group: 0 } }),
        },
        {
            // Team feedback 22 (22 Dec 2026): the invoices of a receipt on one line, all named in the Remarks.
            fieldname: "one_line_per_receipt", label: __("One Line per Receipt"), fieldtype: "Check", default: 0,
        },
    ],
    formatter(value, row, column, data, default_formatter) {
        value = default_formatter(value, row, column, data);
        if (data && data.bold) value = `<b>${value}</b>`;
        return value;
    },
};
