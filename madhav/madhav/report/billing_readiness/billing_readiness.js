// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

// Feedback 14: what to clear before "Delivery Note first" starts. Read-only list.
frappe.query_reports["Billing Readiness"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: "MADHAV UDYOG PRIVATE LIMITED",
			reqd: 1,
		},
		{
			fieldname: "start_date",
			label: __("Delivery Note first from"),
			fieldtype: "Date",
		},
		{
			fieldname: "look_back_days",
			label: __("Look back days"),
			fieldtype: "Int",
			default: 30,
		},
	],
	onload(report) {
		if (report.get_filter_value("start_date")) return;
		frappe
			.call("madhav.madhav.report.billing_readiness.billing_readiness.default_start_date")
			.then((r) => r.message && report.set_filter_value("start_date", r.message));
	},
};
