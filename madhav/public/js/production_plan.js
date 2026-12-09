function fill_customer_po(frm) {
    const pending = (frm.doc.sales_orders || []).filter((row) => {
        return row.sales_order && !row.po_no && !(frm._customer_po_fetched || {})[row.name];
    });
    if (!pending.length) {
        return;
    }

    frm._customer_po_fetched = frm._customer_po_fetched || {};
    pending.forEach((row) => {
        frm._customer_po_fetched[row.name] = true;
    });

    frappe.db.get_list("Sales Order", {
        filters: { name: ["in", pending.map((row) => row.sales_order)] },
        fields: ["name", "po_no"],
        limit: pending.length,
    }).then((orders) => {
        const po_by_so = {};
        (orders || []).forEach((order) => {
            po_by_so[order.name] = order.po_no || "";
        });
        pending.forEach((row) => {
            row.po_no = po_by_so[row.sales_order] || "";
        });
        frm.refresh_field("sales_orders");
    });
}

frappe.ui.form.on('Production Plan', {
    refresh: function(frm) {
        fill_customer_po(frm);
        if (frm.doc.docstatus === 1) {
            if (frm.doc.status !== "Completed") {
                let items = frm.events.get_items_for_work_order(frm);

				if (items?.length && frm.doc.status !== "Closed") {
                    frm.remove_custom_button('Work Order / Subcontract PO', 'Create');
                    frm.add_custom_button(
                        __("Work Order or Subcontract PO"),
                        () => {
                            frm.trigger("make_work_order_custom");
                            // console.log("triggered")
                        },
                        __("Create")
                    );
                }
            }
        }
        // Show button only if Production Plan is submitted
        // Audit 8 Dec 2026 (MAD-172): no Cutting Plan was ever made; the button is hidden
        // (set frm.madhav_show_cutting_plan = true to show it again).
        if (frm.doc.docstatus === 1 && frm.madhav_show_cutting_plan) {
            frm.add_custom_button('Create Cutting Plan', function() {
                let source_warehouse = frm.doc.source_warehouse;
                let target_warehouse = frm.doc.fg_warehouse;

                frappe.new_doc("Cutting Plan", {
                    production_plan: frm.doc.name,  // link back to Production Plan
                    company: frm.doc.company,
                    target_qty: frm.doc.total_planned_qty,  // use Production Plan qty field
                    default_source_warehouse: source_warehouse,
                    default_finished_goods_warehouse: target_warehouse,
                    date: frappe.datetime.now_datetime(),
                });

                // Wait for Cutting Plan form to open
                setTimeout(function() {
                    let cutting_plan_form = cur_frm;
                    if (cutting_plan_form && cutting_plan_form.doctype === 'Cutting Plan') {
                        cutting_plan_form.set_value('default_source_warehouse', source_warehouse);

                        // Map items from Production Plan child table
                        let production_plan_items = frm.doc.po_items || [];

                        production_plan_items.forEach(d => {
                            let row = cutting_plan_form.add_child('cut_plan_detail');
                            row.item_code = d.item_code;
                            row.source_warehouse = d.warehouse || source_warehouse;
                            row.qty = d.planned_qty || d.qty;
                        });

                        cutting_plan_form.refresh_field('cut_plan_detail');
                    }
                }, 1000);
            });
        }
    },
    get_items_for_work_order(frm) {
		let items = frm.doc.po_items;
		if (frm.doc.sub_assembly_items?.length) {
			items = [...items, ...frm.doc.sub_assembly_items];
		}

		let has_items =
			items.filter((item) => {
				if (item.planned_qty) {
					return item.planned_qty > item.ordered_qty;
				} else {
					return item.qty > (item.received_qty || item.ordered_qty);
				}
			}) || [];

		return has_items;
	},
    make_work_order_custom(frm) {
		frappe.call({
			method: "make_work_order",
			freeze: true,
			doc: frm.doc,
			callback: function () {
				frm.reload_doc();
                update_latest_work_order(frm);
			},
		});
	},
    get_items(frm) {
        // Wait for ERPNext to finish populating rows
        frappe.after_ajax(() => {
            populate_all_rows(frm);
        });
    },
    get_sales_orders(frm) {
        // Delay required because rows are added asynchronously
        setTimeout(() => {
            populate_customer_names(frm);
        }, 500);
    },
});
function update_latest_work_order(frm) {
    frappe.call({
        method: "madhav.api.update_latest_wo_from_pp", // server method
        args: {
            production_plan: frm.doc.name
        },
        freeze: true,
        callback: function (r) {
            frm.reload_doc();
            const failed = (r.message && r.message.failed) || [];
            if (!failed.length) {
                frappe.msgprint("✅ Work Order updated from Production Plan!");
                return;
            }
            // Team feedback 8: a Work Order that could not be submitted stays a draft
            // with the plan's details; say which one and what to do.
            const rows = failed.map(f =>
                `<li><a href="/app/work-order/${encodeURIComponent(f.work_order)}">${frappe.utils.escape_html(f.work_order)}</a>: ${frappe.utils.escape_html(f.error)}</li>`
            ).join("");
            frappe.msgprint({
                title: __("Work Order not submitted"),
                indicator: "orange",
                message: `<p>${__("These Work Orders were created with the plan's details but are still drafts:")}</p>
                    <ul>${rows}</ul>
                    <p>${__("Open each one, fill in the missing value (for example the Source Warehouse of the raw material), and submit it. Do not use Create > Work Order again: that would make a second Work Order.")}</p>`,
            });
        }
    });
}
function populate_customer_names(frm) {
    (frm.doc.sales_orders || []).forEach(row => {
        if (row.sales_order && !row.customer_name) {
            frappe.db.get_value(
                "Sales Order",
                row.sales_order,
                ["customer", "customer_name"],
                (r) => {
                    if (r) {
                        row.customer = r.customer;
                        row.customer_name = r.customer_name;
                        frm.refresh_field("sales_orders");
                    }
                }
            );
        }
    });
}

frappe.ui.form.on("Production Plan Item", {
    item_code: function (frm, cdt, cdn) {
        fetch_so_item_pcs(frm, cdt, cdn);
    },
});
function populate_all_rows(frm) {
    (frm.doc.po_items || []).forEach(row => {
        fetch_so_item_pcs(frm, row.doctype, row.name);
    });
}
function fetch_so_item_pcs(frm, cdt, cdn) {
    let row = locals[cdt][cdn];

    if (!row.sales_order || !row.item_code) return;

    frappe.call({
        method: "madhav.api.get_so_item_pcs",
        args: {
            sales_order: row.sales_order,
            item_code: row.item_code,
            sales_order_item: row.sales_order_item,
            planned_qty: row.planned_qty || 0,
            row_id: cdn
        },
        callback(r) {
            console.log(r)
            if (r.message) {
                const row_id = r.message.row_id;
    
                frappe.model.set_value(cdt, row_id, "length_size_m", r.message.length_size || 0);
                // frappe.model.set_value(cdt, row_id, "pieces", r.message.pieces || 0);
                frappe.model.set_value(cdt, row_id, "po_no", r.message.po_no || "");
                // frappe.model.set_value(cdt, row_id, "section_weight", r.message.total_weight || "");
                // frappe.model.set_value(cdt, row_id, "planned_qty", r.message.planned_qty || 0);
                frappe.model.set_value(cdt, row_id, "assorted_length", r.message.assorted_length || "");
                frappe.model.set_value(cdt, row_id, "pending_qty", r.message.planned_qty || 0);
                frappe.model.set_value(cdt, row_id, "customers_purchase_order", r.message.po_no || "");
                frappe.model.set_value(cdt, row_id, "customer", r.message.customer || "");
                frappe.model.set_value(cdt, row_id, "customer_name", r.message.customer_name || "");
            }
        }
    });
}

frappe.ui.form.on("Production Plan Sales Order", {
    sales_order(frm, cdt, cdn) {
        const row = locals[cdt][cdn];

        if (!row.sales_order) {
            row.customer_name = "";
            frm.refresh_field("sales_orders");
            return;
        }

        frappe.db.get_value(
            "Sales Order",
            row.sales_order,
            ["customer", "customer_name", "po_no"],
            (r) => {
                if (r) {
                    row.customer = r.customer;
                    row.customer_name = r.customer_name;
                    row.po_no = r.po_no || "";
                    frm.refresh_field("sales_orders");
                }
            }
        );
    }
});

// The Sales Order picker on the plan also lists orders whose planned quantity
// was given back (closed / cancelled Work Order, Party Transfer). Link-field
// searches don't go through override_whitelisted_methods, so point the query
// at Madhav's version directly (after ERPNext's own setup_queries).
frappe.ui.form.on("Production Plan", {
	onload(frm) {
		madhav_set_sales_order_query(frm);
	},
	refresh(frm) {
		madhav_set_sales_order_query(frm);
	},
});

function madhav_set_sales_order_query(frm) {
	frm.set_query("sales_order", "sales_orders", () => ({
		query: "madhav.madhav.override.production_plan.sales_order_query",
		filters: {
			company: frm.doc.company,
			item_code: frm.doc.item_code,
		},
	}));
}

// Team feedback 11, C4 (MAD-177): For Mill stock that fits each plan row.
// The planner ticks batches and pieces; only what is ticked is reserved for
// the row's order line (Batch Wise Reservation Tool), then the plan rows are
// worked out again. No automatic rule, nothing reserved without a tick.
frappe.ui.form.on("Production Plan", {
	refresh(frm) {
		const has_rows = (frm.doc.po_items || []).some((r) => r.sales_order_item);
		if (frm.doc.docstatus === 0 && !frm.is_new() && has_rows) {
			frm.add_custom_button(__("For Mill Stock"), () => madhav_for_mill_stock(frm));
		}
	},
});

function madhav_for_mill_stock(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the plan first."));
		return;
	}
	frappe.call({
		method: "madhav.madhav.utils.for_mill_plan.get_for_mill_stock",
		args: { production_plan: frm.doc.name },
		freeze: true,
		callback: (r) => {
			const data = r.message || {};
			const rows = (data.rows || []).filter((row) => (row.batches || []).length);
			if (!rows.length) {
				frappe.msgprint(__("No free stock in {0} fits the rows of this plan (same item, the order's length or longer).",
					[frappe.utils.escape_html(data.warehouse || "For Mill")]));
				return;
			}
			madhav_for_mill_dialog(frm, data.warehouse, rows);
		},
	});
}

function madhav_for_mill_dialog(frm, warehouse, rows) {
	const esc = frappe.utils.escape_html;
	const fmt = (v) => format_number(flt(v), null, 3);
	const qty_of = (b, pcs) => {
		pcs = cint(pcs);
		if (pcs <= 0) return 0;
		if (pcs >= cint(b.pieces)) return flt(b.qty);
		return Math.floor((flt(b.qty) * pcs / cint(b.pieces)) * 1000) / 1000;
	};
	const length_of = (row) => (row.assorted_length ? esc(row.assorted_length)
		: (flt(row.length_size) > 0 ? `${fmt(row.length_size)} m` : __("any length")));

	const body = rows.map((row, ri) => {
		const lines = row.batches.map((b, bi) => `
			<tr>
				<td><input type="checkbox" class="madhav-fm-pick" data-row="${ri}" data-batch="${bi}"></td>
				<td>${esc(b.batch_no)}</td>
				<td>${fmt(b.length)} m${b.longer ? ` <span class="text-warning" title="${__("Longer: to be cut")}">*</span>` : ""}</td>
				<td class="text-right">${cint(b.pieces)}</td>
				<td class="text-right">${fmt(b.qty)}</td>
				<td class="text-right">${b.age_days == null ? "" : cint(b.age_days)}</td>
				<td><input type="number" min="1" step="1" max="${cint(b.pieces)}" class="form-control input-xs madhav-fm-pcs"
					data-row="${ri}" data-batch="${bi}" value="" placeholder="0" style="width:80px"></td>
			</tr>`).join("");
		return `
			<div style="margin-bottom:16px">
				<p><b>${__("Row")} #${cint(row.idx)}: ${esc(row.item_code)}</b>, ${length_of(row)},
					${esc(row.sales_order)} ${esc(row.customer_name || "")}.
					${__("Plan")}: <b>${fmt(row.planned_qty)} t / ${cint(row.pieces)} ${__("pcs")}</b>.
					${__("Ticked")}: <b class="madhav-fm-total" data-row="${ri}">0 ${__("pcs")}, 0 t</b></p>
				<table class="table table-bordered table-sm">
					<thead><tr>
						<th></th><th>${__("Batch")}</th><th>${__("Length")}</th>
						<th class="text-right">${__("Free Pcs")}</th><th class="text-right">${__("Qty")}</th>
						<th class="text-right">${__("Age (days)")}</th><th>${__("Pieces to Reserve")}</th>
					</tr></thead>
					<tbody>${lines}</tbody>
				</table>
			</div>`;
	}).join("");

	const collect = () => {
		const picks = [];
		const totals = rows.map(() => ({ pcs: 0, qty: 0 }));
		d.$wrapper.find(".madhav-fm-pick:checked").each(function () {
			const ri = cint($(this).attr("data-row"));
			const bi = cint($(this).attr("data-batch"));
			const b = rows[ri].batches[bi];
			const pcs = cint(d.$wrapper.find(`.madhav-fm-pcs[data-row="${ri}"][data-batch="${bi}"]`).val());
			if (pcs <= 0) return;
			totals[ri].pcs += pcs;
			totals[ri].qty += qty_of(b, pcs);
			picks.push({ row: rows[ri].row, batch_no: b.batch_no, pieces: pcs });
		});
		return { picks, totals };
	};

	const d = new frappe.ui.Dialog({
		title: __("For Mill Stock"),
		size: "extra-large",
		fields: [{ fieldtype: "HTML", fieldname: "info" }],
		primary_action_label: __("Reserve Ticked"),
		primary_action: () => {
			const { picks } = collect();
			if (!picks.length) {
				frappe.msgprint(__("Tick a batch and enter the pieces to reserve."));
				return;
			}
			frappe.call({
				method: "madhav.madhav.utils.for_mill_plan.reserve_for_mill_stock",
				args: { production_plan: frm.doc.name, selections: picks },
				freeze: true,
				freeze_message: __("Reserving..."),
				callback: (r) => {
					d.hide();
					madhav_for_mill_result(r.message || {});
					frm.reload_doc();
				},
			});
		},
	});
	d.fields_dict.info.$wrapper.html(`
		<p>${__("Free batches in {0} of each row's item, at the order's length or longer (* longer: to be cut). Tick the batches and enter the pieces to reserve for the row's order. Nothing is reserved without a tick.", [esc(warehouse)])}</p>
		${body}
		<p class="text-muted">${__("The plan rows are then worked out again, so the plan rolls only what is still needed.")}</p>`);
	d.$wrapper.on("change input", ".madhav-fm-pick, .madhav-fm-pcs", function () {
		const ri = $(this).attr("data-row");
		const bi = $(this).attr("data-batch");
		const $pick = d.$wrapper.find(`.madhav-fm-pick[data-row="${ri}"][data-batch="${bi}"]`);
		const $pcs = d.$wrapper.find(`.madhav-fm-pcs[data-row="${ri}"][data-batch="${bi}"]`);
		if ($(this).hasClass("madhav-fm-pcs")) {
			$pick.prop("checked", cint($pcs.val()) > 0);
		} else if ($pick.prop("checked") && !cint($pcs.val())) {
			// Ticking a batch offers all its free pieces; change them if needed.
			$pcs.val(cint(rows[cint(ri)].batches[cint(bi)].pieces));
		}
		const { totals } = collect();
		totals.forEach((t, i) => {
			const over = cint(rows[i].pieces) > 0 && t.pcs > cint(rows[i].pieces);
			d.$wrapper.find(`.madhav-fm-total[data-row="${i}"]`)
				.text(`${t.pcs} ${__("pcs")}, ${fmt(t.qty)} t`).css("color", over ? "var(--red-500)" : "");
		});
	});
	d.show();
}

function madhav_for_mill_result(res) {
	const esc = frappe.utils.escape_html;
	const fmt = (v) => format_number(flt(v), null, 3);
	const tools = (res.tools || []).map((t) =>
		`<a href="/app/batch-wise-reservation-tool/${encodeURIComponent(t)}">${esc(t)}</a>`).join(", ");
	const rows = (res.changes || []).map((c) => `
		<tr><td>#${cint(c.idx)}</td><td>${esc(c.item_code)}</td><td>${esc(c.sales_order)}</td>
			<td class="text-right">${fmt(c.qty_before)} t / ${cint(c.pieces_before)}</td>
			<td class="text-right">${c.removed ? __("taken off the plan") : `${fmt(c.qty_after)} t / ${cint(c.pieces_after)}`}</td></tr>`).join("");
	frappe.msgprint({
		title: __("For Mill Stock Reserved"),
		indicator: "green",
		message: `<p>${__("Reserved with {0}.", [tools])}</p>
			<table class="table table-bordered table-sm">
				<thead><tr><th>${__("Row")}</th><th>${__("Item")}</th><th>${__("Sales Order")}</th>
					<th class="text-right">${__("Plan before (t / pcs)")}</th><th class="text-right">${__("Plan now (t / pcs)")}</th></tr></thead>
				<tbody>${rows}</tbody>
			</table>
			${(res.changes || []).some((c) => c.longer && !c.removed)
				? `<p class="text-muted">${__("Longer bars weigh more than the pieces they give, so the plan's weight dropped by more than those pieces weigh. Check the planned qty.")}</p>`
				: ""}`,
	});
}
