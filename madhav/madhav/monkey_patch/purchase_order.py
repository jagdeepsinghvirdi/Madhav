"""Purchase Order: the hidden header "MR" follows the item rows (team item 11, 16 Dec 2026).

Purchase Order has a hidden header field ``mr`` (Link to Material Request, made on the
site, shown in the report "RJ PENDING PO TO GRN AND BILLED REPORT"). Frappe's mapper fills
it with the first Material Request fetched into the order and never changes it again. When
that Material Request is cancelled and its rows are removed, the header still points at it,
and Frappe's link check refuses the save with "Cannot link cancelled document: MR: ...",
although no row uses it any more. The check runs before any validate hook, so the header is
put right just before it.

Rows that still point at a cancelled Material Request are refused as before: only the
header is corrected, never a row.
"""

from frappe.model.document import Document


def header_material_request(doc):
	"""What the header MR should be: kept if a row still uses it, else the first row's
	Material Request, else empty. Returns the value; changes nothing."""
	current = doc.get("mr")
	if not current:
		return current
	row_mrs = []
	for row in doc.get("items") or []:
		mr = row.get("material_request")
		if mr and mr not in row_mrs:
			row_mrs.append(mr)
	if current in row_mrs:
		return current
	return row_mrs[0] if row_mrs else None


def sync_header_material_request(doc):
	"""Correct a stale header MR on a draft (or on its Submit). A submitted order is left
	alone: the field cannot change after submit."""
	if not doc.meta.has_field("mr"):
		return
	if doc.docstatus != 0 and doc.get("_action") != "submit":
		return
	value = header_material_request(doc)
	if value != doc.get("mr"):
		doc.mr = value


def _validate_links(self):
	sync_header_material_request(self)
	return Document._validate_links(self)
