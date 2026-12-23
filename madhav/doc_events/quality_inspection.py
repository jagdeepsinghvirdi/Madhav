
import frappe
from frappe.utils import flt

# The site's default for Sample Size (Customize Form): not a quantity anybody weighed.
DEFAULT_SAMPLE = 0.001


@frappe.whitelist()
def reference_row(reference_type, reference_name, item_code=None, child_row_reference=None):
    """What came in on the receipt / invoice row an inspection is for: qty, pieces, length, section
    weight. {} when the row is not known (no row given and the item is on several)."""
    if reference_type not in ("Purchase Receipt", "Purchase Invoice") or not reference_name:
        return {}
    frappe.has_permission(reference_type, "read", doc=reference_name, throw=True)
    return _reference_row(reference_type, reference_name, item_code, child_row_reference)


def _reference_row(reference_type, reference_name, item_code=None, child_row_reference=None):
    if reference_type not in ("Purchase Receipt", "Purchase Invoice") or not reference_name:
        return {}
    doctype = reference_type + " Item"
    fields = ["name", "qty", "received_qty", "rejected_qty"]
    fields += [f for f in ("pieces", "average_length", "section_weight") if frappe.db.has_column(doctype, f)]
    filters = {"parent": reference_name}
    if child_row_reference:
        filters["name"] = child_row_reference
    elif item_code:
        filters["item_code"] = item_code
    rows = frappe.get_all(doctype, filters=filters, fields=fields, limit=2)
    if len(rows) != 1:
        return {}
    row = rows[0]
    row.sample_size = flt(row.received_qty) or flt(row.qty) + flt(row.rejected_qty)
    return row


def fill_sample_size(self, method=None):
    """before_validate (team feedback 23, MAD-244): an inspection made by hand opened with the
    default Sample Size 0.001 and could not be raised, and 0.001 t went back to the receipt. A draft
    that still has that default gets what came in on its row."""
    if self.docstatus != 0 or flt(self.sample_size) > DEFAULT_SAMPLE:
        return
    row = _reference_row(self.reference_type, self.reference_name, self.item_code, self.get("child_row_reference"))
    if flt(row.get("sample_size")) > DEFAULT_SAMPLE:
        self.sample_size = row.get("sample_size")
        if self.meta.has_field("sample_length_size") and not flt(self.get("sample_length_size")):
            self.sample_length_size = row.get("average_length")
            self.accepted_length_size = flt(self.sample_length_size) - flt(self.get("rejected_length_size"))


def validate(self,method):
    self.accepted_qty = (self.sample_size or 0) - (self.rejected_qty or 0)
    if self.reference_type in ["Purchase Order","Purchase Receipt","Purchase Invoice"]:
        doc = frappe.get_doc(self.reference_type,self.reference_name)
        self.db_set("supplier",doc.supplier)
        self.db_set("supplier_name",doc.supplier_name)
def update_purchase_receipt_quantities(qi, method):
    # Only for Purchase Receipt reference
    if qi.reference_type != "Purchase Receipt":
        return

    if not qi.reference_name or not qi.item_code:
        return

    # Fetch corresponding Purchase Receipt Item row
    pr_item_name = frappe.db.get_value(
        "Purchase Receipt Item",
        {
            "parent": qi.reference_name,
            "item_code": qi.item_code,
            "name":qi.child_row_reference
        },
        "name"
    )

    if not pr_item_name:
        frappe.throw(
            f"No Purchase Receipt Item found for {qi.reference_name} and item {qi.item_code}"
        )

    # Load the Purchase Receipt Item document
    pr_item = frappe.get_doc("Purchase Receipt Item", pr_item_name)

    # accepted_qty = sample_size
    # pr_item.qty = qi.sample_size or 0
    pr_item.qty = qi.accepted_qty or 0

    # rejected_qty = rejected_qty from QI
    pr_item.rejected_qty = qi.rejected_qty or 0
    

    # Save the child table row (commits automatically if inside a larger transaction)
    pr_item.save()
