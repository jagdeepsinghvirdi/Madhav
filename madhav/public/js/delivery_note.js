frappe.ui.form.on("Delivery Note", {
	refresh(frm) {
		block_duplicate_of_reserved_delivery_note(frm);
		if (!should_customize_sales_order_picker(frm)) return;
		setTimeout(() => {
			frm.remove_custom_button(__("Sales Order"), __("Get Items From"));
			add_sales_order_button_with_item_reference(frm);
		}, 0);
		set_lengthpieces(frm);
	},
	onload(frm) {
		if (frm.doc.__islocal && Array.isArray(frm.doc.items)) {
			(frm.doc.items || []).forEach((row) => {
				// `so_detail` is the link to the Sales Order Item row
				if (row.so_detail && (!row.lengthpieces_so || !row.length_sizeso)) {
					frappe.call({
						method: "madhav.api.get_so_item_pieces_and_length",
						args: {
							so_detail: row.so_detail,
						},
						callback: (r) => {
							if (!r.message) return;

							frappe.model.set_value(
								row.doctype,
								row.name,
								"lengthpieces_so",
								r.message.pieces
							);
							frappe.model.set_value(
								row.doctype,
								row.name,
								"length_sizeso",
								r.message.length_size
							);
							frappe.model.set_value(
								row.doctype,
								row.name,
								"quantityso",
								r.message.qty
							);
						},
					});
				}
			});
		}
	},
	onload_post_render: function (frm) {
		set_lengthpieces(frm);
	},

	validate(frm) {
		return enforce_delivery_note_piece_limits(frm, true);
	},

	// before_save: function(frm) {
	//     update_totals(frm);
	// },
});

function dn_has_sales_order_links(frm) {
	return (frm.doc.items || []).some(
		(row) => row.against_sales_order || row.so_detail || row.custom_sre
	);
}

function block_duplicate_of_reserved_delivery_note(frm) {
	// Duplicate drops against_sales_order / so_detail / custom_sre (no_copy),
	// then FIFO fills wrong batches and Mill EXTRA warehouses get restamped.
	// After cancel, users must recreate via Get Items From → Sales Order.
	if (frm.is_new() || !dn_has_sales_order_links(frm)) return;

	const replace_duplicate = () => {
		const $dup = frm.page.menu
			.find('[data-label="Duplicate"], [data-label="' + __("Duplicate") + '"]')
			.closest("li");
		if (!$dup.length) return false;
		$dup.find("a").off("click").on("click", (e) => {
			e.preventDefault();
			e.stopPropagation();
			frappe.msgprint({
				title: __("Do not Duplicate"),
				indicator: "orange",
				message: __(
					"This Delivery Note is linked to reserved Sales Order stock. " +
						"Duplicate drops Sales Order / reservation links and can pick the wrong batch or warehouse. " +
						"After cancel, create a new Delivery Note and use <b>Get Items From → Sales Order</b> " +
						"so reserved batches (Finished Goods vs For Mill EXTRA) stay correct."
				),
			});
		});
		return true;
	};

	if (!replace_duplicate()) {
		setTimeout(replace_duplicate, 400);
	}
}
frappe.ui.form.on('Delivery Note Item', {
	batch_no(frm, cdt, cdn) {
		let d = locals[cdt][cdn];

		// Bundle rows carry batches on Serial/Batch Bundle entries only.
		if (!d.batch_no || d.serial_and_batch_bundle) return;

		// Pieces must describe the quantity THIS row delivers, not the
		// whole batch. Copying Batch.pieces wholesale overstated a partial
		// delivery's physical pieces, and — because setting pieces fires
		// calculate_qty — rewrote an entered Qty of 4 as the full batch
		// quantity of 5. Only an empty row falls back to the batch total.
		frappe.db.get_value(
			"Batch",
			d.batch_no,
			["pieces", "average_length", "section_weight"],
			function (r) {
				if (!r) return;

				let batch_pieces = cint(r.pieces);
				let target_qty = flt(d.invoice_qty) || flt(d.qty);
				let length = flt(r.average_length) || flt(d.average_length || d.length_size);
				let section_weight = flt(r.section_weight) || flt(d.section_weight);
				let entered = cint(d.pieces);

				// Issue 2(i): entered PC is the physical bar count. Never
				// ceiling it from a new qty / invoice qty — even when the
				// weight gap is a full piece or more.
				if (entered > 0) {
					enforce_delivery_note_piece_limits(frm, false, cdt, cdn);
					return;
				}

				// Fill pieces only while the row is blank, and only when both
				// dimensions exist. A missing dimension must not write 0 PC.
				if (!(target_qty > 0 && length > 0 && section_weight > 0)) {
					return;
				}

				let pieces = pieces_from_qty(target_qty, length, section_weight);
				if (batch_pieces > 0 && pieces > batch_pieces) {
					pieces = batch_pieces;
				}

				if (pieces != null) {
					frappe.model.set_value(cdt, cdn, "pieces", pieces);
				}
				enforce_delivery_note_piece_limits(frm, false, cdt, cdn);
			}
		);
	},
	// Qty / Invoice Qty may move for billing weight. Do not derive a new PC
	// from that weight when Length/Pieces is already filled (issue 2(i)).
	qty(frm, cdt, cdn) {
		preserve_entered_dn_pieces_on_qty_change(frm, cdt, cdn);
		update_invoice_qty_totals(frm);
	},
	invoice_qty(frm, cdt, cdn) {
		preserve_entered_dn_pieces_on_qty_change(frm, cdt, cdn);
		update_invoice_qty_totals(frm);
	},
	rate(frm) {
		update_invoice_qty_totals(frm);
	},
	items_remove(frm) {
		update_invoice_qty_totals(frm);
	},
	warehouse(frm, cdt, cdn) {
		enforce_delivery_note_piece_limits(frm, false, cdt, cdn);
	},
	item_code(frm, cdt, cdn) {
		let d = locals[cdt][cdn];
		if (!d.item_code) return;

		frappe.db.get_value("Item", d.item_code, "weight_per_meter", (r) => {
			if (r && r.weight_per_meter) {
				frappe.model.set_value(cdt, cdn, "section_weight", r.weight_per_meter);
				calculate_qty(cdt, cdn);
			}
		});
	},
	pieces(frm, cdt, cdn) {
		calculate_qty(cdt, cdn);
		set_sw_qty(cdt, cdn);
		enforce_delivery_note_piece_limits(frm, false, cdt, cdn);
		preview_reserved_row_fifo(frm, cdt, cdn);
	},
	average_length(frm, cdt, cdn) {
		calculate_qty(cdt, cdn);
	},
	length_size(frm, cdt, cdn) {
		set_sw_qty(cdt, cdn);
	},
	section_weight(frm, cdt, cdn) {
		calculate_qty(cdt, cdn);
		set_sw_qty(cdt, cdn);
	}
});

// Get Items From → Sales Order: bring the Sales Order's taxes and charges
// (freight, loading, GST), as Create → Delivery Note does (team, 14 Nov 2026).
// `mapped` is the Delivery Note built server side from one Sales Order.
// When this fetch is what fills an empty Delivery Note, the Sales Order's
// taxes replace whatever the note had: those are only the defaults ERPNext
// put in when the customer was set (team feedback 3, 21 Nov 2026: a note for
// an IGST order kept its default rows and the order's IGST and Freight were
// "not added"). When the note already has rows from another order, its taxes
// are replaced only when every row on it is also on the Sales Order, so
// nothing typed by hand is lost; otherwise the missing charges are listed.
// Row order ("On Previous Row Total") stays as on the Sales Order.
function apply_sales_order_taxes(frm, mapped, replace_defaults) {
	const so_taxes = (mapped.taxes || []).filter((t) => t.account_head);
	if (!so_taxes.length) return { changed: false, skipped: [] };
	const key = (t) => `${t.charge_type}|${t.account_head}`;
	const so_keys = new Set(so_taxes.map(key));
	const existing = (frm.doc.taxes || []).filter((t) => t.account_head);
	const dn_keys = new Set(existing.map(key));

	if (!replace_defaults && !existing.every((t) => so_keys.has(key(t)))) {
		return {
			changed: false,
			skipped: so_taxes.filter((t) => !dn_keys.has(key(t))).map((t) => t.description || t.account_head),
		};
	}
	if (existing.length === so_taxes.length && so_taxes.every((t) => dn_keys.has(key(t)))) {
		return { changed: false, skipped: [] };
	}

	const skip = new Set(["name", "idx", "parent", "parenttype", "parentfield", "doctype", "docstatus", "owner", "creation", "modified", "modified_by", "__islocal", "__unsaved"]);
	frm.clear_table("taxes");
	so_taxes.forEach((t) => {
		const row = frm.add_child("taxes");
		Object.keys(t).forEach((k) => {
			if (skip.has(k) || t[k] === undefined || t[k] === null) return;
			row[k] = t[k];
		});
	});
	// Assign directly: set_value would make ERPNext reload the template rows.
	// The note's own template goes too, so it is not re-applied over these rows.
	["taxes_and_charges", "tax_category"].forEach((f) => {
		if (!frappe.meta.has_field("Delivery Note", f)) return;
		if (mapped[f]) frm.doc[f] = mapped[f];
		else if (replace_defaults && f === "taxes_and_charges") frm.doc[f] = "";
	});
	frm.refresh_field("taxes");
	frm.refresh_field("taxes_and_charges");
	return { changed: true, skipped: [] };
}

// Total Invoice Qty / Total (INR) as per Invoice Qty: display only, mirrors
// set_invoice_qty_totals() in doc_events/delivery_note.py (the saved value
// comes from the server). Invoice Qty on Deliver-as-Qty rows, else Qty.
function update_invoice_qty_totals(frm) {
	if (!frappe.meta.has_field("Delivery Note", "total_invoice_qty")) return;
	// Let ERPNext recalculate base_rate first.
	setTimeout(() => {
		let total_qty = 0;
		let total_amount = 0;
		(frm.doc.items || []).forEach((row) => {
			let qty =
				cint(row.custom_deliver_as_qty) && flt(row.invoice_qty) > 0
					? flt(row.invoice_qty)
					: flt(row.qty);
			let base_rate = flt(row.base_rate) || flt(row.rate) * flt(frm.doc.conversion_rate || 1);
			total_qty += qty;
			total_amount += qty * base_rate;
		});
		frm.doc.total_invoice_qty = flt(total_qty, 3);
		frm.doc.total_as_per_invoice_qty = flt(total_amount, 2);
		frm.refresh_field("total_invoice_qty");
		frm.refresh_field("total_as_per_invoice_qty");
	}, 300);
}

// SW Qty = Pcs × row Length Size × Section Weight / 1000. Display only -
// mirrors set_dn_sw_qty() in doc_events/delivery_note.py; Qty is untouched.
function set_sw_qty(cdt, cdn) {
	let row = locals[cdt][cdn];
	if (!row || !frappe.meta.has_field(row.doctype, "sw_qty")) return;
	let pieces = flt(row.pieces);
	let length = flt(row.length_size);
	let section_weight = flt(row.section_weight);
	let sw_qty =
		pieces > 0 && length > 0 && section_weight > 0
			? flt((pieces * length * section_weight) / 1000, 3)
			: 0;
	if (flt(row.sw_qty, 3) !== sw_qty) {
		frappe.model.set_value(cdt, cdn, "sw_qty", sw_qty);
	}
}

function preserve_entered_dn_pieces_on_qty_change(frm, cdt, cdn) {
	let row = locals[cdt][cdn];
	if (!row) return;

	// Entered / already-stamped PC stays. Cap against batch availability only.
	if (cint(row.pieces) > 0) {
		enforce_delivery_note_piece_limits(frm, false, cdt, cdn);
		return;
	}

	// Blank PC on a direct batch row: fill once from weight (same as batch_no).
	if (!row.batch_no || row.serial_and_batch_bundle) return;

	frappe.db.get_value(
		"Batch",
		row.batch_no,
		["pieces", "average_length", "section_weight"],
		function (r) {
			if (!r) return;
			let live = locals[cdt][cdn];
			if (!live || cint(live.pieces) > 0) return;

			let target_qty = flt(live.invoice_qty) || flt(live.qty);
			let length = flt(r.average_length) || flt(live.average_length || live.length_size);
			let section_weight = flt(r.section_weight) || flt(live.section_weight);
			if (!(target_qty > 0 && length > 0 && section_weight > 0)) return;

			let pieces = pieces_from_qty(target_qty, length, section_weight);
			let batch_pieces = cint(r.pieces);
			if (batch_pieces > 0 && pieces > batch_pieces) {
				pieces = batch_pieces;
			}
			if (pieces != null) {
				frappe.model.set_value(cdt, cdn, "pieces", pieces);
			}
			enforce_delivery_note_piece_limits(frm, false, cdt, cdn);
		}
	);
}

function calculate_qty(cdt, cdn) {
	let row = locals[cdt][cdn];

	// Previous flow (restored Nov 2026; the Pcs × Length × SW value is shown
	// in SW Qty instead - see set_sw_qty).
	// Reserved / Deliver-as-Qty rows: physical Qty comes from reservation weight.
	// Do not rebuild Qty from pieces×length×section_weight (that drifts 0.445→0.443).
	//
	// invoice_qty counts as a Deliver-as-Qty signal in its own right:
	// custom_deliver_as_qty is read-only and only stamped server side during
	// validate, so on a Delivery Note mapped from a Sales Invoice it is still
	// 0 in the browser while the user picks the batch. Relying on it alone let
	// the freshly stamped batch pieces overwrite the Qty that was typed in.
	if (
		(row.against_sales_order || row.against_sales_invoice) &&
		(cint(row.custom_deliver_as_qty) ||
			flt(row.invoice_qty) > 0 ||
			row.serial_and_batch_bundle)
	) {
		return;
	}

	let pieces = flt(row.pieces);
	let avg_len = flt(row.average_length || row.length_size);
	let section_weight = flt(row.section_weight);

	let qty = (pieces * avg_len * section_weight) / 1000;

	if (qty > 0) {
		frappe.model.set_value(cdt, cdn, "qty", flt(qty, 4));
	}
}

// Mirrors madhav.madhav.utils.stock_piece_utils.int_pieces_from_qty so the
// browser and the server agree on the piece count for a given weight.
function pieces_from_qty(qty, length, section_weight) {
	qty = flt(qty);
	length = flt(length);
	section_weight = flt(section_weight);
	if (!length || !section_weight || qty <= 0) return 0;

	let raw = (qty * 1000) / (length * section_weight);
	let near = Math.round(raw);
	if (Math.abs(raw - near) < 1e-6) return Math.max(0, near);
	return Math.max(0, Math.ceil(raw - 1e-9));
}

function set_lengthpieces(frm) {
	(frm.doc.items || []).forEach(row => {
		if (row.pieces && !row.lengthpieces_so) {
			row.lengthpieces_so = row.pieces;
			row.average_length = row.length_size;
		}
	});
	frm.refresh_field("items");
}

function dn_items_for_piece_check(frm) {
	return (frm.doc.items || []).map((row) => ({
		name: row.name,
		idx: row.idx,
		item_code: row.item_code,
		warehouse: row.warehouse || frm.doc.set_warehouse,
		batch_no: row.batch_no,
		serial_and_batch_bundle: row.serial_and_batch_bundle,
		pieces: row.pieces,
	}));
}

function enforce_delivery_note_piece_limits(frm, throw_on_error, cdt, cdn) {
	if (frm.__piece_limit_lock) {
		return Promise.resolve();
	}

	const rows = dn_items_for_piece_check(frm);
	const targets = (cdn ? rows.filter((row) => row.name === cdn) : rows).filter(
		(row) => cint(row.pieces) > 0 && row.item_code && (row.batch_no || row.serial_and_batch_bundle)
	);
	if (!targets.length) {
		return Promise.resolve();
	}

	return Promise.all(
		targets.map((row) =>
			frappe
				.call({
					method: "madhav.doc_events.delivery_note.get_max_pieces_for_dn_item",
					// The server sets no limit on a return (pieces come back in).
					args: { items: rows, row_name: row.name, is_return: cint(frm.doc.is_return) },
				})
				.then((r) => {
					if (r.message == null) {
						return;
					}
					const live = (frm.doc.items || []).find((item) => item.name === row.name);
					if (!live || live.__piece_limit_lock) {
						return;
					}
					const max_pieces = cint(r.message);
					const entered = cint(live.pieces);
					if (entered <= max_pieces) {
						return;
					}
					const message = __(
						"Row #{0}: Batch {1} has {2} pieces. Length/Pieces cannot be {3}.",
						[live.idx, live.batch_no || "", max_pieces, entered]
					);
					if (throw_on_error) {
						frappe.validated = false;
						frappe.throw(message);
					}
					live.__piece_limit_lock = true;
					frappe.msgprint({
						title: __("Pieces limit"),
						indicator: "red",
						message,
					});
					frappe.model.set_value(live.doctype, live.name, "pieces", max_pieces).then(() => {
						live.__piece_limit_lock = false;
					});
				})
		)
	);
}

function add_sales_order_button_with_item_reference(frm) {
	frm.add_custom_button(
		__("Sales Order"),
		function () {
			open_sales_order_items_selector_for_delivery_note(frm);
		},
		__("Get Items From")
	);
}

function should_customize_sales_order_picker(frm) {
	return (
		!frm.doc.is_return &&
		(frm.doc.status !== "Closed" || frm.is_new()) &&
		frm.has_perm("write") &&
		frappe.model.can_read("Sales Order") &&
		frm.doc.docstatus === 0
	);
}



function open_sales_order_items_selector_for_delivery_note(frm) {
	const filters = {
		docstatus: 1,
		status: ["not in", ["Closed", "On Hold"]],
		// No per_delivered limit (team feedback 7, BWRT 4): a fully delivered
		// order (To Bill / Completed) may carry stock reserved against its 20 %,
		// and this picker is how that reservation is delivered. Only lines with
		// reserved stock left are listed (server side).
		company: frm.doc.company,
		customer: frm.doc.customer,
	};

	const state = {
		rows: [],
		selected_children: new Set(),
	};

	const d = new frappe.ui.Dialog({
		title: __("Select Sales Order Items"),
		size: "extra-large",
		fields: [
			{
				fieldtype: "Link",
				fieldname: "sales_order_filter",
				label: __("Name"),
				options: "Sales Order",
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldtype: "Link",
				fieldname: "customer_filter",
				label: __("Customer"),
				options: "Customer",
				default: frm.doc.customer || "",
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldtype: "Data",
				fieldname: "item_filter",
				label: __("Item Name"),
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldtype: "Data",
				fieldname: "po_no",
				label: __("Customer Po No."),
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldtype: "Select",
				fieldname: "assorted_length",
				label: __("Assorted Length"),
				options: ["", "T/L", "F/L"],
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldtype: "Float",
				fieldname: "min_length",
				label: __("Min Length"),
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldtype: "Float",
				fieldname: "max_length",
				label: __("Max Length"),
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldtype: "Check",
				fieldname: "show_items",
				label: __("Select Sales Order Items"),
				default: 1,
			},
			{
				fieldtype: "Column Break",
			},
			{
				fieldtype: "Check",
				fieldname: "show_all_items",
				label: __("Show All Items"),
				default: 0,
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldtype: "HTML",
				fieldname: "filter_area",
			},
			{
				fieldtype: "Section Break",
			},
			{
				fieldtype: "HTML",
				fieldname: "items_html",
			},
		],
		primary_action_label: __("Get Selected Items"),
		primary_action: () => {
			const filtered_children = Array.from(state.selected_children);
			if (!filtered_children.length) {
				frappe.msgprint(__("Please select items to fetch."));
				return;
			}

			// Get unique parent SOs for selected items
			const source_names = [
				...new Set(
					state.rows
						.filter((row) => state.selected_children.has(row.name))
						.map((row) => row.parent)
				),
			];

			// One customer per Delivery Note (team, Nov 2026): the note takes
			// the customer of the lines picked, and lines of another customer
			// are refused instead of being mixed in.
			const customers = [
				...new Set(
					state.rows
						.filter((row) => state.selected_children.has(row.name))
						.map((row) => row.customer)
						.filter(Boolean)
				),
			];
			if (customers.length > 1) {
				frappe.msgprint({
					title: __("Several customers selected"),
					indicator: "orange",
					message: __("A Delivery Note is for one customer. Pick lines of one customer only: {0}", [customers.join(", ")]),
				});
				return;
			}
			if (frm.doc.customer && customers.length && customers[0] !== frm.doc.customer) {
				frappe.msgprint({
					title: __("Different customer"),
					indicator: "orange",
					message: __("This Delivery Note is for {0}, but the lines picked are for {1}.", [frm.doc.customer, customers[0]]),
				});
				return;
			}

			d.hide();

			if (Array.isArray(frm.doc.items) && frm.doc.items.length && !frm.doc.items[0].item_code) {
				frm.doc.items.splice(0, 1);
			}
			// An empty note takes the first order's taxes in place of its defaults.
			const note_was_empty = !(frm.doc.items || []).some((row) => row.item_code);

			fill_header_from_sales_order(frm, customers[0]).then(() => {

			// ✅ Loop over all source SOs
			const calls = source_names.map(so_name => {
				return frappe.call({
					method: "madhav.doc_events.delivery_note.make_delivery_note_custom",
					args: {
						source_name: so_name,
						kwargs: {
							selected_sre: filtered_children,  // SO Item row names
							for_reserved_stock: true,
						},
					},
				});
			});

			Promise.all(calls.map(c => c.then ? c : Promise.resolve(c))).then(results => {
				let taxes_changed = false;
				const skipped_charges = [];
				let first_order = note_was_empty;
				results.forEach(r => {
					// Only an order that actually brought rows brings its charges.
					if (r && r.message && (r.message.items || []).length) {
						const res = apply_sales_order_taxes(frm, r.message, first_order);
						first_order = false;
						taxes_changed = taxes_changed || res.changed;
						skipped_charges.push(...res.skipped);
					}
				});
				results.forEach(r => {
					if (r && r.message && r.message.items) {
						r.message.items.forEach(item => {
							const new_row = frm.add_child("items");
							delete item.idx;
							delete item.name;
							// Assign field-by-field so read_only link fields
							// (against_sales_order, so_detail, custom_sre) stick.
							Object.keys(item).forEach((key) => {
								if (item[key] === undefined || item[key] === null) return;
								new_row[key] = item[key];
							});
						});
					}
				});
				frm.refresh_field("items");
				// Qty stays the reserved weight (previous flow); only SW Qty
				// is filled from Pcs × Length × SW.
				(frm.doc.items || []).forEach((row) => {
					set_sw_qty(row.doctype, row.name);
				});
				if (taxes_changed && frm.cscript && frm.cscript.calculate_taxes_and_totals) {
					frm.cscript.calculate_taxes_and_totals();
				}
				if (skipped_charges.length) {
					frappe.msgprint({
						title: __("Sales Order charges not added"),
						indicator: "orange",
						message: __(
							"This Delivery Note already has its own taxes, so these Sales Order charges were not added. Add them by hand if needed:"
						) + "<br><ul><li>" + [...new Set(skipped_charges)].join("</li><li>") + "</li></ul>",
					});
				}
				// Branch / Cost Center from the Sales Order when the note has none
				// (Branch is a required accounting dimension on submit).
				const so_doc = (results.find((r) => r && r.message && (r.message.items || []).length) || {}).message;
				const header_fills = [];
				if (so_doc) {
					["branch", "cost_center"].forEach((f) => {
						if (so_doc[f] && !frm.doc[f] && frappe.meta.has_field("Delivery Note", f)) {
							header_fills.push(frm.set_value(f, so_doc[f]));
						}
					});
				}
				Promise.all(header_fills).then(() => {
					frm.refresh();
					update_invoice_qty_totals(frm);
				});
			});
			});
		},
	});

	d.show();
	// The team filters by PO: start there, not in the Sales Order name box.
	setTimeout(() => {
		const po = d.get_field("po_no");
		if (po && po.$input) po.$input.focus();
	}, 400);

	frappe.model.with_doctype("Sales Order", () => {
		const filter_group = new frappe.ui.FilterGroup({
			parent: d.get_field("filter_area").$wrapper,
			doctype: "Sales Order",
			on_change: () => load_rows(),
		});

		// Fix for filter removal not triggering on_change correctly in some environments
		d.get_field("filter_area").$wrapper.on("click", ".remove-filter, .clear-filters", () => {
			setTimeout(() => {
				filter_group.update_filters();
				load_rows();
			}, 100);
		});


		d.get_field("sales_order_filter").$input.on(
			"change input awesomplete-selectcomplete",
			frappe.utils.debounce(() => render_rows(), 300)
		);
		d.get_field("item_filter").$input.on(
			"change input awesomplete-selectcomplete",
			frappe.utils.debounce(() => render_rows(), 300)
		);
		d.get_field("customer_filter").$input.on(
			"change input awesomplete-selectcomplete",
			frappe.utils.debounce(() => render_rows(), 300)
		);
		d.get_field("po_no").$input.on("change input", frappe.utils.debounce(() => load_rows(), 400));
		d.get_field("assorted_length").$input.on("change", () => render_rows());
		d.get_field("min_length").$input.on("input", () => render_rows());
		d.get_field("max_length").$input.on("input", () => render_rows());
		d.get_field("show_items").$input.on("change", () => render_rows());
		d.get_field("show_all_items").$input.on("change", () => render_rows());

		load_rows();

		// Expose for debugging if needed
		d.filter_group = filter_group;

		function load_rows() {
			const wrapper = d.get_field("items_html").$wrapper;
			wrapper.html(`<div class="text-muted" style="padding: 8px 0;">${__("Loading Sales Order items...")}</div>`);

			const dynamic_filters = filter_group.get_filters();
			const po_no = d.get_value("po_no");
			const current_filters = {
				...filters,
				dynamic_filters: filter_group.get_filters() || [],
				 ...(po_no ? { po_no } : {}),  
			};

			frappe.call({
				method: "madhav.doc_events.delivery_note.get_sales_order_items_for_selector",
				args: { filters: current_filters },
				callback: (r) => {
					state.rows = (r && r.message) || [];
					render_rows();
				},
			});
		}
	});

	return d;

	function render_rows() {
		const show_items = d.get_value("show_items");
		const show_all_items = d.get_value("show_all_items");
		const item_filter = d.get_value("item_filter");
		const customer_filter = d.get_value("customer_filter");
		const min_length = flt(d.get_value("min_length"));
		const max_length = flt(d.get_value("max_length"));
		const so_filter = d.get_value("sales_order_filter");
		const po_no = d.get_value("po_no");
		const assorted_length = d.get_value("assorted_length");

		let filtered_rows = state.rows.filter((row) => {
			if (!show_all_items && flt(row.reserved_qty) <= 0 ) return false;
			if (customer_filter && row.customer !== customer_filter) return false;
			if (assorted_length && row.assorted_length !== assorted_length) return false;  // ← add
			if (item_filter && !(
				(row.item_code || "").toLowerCase().includes(item_filter.toLowerCase()) ||
				(row.item_name || "").toLowerCase().includes(item_filter.toLowerCase())
			)) return false;

			const row_length = flt(row.length_size !== undefined ? row.length_size : row.length);
			if (min_length > 0 || max_length > 0) {
				if (row_length <= 0) return false; // hide rows with no length when filter is active
				if (min_length > 0 && row_length < min_length) return false;
				if (max_length > 0 && row_length > max_length) return false;
			}
			if (so_filter && row.parent !== so_filter) return false;
			return true;
		});

		const wrapper = d.get_field("items_html").$wrapper;

		if (!filtered_rows.length) {
			wrapper.html(`<div class="text-muted" style="padding:8px 0;">${__("No data found.")}</div>`);
			return;
		}

		let html = "";
		if (show_items) {
			html = render_items_table(filtered_rows);
		} else {
			html = render_sos_table(filtered_rows);
		}

		wrapper.html(html);
		setup_table_events(wrapper, show_items, filtered_rows);
	}

	function render_items_table(rows) {
		let last_so = null;
		let color_band = 0;

		const rows_html = rows.map((row) => {
			if (row.parent !== last_so) {
				if (last_so !== null) color_band = color_band ? 0 : 1;
				last_so = row.parent;
			}
			const bg_color = color_band ? "#f0faff" : "#fff";
			const checked = state.selected_children.has(row.name) ? "checked" : "";

			return `
				<tr style="background-color:${bg_color}">
					<td><input type="checkbox" class="selector-check" data-name="${frappe.utils.escape_html(row.name)}" ${checked}></td>
					<td>${frappe.utils.escape_html(row.parent || "")}</td>
					<td>${frappe.utils.escape_html(row.transaction_date || "")}</td>
					<td>${frappe.utils.escape_html(row.item_code || "")}</td>
					<td>${frappe.utils.escape_html(row.item_name || "")}</td>
					<td class="text-right">${format_number(flt(row.qty || 0))}</td>
					<td class="text-right">${format_number(flt(row.length_size ?? row.length ?? 0))}</td>
					<td class="text-right">${format_number(flt(row.pieces || 0))}</td>
					<td class="text-right">${format_number(flt(row.reserved_qty || 0))}</td>
					<td class="text-right">${format_number(flt(row.section_weight || 0))}</td>
					<td>${frappe.utils.escape_html(row.po_no || "")}</td>
        			<td>${frappe.utils.escape_html(row.assorted_length || "")}</td>
				</tr>`;
		}).join("");

		const filter_input = (col) =>
			`<td style="padding:4px;"><input type="text" class="col-filter" data-col="${col}" placeholder="Search..." style="width:100%;padding:3px 6px;border:1px solid #ccc;border-radius:4px;font-size:12px;box-sizing:border-box;"></td>`;

		const filter_number_input = (col) =>
			`<td style="padding:4px;"><input type="text" class="col-filter col-filter-number" data-col="${col}" placeholder="Search..." style="width:100%;padding:3px 6px;border:1px solid #ccc;border-radius:4px;font-size:12px;box-sizing:border-box;text-align:right;"></td>`;

		return `
			${get_table_header(rows.length)}
			<div style="max-height:420px;overflow:auto;border:1px solid var(--border-color);border-radius:6px;">
				<table class="table table-bordered" style="margin-bottom:0;min-width:1200px;">
					<thead style="position:sticky;top:0;z-index:1;background-color:#fff;">
						<tr>
							<th style="width:40px;"></th>
							<th>${__("Sales Order")}</th>
							<th>${__("Date")}</th>
							<th>${__("Item Code")}</th>
							<th>${__("Item Name")}</th>
							<th class="text-right">${__("SO Qty")}</th>
							<th class="text-right">${__("Length")}</th>
							<th class="text-right">${__("Pieces")}</th>
							<th class="text-right">${__("Reserved Qty")}</th>
							<th class="text-right">${__("Section Weight")}</th>
							<th>${__("PO No")}</th>
    						<th>${__("Assorted Length")}</th>
						</tr>
						<tr style="background-color:#f5f5f5;position:sticky;top:37px;z-index:1;">
							<td style="padding:4px;"></td>
							${filter_input("parent")}
							${filter_input("transaction_date")}
							${filter_input("item_code")}
							${filter_input("item_name")}
							${filter_number_input("qty")}
							${filter_number_input("length_size")}
							${filter_number_input("pieces")}
							${filter_number_input("reserved_qty")}
							${filter_number_input("section_weight")}
							${filter_input("po_no")}
    						${filter_input("assorted_length")}
						</tr>
					</thead>
					<tbody>${rows_html}</tbody>
				</table>
			</div>`;
	}

	function render_sos_table(rows) {
		const grouped = {};
		rows.forEach(row => {
			if (!grouped[row.parent]) {
				grouped[row.parent] = {
					name: row.parent,
					date: row.transaction_date,
					customer: row.customer,
					items: []
				};
			}
			grouped[row.parent].items.push(row);
		});

		const sos_html = Object.values(grouped).map(so => {
			const all_selected = so.items.every(item => state.selected_children.has(item.name));
			const checked = all_selected ? "checked" : "";

			return `
				<tr>
					<td><input type="checkbox" class="so-selector-check" data-parent="${frappe.utils.escape_html(so.name)}" ${checked}></td>
					<td>${frappe.utils.escape_html(so.date || "")}</td>
					<td>${frappe.utils.escape_html(so.name || "")}</td>
				</tr>`;
		}).join("");

		return `
			${get_table_header(Object.keys(grouped).length)}
			<div style="max-height:420px;overflow:auto;border:1px solid var(--border-color);border-radius:6px;">
				<table class="table table-bordered" style="margin-bottom:0;">
					<thead>
						<tr>
							<th style="width:40px;"></th>
							<th>${__("Date")}</th>
							<th>${__("Sales Order")}</th>
						</tr>
					</thead>
					<tbody>${sos_html}</tbody>
				</table>
			</div>`;
	}

	function get_table_header(row_count) {
		return `
			<div style="display:flex;justify-content:space-between;align-items:center;margin:8px 0;">
				<label style="margin:0;display:flex;align-items:center;gap:6px;">
					<input type="checkbox" class="check-all-visible">
					${__("Select all visible")}
				</label>
				<div class="text-muted">${__("Rows")}: ${row_count || ""}</div>
			</div>`;
	}

	// function setup_table_events(wrapper, show_items, rows) {
	// 	if (show_items) {
	// 		wrapper.find(".selector-check").on("change", function () {
	// 			const row_name = this.getAttribute("data-name");
	// 			if (this.checked) state.selected_children.add(row_name);
	// 			else state.selected_children.delete(row_name);
	// 		});
	// 	} else {
	// 		wrapper.find(".so-selector-check").on("change", function () {
	// 			const parent = this.getAttribute("data-parent");
	// 			const so_items = rows.filter(r => r.parent === parent);
	// 			so_items.forEach(item => {
	// 				if (this.checked) state.selected_children.add(item.name);
	// 				else state.selected_children.delete(item.name);
	// 			});
	// 		});
	// 	}

	// 	wrapper.find(".check-all-visible").on("change", function () {
	// 		const checked = this.checked;
	// 		const selector = show_items ? ".selector-check" : ".so-selector-check";
	// 		wrapper.find(selector).each(function () {
	// 			this.checked = checked;
	// 			$(this).trigger("change");
	// 		});
	// 	});
	// }
	function setup_table_events(wrapper, show_items, rows) {
		if (show_items) {
			wrapper.find(".selector-check").on("change", function () {
				const row_name = this.getAttribute("data-name");
				if (this.checked) state.selected_children.add(row_name);
				else state.selected_children.delete(row_name);
			});

			wrapper.find(".col-filter").on("input", function () {
				const col_filters = {};
				wrapper.find(".col-filter").each(function () {
					const col = this.getAttribute("data-col");
					const val = this.value.toLowerCase().trim();
					if (val) col_filters[col] = val;
				});

				wrapper.find("tbody tr").each(function () {
					const $row = $(this);
					const row_name = $row.find(".selector-check").data("name");
					const row_data = rows.find(r => r.name === row_name);
					if (!row_data) return;

					const visible = Object.entries(col_filters).every(([col, val]) => {
						// for number columns: get the actual value, handle length_size alias
						let cell_val;
						if (col === "length_size") {
							cell_val = String(flt(row_data.length_size ?? row_data.length ?? 0));
						} else {
							cell_val = String(row_data[col] !== undefined ? row_data[col] : "").toLowerCase();
						}
						return cell_val.includes(val);
					});

					$row.toggle(visible);
				});
			});

		} else {
			wrapper.find(".so-selector-check").on("change", function () {
				const parent = this.getAttribute("data-parent");
				const so_items = rows.filter(r => r.parent === parent);
				so_items.forEach(item => {
					if (this.checked) state.selected_children.add(item.name);
					else state.selected_children.delete(item.name);
				});
			});
		}

		wrapper.find(".check-all-visible").on("change", function () {
			const checked = this.checked;
			const selector = show_items ? ".selector-check" : ".so-selector-check";
			wrapper.find(selector).each(function () {
				this.checked = checked;
				$(this).trigger("change");
			});
		});
	}
}

// Rows fetched per length (round 4, team Nov 2026): lowering Pieces takes
// bars from the oldest reserved batch first. Show the weight that follows
// straight away; the server rebuilds the batch bundle the same way on save.
function preview_reserved_row_fifo(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	if (!row || !row.custom_reserved_batch_pool || cint(row.pieces) <= 0) return;
	if (frm.doc.docstatus !== 0 || cint(frm.doc.is_return)) return;
	frappe
		.call({
			method: "madhav.doc_events.delivery_note.preview_fifo_for_dn_row",
			args: {
				row: Object.assign({}, row, { _changed: "pieces" }),
				items: (frm.doc.items || []).map((d) => ({
					name: d.name,
					item_code: d.item_code,
					warehouse: d.warehouse,
					batch_no: d.batch_no,
					qty: d.qty,
					serial_and_batch_bundle: d.serial_and_batch_bundle,
				})),
			},
		})
		.then((r) => {
			const res = r && r.message;
			const live = locals[cdt][cdn];
			if (!res || !live || cint(live.pieces) !== cint(row.pieces)) return;
			if (cint(res.short_pieces) > 0) {
				frappe.show_alert({
					message: __("Row #{0}: only {1} pieces are reserved at this length.", [
						live.idx,
						res.reserved_pieces,
					]),
					indicator: "orange",
				});
				return;
			}
			if (Math.abs(flt(live.qty) - flt(res.qty)) > 0.0005) {
				// Deliver-as-Qty: an Invoice Qty still equal to Qty was never
				// typed, so it follows the new Qty (as on save).
				const follow =
					cint(live.custom_deliver_as_qty) && Math.abs(flt(live.invoice_qty) - flt(live.qty)) <= 0.0005;
				frappe.model.set_value(cdt, cdn, "qty", flt(res.qty, 3));
				if (follow) frappe.model.set_value(cdt, cdn, "invoice_qty", flt(res.qty, 3));
			}
		});
}


// Get Items From → Sales Order on a note with no customer yet: take the
// customer of the lines picked, and let ERPNext finish loading that
// customer's details (address, price list, tax template) before rows and the
// Sales Order's taxes are added, so nothing it loads overwrites them.
function fill_header_from_sales_order(frm, customer) {
	if (frm.doc.customer || !customer) return Promise.resolve();
	return frm.set_value("customer", customer).then(
		() => new Promise((resolve) => frappe.after_ajax(() => setTimeout(resolve, 300)))
	);
}
