import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	"""QC moves from the Sales Order header to the line (team feedback 7, Q5).

	Fixtures are synced after the patches, so the fields are made here first
	(same definitions as in fixtures/custom_field.json). Every line of an
	order with Quality Required ticked gets QC; other lines keep 0.
	"""
	create_custom_fields(custom_fields(), update=True)
	copy_header_to_lines()


def custom_fields():
	"""The four fields (also in fixtures/custom_field.json). create_custom_fields
	with update=True is idempotent: a site that has them already is unchanged."""
	return {
		"Sales Order Item": [
			{
				"fieldname": "quality_required",
				"label": "Quality Required",
				"fieldtype": "Check",
				"insert_after": "remarks",
				"description": (
					"QC for this line: stock waits in Quality Inspection until a Stock Transfer "
					"accepts or rejects it. The order's Quality Required sets every line."
				),
				"module": "Madhav",
			}
		],
		"Stock Entry": [
			{
				"fieldname": "qc_for_doctype",
				"label": "QC Route For",
				"fieldtype": "Link",
				"options": "DocType",
				"insert_after": "stock_transfer",
				"read_only": 1,
				"no_copy": 1,
				"depends_on": "eval:doc.qc_for_doctype",
				"module": "Madhav",
			},
			{
				"fieldname": "qc_for_name",
				"label": "QC Route Document",
				"fieldtype": "Dynamic Link",
				"options": "qc_for_doctype",
				"insert_after": "qc_for_doctype",
				"read_only": 1,
				"no_copy": 1,
				"depends_on": "eval:doc.qc_for_doctype",
				"module": "Madhav",
			},
			{
				"fieldname": "qc_for_detail",
				"label": "QC Route Row",
				"fieldtype": "Data",
				"insert_after": "qc_for_name",
				"read_only": 1,
				"no_copy": 1,
				"hidden": 1,
				"module": "Madhav",
			},
		],
	}


def copy_header_to_lines():
	"""Lines of an order with Quality Required get QC. Returns the lines set."""
	lines = frappe.db.sql_list(
		"""
		select soi.name from `tabSales Order Item` soi
		inner join `tabSales Order` so on so.name = soi.parent
		where so.quality_required = 1 and soi.parenttype = 'Sales Order'
			and ifnull(soi.quality_required, 0) = 0
		"""
	)
	if lines:
		frappe.db.sql(
			"update `tabSales Order Item` set quality_required = 1 where name in %(lines)s",
			{"lines": tuple(lines)},
		)
	return lines
