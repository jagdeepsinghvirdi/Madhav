frappe.ui.form.on("Quality Inspection", {
	validate: function(frm) {
		// Ensure accepted_qty is correctly calculated before saving
		update_accepted_qty(frm);
		update_length_size(frm)
	},
	refresh(frm) {
		// Set inspected_by once when creating a new Quality Inspection
		if(!frm.doc.inspected_by) {
			frm.set_value("inspected_by", frappe.session.user);
		}

		set_sample_from_reference(frm);
	},
	reference_name: (frm) => set_sample_from_reference(frm),
	item_code: (frm) => set_sample_from_reference(frm),
	child_row_reference: (frm) => set_sample_from_reference(frm),

	rejected_qty(frm) {
	update_accepted_qty(frm);
	},
	rejected_length_size(frm) {
		update_length_size(frm);
	},
	sample_length_size(frm) {
		update_length_size(frm);
	},
	sample_size(frm) {
		const entered = parseFloat(frm.doc.sample_size) || 0;
		const max_allowed = parseFloat(frm._max_sample_size_from_pr) || 0;

		if (max_allowed && entered > max_allowed) {
			frappe.msgprint({
				message: __("You are not allowed to set Sample Size more than {0}.", [max_allowed]),
				indicator: "red",
			});
			frm.set_value("sample_size", max_allowed);
		}

		update_accepted_qty(frm);
	},
});

// The most that can be inspected is what came in on the receipt / invoice row. The form opens with a
// default Sample Size of 0.001, which used to be taken as that limit (team feedback 23, MAD-244).
const set_sample_from_reference = (frm) => {
	const doc = frm.doc;
	if (doc.docstatus !== 0 || !doc.reference_name || !["Purchase Receipt", "Purchase Invoice"].includes(doc.reference_type)) return;
	const asked = [doc.reference_name, doc.item_code, doc.child_row_reference].join("|");
	frappe.xcall("madhav.doc_events.quality_inspection.reference_row", {
		reference_type: doc.reference_type,
		reference_name: doc.reference_name,
		item_code: doc.item_code,
		child_row_reference: doc.child_row_reference,
	}).then((row) => {
		if ([frm.doc.reference_name, frm.doc.item_code, frm.doc.child_row_reference].join("|") !== asked) return;
		frm._max_sample_size_from_pr = flt((row || {}).sample_size);
		if (!frm._max_sample_size_from_pr) return;
		if (flt(frm.doc.sample_size) <= 0.001 && frm._max_sample_size_from_pr > 0.001) {
			frm.set_value("sample_size", frm._max_sample_size_from_pr);
			if (frm.fields_dict.sample_length_size && !flt(frm.doc.sample_length_size) && flt(row.average_length)) frm.set_value("sample_length_size", row.average_length);
		}
	});
};

const update_accepted_qty = (frm) => {
	const sample_size = parseFloat(frm.doc.sample_size) || 0;
	const rejected_qty = parseFloat(frm.doc.rejected_qty) || 0;

	// accepted_qty = sample_size - rejected_qty (never below zero)
	const accepted_qty = Math.max(sample_size - rejected_qty, 0);
	frm.set_value("accepted_qty", accepted_qty);
};

const update_length_size = (frm) => {
	const sample_length_size = parseFloat(frm.doc.sample_length_size) || 0;
	const rejected_length_size = parseFloat(frm.doc.rejected_length_size) || 0;

	// accepted_qty = sample_size - rejected_qty (never below zero)
	const accepted_length_size = Math.max(sample_length_size - rejected_length_size, 0);
	frm.set_value("accepted_length_size", accepted_length_size);
};

