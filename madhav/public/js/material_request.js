frappe.ui.form.on('Material Request', {
    validate(frm) {
        if (frm.doc.company === "MADHAV UDYOG PRIVATE LIMITED") {
            frm.set_value("naming_series", "MUMR.YY.-");
        } else if (frm.doc.company === "MADHAV STELCO PRIVATE LIMITED") {
            frm.set_value("naming_series", "MSMR.YY.-");
        } 
	},
	cost_center: function (frm) {
        update_items_fields(frm);
    },
    branch: function (frm) {
        update_items_fields(frm);
    },
	validate: function(frm) {
		update_items_fields(frm);
	},
	refresh: function(frm){
		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(
				__("Sales Order"),
				() => frm.events.get_items_from_sales_order(frm),
				__("Get Items From")
			);
		}
	},
	// Team feedback 23 (24 Dec 2026, point 9): order lines in one wide table with a filter under each
	// column, instead of the narrow list of orders that loaded 20 at a time.
	get_items_from_sales_order: function (frm) {
		return madhav.row_picker({
			title: __("Get Items From Sales Order"),
			key: "name",
			fields: [
				{
					fieldtype: "Link", fieldname: "customer", label: __("Customer"), options: "Customer",
					default: frm.doc.customer || undefined,
				},
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Link", fieldname: "sales_order", label: __("Sales Order"), options: "Sales Order",
					get_query: () => ({ filters: { docstatus: 1, company: frm.doc.company } }),
				},
				{ fieldtype: "Column Break" },
				{ fieldtype: "Date", fieldname: "delivery_date", label: __("Delivery Date up to") },
			],
			columns: [
				{ key: "sales_order", label: __("Sales Order"), width: 130 },
				{ key: "customer_name", label: __("Customer Name"), width: 210 },
				{ key: "po_no", label: __("Customer PO No"), width: 140 },
				{ key: "delivery_date", label: __("Delivery Date"), type: "Date", width: 105 },
				{ key: "item_code", label: __("Item Code"), width: 90 },
				{ key: "item_name", label: __("Item Name"), width: 200 },
				{ key: "length_size", label: __("Length"), type: "Float", width: 75 },
				{ key: "assorted_length", label: __("Assorted Length"), width: 110 },
				{ key: "pending_pieces", label: __("Pcs"), type: "Int", width: 65 },
				{ key: "pending_qty", label: __("Qty"), type: "Float", width: 80 },
				{ key: "rate", label: __("Rate"), type: "Float", width: 85 },
			],
			empty: __("No trading order lines are left to request with these filters."),
			note: (rows) => __("{0} lines ticked: {1} pcs, {2} t", [
				rows.length, rows.reduce((sum, r) => sum + cint(r.pending_pieces), 0), flt(rows.reduce((sum, r) => sum + flt(r.pending_qty), 0), 3),
			]),
			fetch: (values) => frappe.xcall("madhav.doc_events.material_request.pending_order_lines", {
				filters: { ...values, company: frm.doc.company },
				exclude_rows: (frm.doc.items || []).map((row) => row.sales_order_item).filter(Boolean),
			}),
			action(keys, dialog, rows) {
				// a new form opens with one blank row; ERPNext's own picker drops it too
				const blank = (frm.doc.items || []).filter((row) => !row.item_code);
				blank.forEach((row) => frappe.model.clear_doc(row.doctype, row.name));
				frm.refresh_field("items");
				frappe.call({
					type: "POST",
					method: "frappe.model.mapper.map_docs",
					args: {
						method: "madhav.doc_events.material_request.make_material_request",
						source_names: [...new Set(rows.map((row) => row.sales_order))],
						target_doc: frm.doc,
						args: { filtered_children: keys, filter_criteria: {} },
					},
					freeze: true,
					freeze_message: __("Adding the rows..."),
					callback(r) {
						if (r.exc) return;
						frappe.model.sync(r.message);
						frm.dirty();
						frm.refresh();
						dialog.hide();
					},
				});
			},
		});
	},
})

function update_items_fields(frm) {
    if (!frm.doc.items) return;

    frm.doc.items.forEach(row => {

        if (frm.doc.cost_center) {
            frappe.model.set_value(row.doctype, row.name, "cost_center", frm.doc.cost_center);
        }

        if (frm.doc.branch) {
            frappe.model.set_value(row.doctype, row.name, "branch", frm.doc.branch);
        }

    });

    frm.refresh_field('items');
}

frappe.ui.form.on('Material Request Item', {
	qty: function (frm,cdt,cdn) {
		console.log("chekcing for MR................")
		let d = locals[cdt][cdn];
		frappe.db.get_value("Stock Settings", 'Stock Settings','calculate_conversion_factor_based_on_stock_quantity_and_quantity', function (r) {
			if (cint(r.calculate_conversion_factor_based_on_stock_quantity_and_quantity) == 1) {
				if(d.qty > 0){
					frappe.model.set_value(cdt, cdn, "conversion_factor", flt(d.stock_qty/d.qty));
				}
			}
		});
	},
	stock_qty: function (frm,cdt,cdn) {
		let d = locals[cdt][cdn];
		frappe.db.get_value("Stock Settings", 'Stock Settings','calculate_conversion_factor_based_on_stock_quantity_and_quantity', function (r) {
			if (cint(r.calculate_conversion_factor_based_on_stock_quantity_and_quantity) == 1) {
				if(d.qty > 0){
					frappe.model.set_value(cdt, cdn, "conversion_factor", flt(d.stock_qty/d.qty));
				}
			}
		});
	},
});