# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Switch off the 70 billet batches imported on 24 Feb with no stock entry (team answer Q4,
4 Dec 2026: "switch them off").

They show 8,467.689 t on the batch record, but no stock ledger ever moved them, so the qty
is not in stock. Each one is switched off (disabled, batch qty 0) only if it still has no
stock ledger and no batch bundle row; anything else is left and printed. No stock or
accounts entry is made. Running it again changes nothing.
List: docs/batch-deep-dive/team-pdf-6/billet_batches_supplier.csv (stock_status
"Batch record only").
"""

import frappe

BATCHES = (
	"BATCH-00009", "BATCH-00010", "BATCH-00011", "BATCH-00012", "BATCH-00013", "BATCH-00014", "BATCH-00015",
	"BATCH-00016", "BATCH-00017", "BATCH-00018", "BATCH-00019", "BATCH-00020", "BATCH-00021", "BATCH-00022",
	"BATCH-00023", "BATCH-00024", "BATCH-00025", "BATCH-00026", "BATCH-00027", "BATCH-00028", "BATCH-00029",
	"BATCH-00030", "BATCH-00031", "BATCH-00032", "BATCH-00033", "BATCH-00034", "BATCH-00035", "BATCH-00036",
	"BATCH-00037", "BATCH-00038", "BATCH-00039", "BATCH-00040", "BATCH-00041", "BATCH-00042", "BATCH-00043",
	"BATCH-00044", "BATCH-00045", "BATCH-00046", "BATCH-00047", "BATCH-00048", "BATCH-00049", "BATCH-00050",
	"BATCH-00051", "BATCH-00052", "BATCH-00053", "BATCH-00054", "BATCH-00055", "BATCH-00056", "BATCH-00057",
	"BATCH-00058", "BATCH-00059", "BATCH-00060", "BATCH-00061", "BATCH-00062", "BATCH-00063", "BATCH-00064",
	"BATCH-00065", "BATCH-00066", "BATCH-00067", "BATCH-00068", "BATCH-00069", "BATCH-00070", "BATCH-00071",
	"BATCH-00072", "BATCH-00073", "BATCH-00074", "BATCH-00075", "BATCH-00076", "BATCH-00077", "MUBT-00007",
)


def has_ledger(batch):
	if frappe.db.exists("Stock Ledger Entry", {"batch_no": batch, "is_cancelled": 0}):
		return True
	return bool(
		frappe.db.sql(
			"""select 1 from `tabSerial and Batch Entry` e
			join `tabSerial and Batch Bundle` b on b.name = e.parent
			where e.batch_no = %s and b.docstatus < 2 limit 1""",
			batch,
		)
	)


def execute():
	done, kept = [], []
	for batch in BATCHES:
		row = frappe.db.get_value("Batch", batch, ["disabled", "batch_qty"], as_dict=True)
		if not row:
			continue
		if has_ledger(batch):
			kept.append(batch)
			continue
		if row.disabled and not row.batch_qty:
			continue
		frappe.db.set_value("Batch", batch, {"disabled": 1, "batch_qty": 0}, update_modified=False)
		done.append(batch)
	print(f"billet batches switched off: {len(done)}; kept because they have stock ledger now: {kept}")
