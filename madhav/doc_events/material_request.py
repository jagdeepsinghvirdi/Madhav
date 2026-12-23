import frappe
from frappe.utils import flt
from frappe.model.mapper import get_mapped_doc
from erpnext.stock.get_item_details import get_bin_details, get_default_bom, get_price_list_rate


def round_off_stock_qty(doc, method=None):
	"""Round stock_qty for rows where UOM is Kg and stock UOM is Nos."""

	for row in doc.items or []:
		if (row.get("uom") or "").lower() == "kg" and (row.get("stock_uom") or "").lower() == "nos":
			if row.get("stock_qty") is not None:
				row.db_set("stock_qty",round(flt(row.stock_qty)))


import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt
from erpnext.stock.get_item_details import get_price_list_rate, get_bin_details


@frappe.whitelist()
def make_material_request(source_name, target_doc=None, selected_items=None):
    """
    Create Material Request from Sales Order.
    selected_items contains: {filtered_children: [...], filter_criteria: {...}}
    """
    # Parse selected_items
    selected_item_names = []
    filter_criteria = {}
    
    if selected_items:
        items = frappe.parse_json(selected_items)
        if isinstance(items, dict):
            selected_item_names = items.get("filtered_children", []) or []
            filter_criteria = items.get("filter_criteria", {}) or {}
        elif isinstance(items, list):
            selected_item_names = [d.get("name") or d for d in items]

    requested_item_qty = get_requested_item_qty(source_name)

    def postprocess(source, target):
        if source.tc_name and frappe.db.get_value("Terms and Conditions", source.tc_name, "buying") != 1:
            target.tc_name = None
            target.terms = None

    def get_remaining_qty(so_item):
        return flt(
            flt(so_item.qty)
            - flt(requested_item_qty.get(so_item.name, {}).get("qty"))
            - max(
                flt(so_item.get("delivered_qty"))
                - flt(requested_item_qty.get(so_item.name, {}).get("received_qty")),
                0,
            )
        )

    def get_remaining_pieces(so_item, remaining_qty):
        already_requested_pieces = flt(requested_item_qty.get(so_item.name, {}).get("pieces"))

        if already_requested_pieces:
            return flt(flt(so_item.pieces) - already_requested_pieces)
        elif flt(so_item.qty):
            return flt(flt(so_item.pieces) * (flt(remaining_qty) / flt(so_item.qty)))
        return 0

    def update_item(source, target, source_parent):
        target.deliver_as_qty = source_parent.deliver_as_qty
        # Team feedback 7, Q5: QC is per order line (the header for older lines).
        line_qc = source.get("quality_required")
        target.quality_required = source_parent.quality_required if line_qc is None else line_qc
        target.project = source_parent.project

        remaining_qty = get_remaining_qty(source)
        target.qty = remaining_qty
        target.stock_qty = flt(target.qty) * flt(target.conversion_factor)
        target.pieces = get_remaining_pieces(source, remaining_qty)

        target.actual_qty = get_bin_details(
            target.item_code, target.warehouse, source_parent.company, True
        ).get("actual_qty", 0)

        args = target.as_dict().copy()
        args.update(
            {
                "company": source_parent.get("company"),
                "price_list": frappe.db.get_single_value("Buying Settings", "buying_price_list"),
                "currency": source_parent.get("currency"),
                "conversion_rate": source_parent.get("conversion_rate"),
            }
        )

        target.rate = flt(
            get_price_list_rate(args=args, item_doc=frappe.get_cached_doc("Item", target.item_code)).get(
                "price_list_rate"
            )
        )
        target.amount = target.qty * target.rate

    def item_condition(item):
        # If specific child rows were selected via checkbox, only include those
        if selected_item_names and item.name not in selected_item_names:
            return False
        if item.is_manufacture:
            return False 
        # Apply filter criteria from dialog filters (if no rows were explicitly checked,
        # but filters were applied, this ensures only matching rows come through)
        if filter_criteria:
            for field, criteria in filter_criteria.items():
                condition = criteria.get("condition", "Like")
                value = criteria.get("value", "")
                item_value = item.get(field) or ""

                if condition == "Like":
                    # Handle wildcard % matching
                    search_value = value.replace("%", "").lower()
                    if search_value and search_value not in str(item_value).lower():
                        return False
                elif condition == "=":
                    if str(value).lower() != str(item_value).lower():
                        return False
                elif condition == "in":
                    if str(item_value) not in [str(v).strip() for v in str(value).split(",")]:
                        return False
                # Add more conditions as needed

        return (
            not frappe.db.exists("Product Bundle", {"name": item.item_code, "disabled": 0})
            and get_remaining_qty(item) > 0
        )

    doc = get_mapped_doc(
        "Sales Order",
        source_name,
        {
            "Sales Order": {"doctype": "Material Request", "validation": {"docstatus": ["=", 1]}},
            "Packed Item": {
                "doctype": "Material Request Item",
                "field_map": {"parent": "sales_order", "uom": "stock_uom"},
                "postprocess": update_item,
            },
            "Sales Order Item": {
                "doctype": "Material Request Item",
                "field_map": {
                    "name": "sales_order_item",
                    "parent": "sales_order",
                    "delivery_date": "schedule_date",
                    "bom_no": "bom_no",
                    "length_size": "length_size",
                    "pieces": "pieces",
                    "assorted_length": "assorted_length",
                },
                "condition": item_condition,
                "postprocess": update_item,
            },
        },
        target_doc,
        postprocess,
    )

    return doc


def get_requested_item_qty(sales_order):
    """Get already requested qty per Sales Order Item"""
    result = {}
    data = frappe.db.sql(
        """
        SELECT 
            soi.name as so_item,
            SUM(mri.qty) as qty,
            SUM(mri.stock_qty) as received_qty,
            SUM(mri.pieces) as pieces
        FROM `tabSales Order Item` soi
        INNER JOIN `tabMaterial Request Item` mri ON mri.sales_order_item = soi.name
        INNER JOIN `tabMaterial Request` mr ON mr.name = mri.parent
        WHERE soi.parent = %s AND mr.docstatus = 1
        GROUP BY soi.name
        """,
        sales_order,
        as_dict=1,
    )
    for d in data:
        result[d.so_item] = {
            "qty": flt(d.qty),
            "received_qty": flt(d.received_qty),
            "pieces": flt(d.pieces),
        }
    return result

def get_requested_item_qty(source_name):
	result = frappe.db.sql(
		"""
		SELECT
			mri.sales_order_item,
			SUM(mri.qty)          AS qty,
			SUM(mri.pieces)       AS pieces,
			SUM(mri.received_qty) AS received_qty
		FROM `tabMaterial Request Item` mri
		JOIN `tabMaterial Request` mr ON mr.name = mri.parent
		WHERE
			mri.sales_order = %s
			AND mr.docstatus = 1
			AND mr.material_request_type = 'Purchase'
		GROUP BY mri.sales_order_item
		""",
		source_name,
		as_dict=1,
	)

	return frappe._dict({row.sales_order_item: row for row in result})


@frappe.whitelist()
def pending_order_lines(filters=None, exclude_rows=None):
	"""Trading Sales Order lines with something left to request, for Material Request > Get Items From >
	Sales Order (team feedback 23, 24 Dec 2026). Same orders and same qty left as
	``make_material_request``, which adds the ticked lines."""
	frappe.has_permission("Sales Order", "read", throw=True)
	filters = frappe._dict(frappe.parse_json(filters) or {})
	exclude_rows = set(frappe.parse_json(exclude_rows) or [])
	conditions, values = [], {}
	for key, condition in (
		("company", "so.company = %(company)s"),
		("customer", "so.customer = %(customer)s"),
		("sales_order", "so.name = %(sales_order)s"),
		("delivery_date", "soi.delivery_date <= %(delivery_date)s"),
	):
		if filters.get(key):
			conditions.append(condition)
			values[key] = filters.get(key)
	rows = frappe.db.sql(
		f"""select soi.name, soi.parent as sales_order, so.customer, so.customer_name, so.po_no,
			soi.delivery_date, soi.item_code, soi.item_name, soi.length_size, soi.assorted_length, soi.rate,
			soi.qty, soi.pieces, soi.delivered_qty, soi.uom
		from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status not in ('Closed', 'On Hold') and so.per_delivered < 99.99
			and ifnull(soi.is_manufacture, 0) = 0
			and not exists (select 1 from `tabProduct Bundle` pb where pb.name = soi.item_code and pb.disabled = 0)
			{"".join(" and " + c for c in conditions)}
		order by so.transaction_date desc, so.name desc, soi.idx""",
		values,
		as_dict=True,
	)
	if not rows:
		return []
	requested = {
		r.sales_order_item: r
		for r in frappe.db.sql(
			"""select mri.sales_order_item, sum(mri.qty) as qty, sum(mri.pieces) as pieces,
				sum(mri.received_qty) as received_qty
			from `tabMaterial Request Item` mri
			join `tabMaterial Request` mr on mr.name = mri.parent
			where mri.sales_order in %(orders)s and mr.docstatus = 1 and mr.material_request_type = 'Purchase'
			group by mri.sales_order_item""",
			{"orders": tuple({r.sales_order for r in rows})},
			as_dict=True,
		)
	}
	out = []
	for r in rows:
		if r.name in exclude_rows:
			continue
		got = requested.get(r.name) or frappe._dict()
		r.pending_qty = flt(flt(r.qty) - flt(got.qty) - max(flt(r.delivered_qty) - flt(got.received_qty), 0), 3)
		if r.pending_qty <= 0:
			continue
		if flt(got.pieces):
			r.pending_pieces = flt(r.pieces) - flt(got.pieces)
		else:
			r.pending_pieces = flt(r.pieces) * r.pending_qty / flt(r.qty) if flt(r.qty) else 0
		out.append(r)
	return out
