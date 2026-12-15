// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

// Audit 12 Dec 2026, gap 8: drafts older than N days. A list only: nothing is deleted or mailed.
frappe.query_reports["Old Drafts"] = {
	filters: [
		{
			fieldname: "days",
			label: __("Older than (days)"),
			fieldtype: "Int",
			default: 7,
		},
		{
			fieldname: "document_type",
			label: __("Document Type"),
			fieldtype: "Select",
			options: [
				"",
				"Delivery Note",
				"Sales Invoice",
				"Stock Entry",
				"Batch Wise Reservation Tool",
				"Payment Entry",
				"Finish Work Order",
				"Stock Transfer",
			].join("\n"),
		},
		{ fieldname: "owner", label: __("Owner"), fieldtype: "Link", options: "User" },
	],
};
