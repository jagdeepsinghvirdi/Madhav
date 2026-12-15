// Copyright (c) 2026, Finbyz pvt. ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Batch Wise Reservation Tool", {
	setup(frm) {
		frm.set_query("sales_order", () => {
			let filters = { docstatus: 1 };
			if (frm.doc.customer) {
				filters.customer = frm.doc.customer;
			}
			return { filters: filters };
		});
		madhav_load_tolerance_warehouse(frm);
	},
	refresh(frm) {
		if (frm.doc.docstatus == 1) {
			frm.trigger("render_batch_reserved");
		} else {
			bwrt_render_not_reserved(frm);
		}
		bwrt_render_allowance_summary(frm);
	},
	fetch_sales_order(frm) {
		if (frm.doc.docstatus == 0) {
			frm.trigger("fetch_sales_order_details");
		}
	},
	customer(frm) {
		frm.set_value("sales_order", "");
	},
	on_submit(frm) {
		frm.trigger("render_batch_reserved");
	},
	render_batch_reserved(frm) {
	frappe.call({
		method: "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.get_reserved_batches",
		args: {
			docname: frm.doc.name
		},
		callback(r) {
			let html;

			if (!r.message || !r.message.length) {
				html = `
					<div style="
						padding: 12px 16px;
						border-radius: 6px;
						background: #fff7ed;
						border: 1px solid #fed7aa;
						color: #9a3412;
						font-weight: 500;
					">
						No batches reserved.
					</div>
				`;
			} else {
				let rows = r.message;

				html = `
					<div style="
						border: 1px solid #dbe3ec;
						border-radius: 8px;
						overflow: hidden;
						background: #ffffff;
					">

						<div style="
							background: #eef4f9;
							color: #334155;
							padding: 10px 14px;
							font-size: 14px;
							font-weight: 600;
							border-bottom: 1px solid #dbe3ec;
						">
							Reserved Batches

							<span style="
								float: right;
								background: #dcfce7;
								color: #15803d;
								padding: 3px 9px;
								border-radius: 12px;
								font-size: 11px;
								font-weight: 600;
							">
								${rows.length} Batch${rows.length > 1 ? "es" : ""}
							</span>
						</div>

						<table style="
							width: 100%;
							border-collapse: collapse;
							font-size: 13px;
						">
							<thead>
								<tr style="background: #f8fafc;">
									<th style="
										padding: 9px 10px;
										text-align: left;
										border-bottom: 1px solid #e2e8f0;
										color: #475569;
									">
										Sales Order
									</th>

									<th style="
										padding: 9px 10px;
										text-align: left;
										border-bottom: 1px solid #e2e8f0;
										color: #475569;
									">
										Item
									</th>

									<th style="
										padding: 9px 10px;
										text-align: left;
										border-bottom: 1px solid #e2e8f0;
										color: #475569;
									">
										Batch
									</th>

									<th style="
										padding: 9px 10px;
										text-align: right;
										border-bottom: 1px solid #e2e8f0;
										color: #475569;
									">
										Reserved Qty
									</th>

									<th style="
										padding: 9px 10px;
										text-align: left;
										border-bottom: 1px solid #e2e8f0;
										color: #475569;
									">
										Warehouse
									</th>
								</tr>
							</thead>

							<tbody>
				`;

				rows.forEach((row, index) => {
					const bg = index % 2 === 0 ? "#ffffff" : "#fbfdff";

					html += `
						<tr style="background: ${bg};">

							<td style="
								padding: 9px 10px;
								border-bottom: 1px solid #eef2f6;
								color: #475569;
							">
								${frappe.utils.escape_html(row.sales_order || "")}
							</td>

							<td style="
								padding: 9px 10px;
								border-bottom: 1px solid #eef2f6;
								color: #475569;
							">
								${frappe.utils.escape_html(row.item_code || "")}
							</td>

							<td style="
								padding: 9px 10px;
								border-bottom: 1px solid #eef2f6;
							">
								<span style="
									background: #eff6ff;
									color: #2563eb;
									padding: 3px 8px;
									border-radius: 4px;
									font-weight: 600;
									font-size: 12px;
									border: 1px solid #dbeafe;
								">
									${frappe.utils.escape_html(row.batch_no || "")}
								</span>
							</td>

							<td style="
								padding: 9px 10px;
								border-bottom: 1px solid #eef2f6;
								text-align: right;
							">
								<span style="
									background: #f0fdf4;
									color: #15803d;
									padding: 3px 8px;
									border-radius: 4px;
									font-weight: 600;
									border: 1px solid #dcfce7;
								">
									${row.reserved_qty || 0}
								</span>
							</td>

							<td style="
								padding: 9px 10px;
								border-bottom: 1px solid #eef2f6;
								color: #64748b;
							">
								${frappe.utils.escape_html(row.warehouse || "")}
							</td>

						</tr>
					`;
				});

				html += `
							</tbody>
						</table>
					</div>
				`;
			}

			frm.fields_dict.batch_reserved.$wrapper.html(html);
		}
	});
},
	fetch_sales_order_details(frm) {
		// Collect filter values from the form
		const filters = {
			customer: frm.doc.customer,
			sales_order: frm.doc.sales_order,
			item_name: frm.doc.item_name,
			customer_po_no: frm.doc.customer_po_no,
			sales_order_date: frm.doc.sales_order_date,
		};

		// Check if at least one filter is provided
		const has_filters = Object.values(filters).some(val => val);
		if (!has_filters) {
			frappe.msgprint(__("Please provide at least one filter to fetch Sales Order items."));
			return;
		}

		frappe.call({
			method: "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.fetch_sales_order_items",
			args: {
				filters: filters
			},
			freeze: true,
			freeze_message: __("Fetching Sales Order items..."),
			callback: function (r) {
				if (r.message) {
					if (r.message.length === 0) {
						frappe.msgprint(
							__("No Sales Order items found matching the filters that can still be reserved: nothing is pending and the order's 20 % allowance is used up, or the order is Closed / On Hold.")
						);
						return;
					}

					// Clear existing rows
					frm.clear_table("pending_line_items");

					// Add fetched items to the child table
					r.message.forEach(item => {
						let row = frm.add_child("pending_line_items");
						row.sales_order = item.sales_order;
						row.sales_order_item = item.sales_order_item;
						row.item_code = item.item_code;
						row.item_name = item.item_name;
						row.qty = item.qty;
						row.pending_qty = item.pending_qty;
						row.pieces = item.pieces;
						row.reserved_pieces = item.reserved_pieces;
						row.length = item.length;
						row.section_weight = item.section_weight;
						row.reserve_qty = item.reserve_qty;
					});

					frm.refresh_field("pending_line_items");
					bwrt_render_allowance_summary(frm);
					frappe.show_alert({
						message: __("{0} Sales Order items fetched successfully.", [r.message.length]),
						indicator: "green"
					});
				}
			}
		});
	},
});

frappe.ui.form.on("Sales Order Pending Line Items", {
	fetch_batch(frm, cdt, cdn) {
		const row = locals[cdt][cdn];

		if (!row.item_code) {
			frappe.msgprint(__("Please select an Item Code first."));
			return;
		}

		const parent = frm.doc;
		const warehouse = parent.warehouse;

		if (!warehouse) {
			frappe.msgprint(__("Please select a Warehouse in the main form."));
			return;
		}

		frappe.call({
			method: "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.fetch_available_batches",
			args: {
				item_code: row.item_code,
				warehouse: warehouse,
				pending_qty: row.pending_qty || row.qty,
				reserve_qty: row.reserve_qty || 0
			},
			freeze: true,
			freeze_message: __("Fetching available batches..."),
			callback: function (r) {
				if (!r.message || !r.message.length) {
					frappe.msgprint(
						__("No available batches found for {0} in warehouse {1}.", [row.item_code, warehouse])
					);
					return;
				}

				frm.clear_table("available_batches");

				r.message.forEach(batch => {
					let d = frm.add_child("available_batches");

					d.batch = batch.batch;
					d.item_code = batch.item_code;
					d.pieces = batch.pieces;
					d.length = batch.length;
					d.section_weight = batch.section_weight;
					// "-" when the batch has none: Frappe hides empty read-only
					// fields, so a blank would make the field vanish. Display only.
					d.assorted_length = batch.assorted_length || "-";
					d.available_qty = batch.available_qty;
					// store the pending row reference for exact matching in Reserve
					d.sales_order_item = row.sales_order_item;
				});

				frm.refresh_field("available_batches");

				frappe.show_alert({
					message: __("{0} available batches fetched successfully.", [r.message.length]),
					indicator: "green"
				});
			}
		});
	}
});

frappe.ui.form.on("Available Stock Batches", {
	async reserve(frm, cdt, cdn) {
		let batch = locals[cdt][cdn];

		if (!frm.doc.pending_line_items || !frm.doc.pending_line_items.length) {
			frappe.msgprint(__("No pending line items found. Please fetch Sales Order items first."));
			return;
		}

		// Match the pending line this batch was fetched for (sales_order_item,
		// persisted on the row so a Save/reload cannot drop it). Fall back to
		// item_code ONLY when the item is on a single pending line - picking
		// the first of several lines reserved against the wrong SO line.
		let pending = null;
		if (batch.sales_order_item) {
			pending = frm.doc.pending_line_items.find(
				(r) => r.sales_order_item == batch.sales_order_item
			);
		} else {
			const same_item = frm.doc.pending_line_items.filter(
				(r) => r.item_code == batch.item_code
			);
			if (same_item.length > 1) {
				frappe.msgprint({
					title: __("Fetch Batch Again"),
					indicator: "orange",
					message: __(
						"Item {0} is on {1} Sales Order lines, and this batch row does not say which line it was fetched for. Click Fetch Batch on the correct pending line again, then Reserve.",
						[batch.item_code, same_item.length]
					),
				});
				return;
			}
			pending = same_item[0];
		}

		if (!pending) {
			frappe.msgprint(__("No matching pending line found for item {0}.", [batch.item_code]));
			return;
		}

		if (!frm.doc.warehouse) {
			frappe.msgprint(__("Please select a Warehouse in the main form before reserving."));
			return;
		}

		// add_to_reservation_batches loads the doc by name then saves.
		// New / dirty forms still have name like new-batch-wise-... which
		// is not in the DB — save first so Reserve does not 404.
		try {
			if (frm.is_new() || frm.is_dirty()) {
				await frm.save();
			}
		} catch (e) {
			frappe.msgprint({
				title: __("Save Required"),
				indicator: "red",
				message: __(
					"Could not save the Batch Wise Reservation Tool before reserving. Fix any validation errors, Save, then click Reserve again."
				),
			});
			return;
		}

		const tolerance_warehouse = await madhav_load_tolerance_warehouse(frm);

		frappe.call({
			method: "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.add_to_reservation_batches",
			args: {
				docname: frm.doc.name,
				// from pending_line_items
				sales_order: pending.sales_order || frm.doc.sales_order || "",
				sales_order_item: pending.sales_order_item,
				sales_order_item_qty: pending.qty,
				item_code: pending.item_code,
				item_name: pending.item_name,
				// from available_batches
				batch_no: batch.batch,
				reserved_qty: batch.available_qty,
				length: batch.length,
				pieces: batch.pieces,
				section_weight: batch.section_weight,
				// from form header
				warehouse: frm.doc.warehouse,
				posting_date: frm.doc.posting_date,
				is_tolerance:
					tolerance_warehouse && frm.doc.warehouse === tolerance_warehouse
						? 1
						: 0,
			},
			freeze: true,
			freeze_message: __("Adding batch to reservations..."),
			callback: function (r) {
				if (r.message) {
					frappe.show_alert({
						message: __("Batch {0} added to reservations.", [batch.batch]),
						indicator: "green"
					});
					frm.reload_doc();
				}
			}
		});
	}
});

// Team feedback 7, BWRT 1: the order's 20 % in figures above the line table,
// so a Reserve Qty that differs by line can be read. One block per order:
// "Order 66.525 Tonne · 20 % = 13.305 · already used 0.188 · left 13.117 ·
// most still reservable on this order 14.315", then per line Pending, 20 % left
// (shared, so the same on every line) and Max reservable (= Reserve Qty).
function bwrt_render_allowance_summary(frm) {
	const field = frm.fields_dict.pending_line_items;
	if (!field || !field.$wrapper) return;
	field.$wrapper.find(".bwrt-allowance-summary").remove();
	if (frm.doc.docstatus !== 0) return;
	const orders = [...new Set((frm.doc.pending_line_items || []).map((r) => r.sales_order).filter(Boolean))];
	if (!orders.length) return;
	const $box = $(`<div class="bwrt-allowance-summary" style="margin-bottom: 10px;"></div>`).prependTo(field.$wrapper);
	frappe
		.call({
			method: "madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.get_order_allowance_summary",
			args: { sales_orders: orders },
		})
		.then((r) => {
			const listed = new Set((frm.doc.pending_line_items || []).map((row) => row.sales_order_item));
			const q = (v) => format_number(flt(v, 3), null, 3);
			const esc = frappe.utils.escape_html;
			const html = (r.message || [])
				.map((o) => {
					const head = __("Order {0} {1} · {2} % = {3} · already used {4} · left {5} · most still reservable on this order {6}", [
						q(o.order_qty), esc(o.uom || ""), flt(o.pct), q(o.pool), q(o.used), q(o.left), q(o.order_remaining),
					]);
					const lines = o.lines
						.filter((l) => listed.has(l.sales_order_item))
						.map(
							(l) => `<tr>
								<td>#${l.idx} ${esc(l.item_code || "")}</td>
								<td class="text-right">${q(l.pending_qty)}</td>
								<td class="text-right">${q(l.tolerance_left)}</td>
								<td class="text-right"><b>${q(l.max_reservable)}</b></td>
							</tr>`
						)
						.join("");
					return `<div style="border: 1px solid var(--border-color); border-radius: 6px; padding: 8px 10px; margin-bottom: 6px;">
						<div><b>${esc(o.sales_order)}</b> (${esc(__(o.status || ""))}): ${head}</div>
						<table class="table table-sm table-bordered" style="margin: 6px 0 0; font-size: 12px;">
							<thead><tr>
								<th>${__("Line")}</th>
								<th class="text-right">${__("Pending (line)")}</th>
								<th class="text-right">${__("20 % left (order)")}</th>
								<th class="text-right">${__("Max reservable (line)")}</th>
							</tr></thead>
							<tbody>${lines}</tbody>
						</table>
						<div class="text-muted small" style="margin-top: 4px;">${__(
							"The 20 % is for the whole order: a line delivered or reserved beyond its qty uses it up. Max reservable = the line's pending + the 20 % left, but never more than the order can still take. Reserve Qty below is this figure."
						)}</div>
					</div>`;
				})
				.join("");
			$box.html(html);
		});
}

function madhav_load_tolerance_warehouse(frm) {
	if (frm.__tolerance_warehouse_promise) {
		return frm.__tolerance_warehouse_promise;
	}
	frm.__tolerance_warehouse_promise = frappe
		.call({
			method:
				"madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.get_tolerance_warehouse_api",
		})
		.then((r) => r.message || null);
	return frm.__tolerance_warehouse_promise;
}

// BWRT 3 (team feedback 7): pieces and qty move together. Same sums as the
// server's qty_for_pieces / calc_proportional_pieces, on the batch's free
// qty and free pieces (its actual weight per piece).
function bwrt_floor_qty(value) {
	return Math.floor(flt(value) * 1000 + 1e-6) / 1000;
}

function bwrt_qty_for_pieces(pieces, available_qty, available_pieces) {
	pieces = cint(pieces);
	available_pieces = cint(available_pieces);
	available_qty = flt(available_qty);
	if (pieces <= 0 || available_pieces <= 0 || available_qty <= 0) {
		return 0;
	}
	if (pieces >= available_pieces) {
		return bwrt_floor_qty(available_qty); // all pieces: the whole batch
	}
	return bwrt_floor_qty((available_qty * pieces) / available_pieces);
}

function bwrt_pieces_for_qty(qty, available_qty, available_pieces) {
	qty = flt(qty);
	available_pieces = cint(available_pieces);
	available_qty = flt(available_qty);
	if (qty <= 0 || available_pieces <= 0 || available_qty <= 0) {
		return 0;
	}
	if (qty + 0.0001 >= available_qty) {
		return available_pieces;
	}
	return Math.max(0, Math.min(Math.round((available_pieces * qty) / available_qty), available_pieces));
}

// Caps the row at what the batch still has, then fills the other field:
// pieces changed -> qty, qty changed -> pieces.
function sync_reservation_row(frm, cdt, cdn, qty_field, pieces_field, batch_field, changed_field) {
	const row = locals[cdt][cdn];
	if (!row || row.__bwrt_sync || !row[batch_field]) {
		return;
	}
	const warehouse = row.source_warehouse || frm.doc.warehouse;
	if (!warehouse || !row.item_code) {
		return;
	}
	frappe.call({
		method:
			"madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool.get_batch_reservation_limits",
		args: {
			item_code: row.item_code,
			warehouse: warehouse,
			batch_no: row[batch_field],
		},
		callback(r) {
			if (!r.message || row.__bwrt_sync) {
				return;
			}
			const max_qty = flt(r.message.qty);
			const max_pieces = cint(r.message.pieces);
			let qty = flt(row[qty_field]);
			let pieces = cint(row[pieces_field]);
			let capped = false;

			if (changed_field === pieces_field) {
				if (max_pieces && pieces > max_pieces) {
					pieces = max_pieces;
					capped = true;
				}
				if (max_pieces) {
					qty = bwrt_qty_for_pieces(pieces, max_qty, max_pieces);
				} else if (qty > max_qty + 0.0001) {
					qty = max_qty;
					capped = true;
				}
			} else {
				if (qty > max_qty + 0.0001) {
					qty = max_qty;
					capped = true;
				}
				if (max_pieces) {
					pieces = bwrt_pieces_for_qty(qty, max_qty, max_pieces);
				}
			}

			const updates = [];
			if (Math.abs(qty - flt(row[qty_field])) > 0.00001) {
				updates.push([qty_field, qty]);
			}
			if (pieces !== cint(row[pieces_field])) {
				updates.push([pieces_field, pieces]);
			}
			if (updates.length) {
				// Our own changes must not run this again the other way round.
				row.__bwrt_sync = true;
				const values = {};
				updates.forEach(([f, v]) => (values[f] = v));
				Promise.resolve(frappe.model.set_value(cdt, cdn, values)).finally(() => {
					row.__bwrt_sync = false;
				});
			}
			if (capped) {
				frappe.msgprint({
					title: __("Batch limit"),
					indicator: "red",
					message: __(
						"Batch {0} has {1} qty and {2} pieces available. You cannot enter more than that.",
						[row[batch_field], max_qty, max_pieces]
					),
				});
			}
		},
	});
}

frappe.ui.form.on("Available Stock Batches", {
	available_qty(frm, cdt, cdn) {
		sync_reservation_row(frm, cdt, cdn, "available_qty", "pieces", "batch", "available_qty");
	},
	pieces(frm, cdt, cdn) {
		sync_reservation_row(frm, cdt, cdn, "available_qty", "pieces", "batch", "pieces");
	},
});

frappe.ui.form.on("Staged Batch Reservations Verification", {
	reserved_qty(frm, cdt, cdn) {
		sync_reservation_row(frm, cdt, cdn, "reserved_qty", "reserved_pieces", "batch_no", "reserved_qty");
	},
	reserved_pieces(frm, cdt, cdn) {
		sync_reservation_row(frm, cdt, cdn, "reserved_qty", "reserved_pieces", "batch_no", "reserved_pieces");
	},
});

// Team feedback 7, Q5: Cancel undoes the reservations and any move to Quality
// Inspection itself, in order; the form's "Cancel All" must not cancel them first.
frappe.ui.form.on("Batch Wise Reservation Tool", {
	setup(frm) {
		frm.ignore_doctypes_on_cancel_all = ["Stock Reservation Entry", "Stock Entry"];
	},
});

// fb12 fixes2 (QC-9, local browser check 11 Dec): the Reserved Batches panel
// was drawn only on a submitted tool, so after Cancel it kept the rows it
// showed before (a QI row, 2.5 t). A cancelled tool reserves nothing and its
// moves to Quality Inspection are cancelled with it; a draft has none yet.
function bwrt_render_not_reserved(frm) {
	const field = frm.fields_dict.batch_reserved;
	if (!field || !field.$wrapper) return;
	if (frm.doc.docstatus == 2) {
		field.$wrapper.html(`
			<div style="
				padding: 12px 16px;
				border-radius: 6px;
				background: #f8fafc;
				border: 1px solid #e2e8f0;
				color: #475569;
				font-weight: 500;
			">
				${__("Cancelled: this tool no longer reserves any batch or holds any stock in Quality Inspection.")}
			</div>
		`);
	} else {
		field.$wrapper.empty();
	}
}
