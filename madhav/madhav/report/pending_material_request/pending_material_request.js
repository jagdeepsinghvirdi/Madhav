// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

// MAD-256 (21 Dec 2026): Material Request lines with the qty, length and pieces requested beside
// what came in on Purchase Receipts, the excess and what is still pending.
frappe.query_reports["Pending Material Request"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "from_date",
			label: __("From MR Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "to_date",
			label: __("To MR Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: ["Pending", "Fulfilled", "All"],
			default: "Pending",
		},
		{
			fieldname: "against_sales_order",
			label: __("Sales Order lines only"),
			fieldtype: "Check",
			default: 1,
		},
		{
			fieldname: "material_request",
			label: __("Material Request"),
			fieldtype: "Link",
			options: "Material Request",
		},
		{
			fieldname: "customer",
			label: __("Customer"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "sales_order",
			label: __("Sales Order"),
			fieldtype: "Link",
			options: "Sales Order",
		},
		{
			fieldname: "item_code",
			label: __("Item"),
			fieldtype: "Link",
			options: "Item",
		},
		{
			fieldname: "supplier",
			label: __("Supplier"),
			fieldtype: "Link",
			options: "Supplier",
		},
	],
	formatter: function (value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (!data) return value;
		if (column.fieldname === "excess_qty" && data.excess_qty > 0) {
			value = `<span style="color: var(--orange-600)">${value}</span>`;
		} else if (column.fieldname === "pending_qty" && data.pending_qty > 0) {
			value = `<span style="color: var(--red-600)">${value}</span>`;
		} else if (column.fieldname === "status" && data.status) {
			const color = { Fulfilled: "green", "Partly Received": "orange", Pending: "red" }[data.status] || "gray";
			value = `<span class="indicator-pill ${color}">${value}</span>`;
		}
		return value;
	},
};
