// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

// Team feedback 6 (2 Dec 2026): Pending Sales Order Sheet showed the same
// orders as SO Consolidated Status, so the two were merged. Opening this report
// opens SO Consolidated Status with Order Status "Incomplete" and the same filters.
frappe.query_reports["Pending Sales Order Sheet"] = {
    filters: [],
    onload: function () {
        const keep = ["type", "sales_order", "from_date", "to_date", "party_name", "item_code", "po_no"];
        // Filters come in the URL (bookmark) or as route options (opened from code).
        const options = Object.assign({}, frappe.utils.get_query_params(), frappe.route_options || {});
        const filters = { order_status: "Incomplete" };
        keep.forEach(function (key) {
            if (options[key]) filters[key] = options[key];
        });
        frappe.show_alert({
            message: __("Pending Sales Order Sheet is now part of SO Consolidated Status (Order Status: Incomplete)."),
            indicator: "blue",
        });
        frappe.set_route("query-report", "SO Consolidated Status", filters);
    },
};
