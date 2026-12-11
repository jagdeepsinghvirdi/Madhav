# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.utils import cint, flt
from frappe.model.document import Document
from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
	get_available_qty_to_reserve,
)


RELEASED_SRE_PREFIX = "MADHAV_ST_RELEASED_SRE::"
# QC holds this transfer accepted or rejected (team feedback 7, Q5), so a
# cancel can give them back.
QC_DECISION_PREFIX = "MADHAV_ST_QC::"
HOLD_SOURCE = "Stock Reservation Entry"


def resolve_sre_sb_dimensions(qty=0, pieces=None, length=None, section_weight=None, batch_vals=None):
	"""Pick Pcs/Length/section_weight for SRE sb_entries from transfer row, else Batch.

	Transfer tonne qty is reserved separately — never derive reserved_qty from
	Item.weight_per_meter × SO pieces (that produced ~0.788 for 1T transfers).
	"""
	batch_vals = batch_vals or {}
	entry_pieces = flt(pieces)
	entry_length = flt(length)
	entry_section_weight = flt(section_weight)

	if not entry_length:
		entry_length = flt(batch_vals.get("average_length") or batch_vals.get("length") or 0)
	if not entry_section_weight:
		entry_section_weight = flt(batch_vals.get("section_weight") or 0)
	# The SRE must carry the pieces for this transferred quantity, never
	# the complete Batch.pieces value.
	if flt(qty) > 0 and entry_length and entry_section_weight:
		from madhav.madhav.utils.stock_piece_utils import int_pieces_from_qty
		entry_pieces = int_pieces_from_qty(qty, entry_length, entry_section_weight)
	elif not entry_pieces:
		entry_pieces = 0

	return entry_pieces, entry_length, entry_section_weight


def _cancel_psles_for_voucher(voucher_no):
	"""Cancel Piece Stock Ledger Entries for a Stock Entry so warehouse pieces roll back."""
	if not voucher_no:
		return
	psles = frappe.get_all(
		"Piece Stock Ledger Entry",
		filters={"voucher_no": voucher_no, "docstatus": 1},
		pluck="name",
	)
	for psle_name in psles:
		psle = frappe.get_doc("Piece Stock Ledger Entry", psle_name)
		psle.flags.ignore_permissions = True
		psle.flags.ignore_links = True
		psle.cancel()


# A piece-ledger row belongs to a batch when it names the batch, or (older
# rows without batch_no) when its bundle holds that one batch only.
PSLE_BATCH_MATCH = """(
	psle.batch_no = %(batch_no)s
	OR (
		IFNULL(psle.batch_no, '') = ''
		AND psle.serial_and_batch_bundle IS NOT NULL
		AND EXISTS (
			SELECT 1 FROM `tabSerial and Batch Entry` sbe
			WHERE sbe.parent = psle.serial_and_batch_bundle AND sbe.batch_no = %(batch_no)s
		)
		AND (
			SELECT COUNT(DISTINCT sbe2.batch_no) FROM `tabSerial and Batch Entry` sbe2
			WHERE sbe2.parent = psle.serial_and_batch_bundle AND IFNULL(sbe2.batch_no, '') != ''
		) = 1
	)
)"""


def get_live_batch_qty(item_code, warehouse, batch_no):
	"""Physical batch quantity in one warehouse; never read Batch.batch_qty."""
	if not item_code or not warehouse or not batch_no:
		return 0
	# The batch's own share of each movement. sle.actual_qty is the whole
	# bundle, so a delivery of several batches used to be counted in full
	# against each of them (round 4 fix; e.g. MUBT-03524 showed -10.745 t
	# where ERPNext has 0).
	return flt(frappe.db.sql(
		"""
		SELECT COALESCE(SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)), 0)
		FROM `tabStock Ledger Entry` sle
		INNER JOIN `tabSerial and Batch Entry` sbe
			ON sbe.parent = sle.serial_and_batch_bundle
		WHERE sle.item_code = %s AND sle.warehouse = %s
		  AND sbe.batch_no = %s AND sle.is_cancelled = 0
		""",
		(item_code, warehouse, batch_no),
	)[0][0])


def get_live_batch_pieces(item_code, warehouse, batch_no):
	"""Physical pieces in one warehouse, when piece ledger history exists."""
	if not item_code or not warehouse or not batch_no:
		return None
	# Piece rows carry their batch; older rows without one count only through
	# a single-batch bundle. Joining through the bundle credited every batch
	# of a multi-batch movement with all of its pieces (round 4 fix, same
	# rule as Delivery Note get_batch_available_pieces).
	rows = frappe.db.sql(
		f"""
		SELECT COUNT(psle.name), COALESCE(SUM(psle.actual_qty), 0)
		FROM `tabPiece Stock Ledger Entry` psle
		WHERE psle.item_code = %(item_code)s AND psle.warehouse = %(warehouse)s
		  AND psle.is_cancelled = 0
		  AND {PSLE_BATCH_MATCH}
		""",
		{"item_code": item_code, "warehouse": warehouse, "batch_no": batch_no},
	)
	return flt(rows[0][1]) if rows and rows[0][0] else None


def get_reserved_batch_map(warehouse, batch_nos, own_lines=None):
	"""Open Sales Order reservations per batch in one warehouse.

	Returns ``{batch_no: {"qty": undelivered reserved qty, "pieces": open pieces}}``
	from submitted, not-yet-delivered batch-based Stock Reservation Entries
	(Madhav reserves by batch; qty-only reservations are not batch specific).

	``own_lines`` is ``{batch_no: Sales Order Item}``: the order line the
	batch was made / bought for. A reservation for that same line does not
	count (Harsh, 14 Nov 2026: stock reserved for the same Sales Order line
	stays available for that order; the transfer moves the reservation with
	the stock). Reservations for any other line do count: moving that stock
	would leave another order's reservation pointing at stock that is gone.
	"""
	batch_nos = [b for b in (batch_nos or []) if b]
	if not warehouse or not batch_nos:
		return {}
	rows = frappe.db.sql(
		"""
		SELECT sbe.batch_no, sre.voucher_detail_no,
			sbe.qty, IFNULL(sbe.delivered_qty, 0) AS delivered_qty,
			IFNULL(sbe.pieces, 0) AS pieces
		FROM `tabStock Reservation Entry` sre
		INNER JOIN `tabSerial and Batch Entry` sbe
			ON sbe.parent = sre.name AND sbe.parenttype = 'Stock Reservation Entry'
		WHERE sre.docstatus = 1
		  AND sre.status IN ('Reserved', 'Partially Reserved', 'Partially Delivered')
		  AND sre.warehouse = %(warehouse)s
		  AND sbe.batch_no IN %(batch_nos)s
		""",
		{"warehouse": warehouse, "batch_nos": tuple(batch_nos)},
		as_dict=True,
	)
	own_lines = own_lines or {}
	rows = [
		r for r in rows
		if not (own_lines.get(r.get("batch_no")) and r.get("voucher_detail_no") == own_lines.get(r.get("batch_no")))
	]
	out = summarize_reserved_batches(rows)
	# Held in QC for an order line, not reserved yet (MAD-134): not free either.
	from madhav.madhav.utils.qc_line import held_batch_map

	for batch_no, held in held_batch_map(warehouse, batch_nos).items():
		cur = out.setdefault(batch_no, {"qty": 0.0, "pieces": 0.0})
		cur["qty"] += flt(held["qty"])
		cur["pieces"] += flt(held["pieces"])
	return out


def summarize_reserved_batches(rows):
	"""Sum open reserved qty / pieces per batch (pieces pro-rata to undelivered qty)."""
	out = {}
	for r in rows or []:
		qty = flt(r.get("qty"))
		open_qty = max(qty - flt(r.get("delivered_qty")), 0)
		if open_qty <= 0:
			continue
		pieces = flt(r.get("pieces"))
		open_pieces = pieces * open_qty / qty if qty > 0 else 0
		cur = out.setdefault(r.get("batch_no"), {"qty": 0.0, "pieces": 0.0})
		cur["qty"] += open_qty
		cur["pieces"] += open_pieces
	return out


def free_batch_limits(live_qty, live_pieces, reserved):
	"""Qty / pieces of a batch that a Stock Transfer may move (live minus reserved)."""
	reserved = reserved or {}
	free_qty = max(flt(flt(live_qty) - flt(reserved.get("qty")), 3), 0)
	free_pieces = None
	if live_pieces is not None:
		free_pieces = max(flt(live_pieces) - round(flt(reserved.get("pieces"))), 0)
	return free_qty, free_pieces


class StockTransfer(Document):

    def before_cancel(self):
        # UI "Cancel All" tries to cancel the Material Transfer *before* this
        # Stock Transfer is cancelled. That fails with LinkExistsError because
        # ST.stock_entry still points at the SE. Backend on_cancel cancels the
        # SE after ST is already docstatus=2 — so ignore SE in the link check
        # and in the form's cancel-all dialog (see stock_transfer.js).
        self.ignore_linked_doctypes = ["Stock Entry"]

    def on_cancel(self):
        """Unreserve stock, then reverse Material Transfer back to source warehouse.

        Works for any source → target warehouse pair (not tied to specific WH names).

        Critical: linked ``stock_entry`` must be cancelled. Historically
        ``db.set_value`` during ``before_submit`` was overwritten on submit save,
        leaving ``stock_entry`` blank — cancel then skipped the SE and stock
        stayed in the target warehouse.

        Order matters: this runs after ST is already cancelled in the DB, so
        cancelling the SE is not blocked by the ST → SE link.
        """
        errors = []

        # 0) QC decisions (team feedback 7, Q5): drop the reservations made
        # for accepted stock before the stock goes back to QC.
        qc_records = self.get_qc_decisions()
        self.cancel_accepted_reservations(qc_records)

        # 1) Cancel every active SRE created from this Stock Transfer
        sre_names = frappe.get_all(
            "Stock Reservation Entry",
            filters={
                "from_voucher_type": self.doctype,
                "from_voucher_no": self.name,
                "docstatus": 1,
            },
            pluck="name",
        )
        for sre_name in sre_names:
            try:
                sre = frappe.get_doc("Stock Reservation Entry", sre_name)
                sre.flags.ignore_permissions = True
                sre.cancel()
                # Break circular link so SE/ST cancel is not blocked
                sre.db_set("from_voucher_no", "", update_modified=False)
                sre.db_set("from_voucher_detail_no", "", update_modified=False)
            except Exception:
                frappe.log_error(
                    title="Stock Transfer Cancel - SRE Error",
                    message=f"{self.name} / {sre_name}\n{frappe.get_traceback()}",
                )
                errors.append(f"SRE {sre_name}")

        # 2) Resolve linked Material Transfer (field may be blank on older docs)
        se_name = self._resolve_linked_stock_entry()

        # Drop both sides of the link before SE cancel so neither document
        # blocks the other if ignore_links is not honoured somewhere.
        if self.stock_entry or se_name:
            self.db_set("stock_entry", "", update_modified=False)

        if se_name:
            try:
                se = frappe.get_doc("Stock Entry", se_name)
                if se.docstatus == 1:
                    if se.meta.has_field("stock_transfer"):
                        se.db_set("stock_transfer", "", update_modified=False)
                    # Cancel piece ledgers before SE so links do not block
                    _cancel_psles_for_voucher(se_name)
                    se.flags.ignore_permissions = True
                    se.flags.ignore_links = True
                    se.cancel()
            except Exception:
                frappe.log_error(
                    title="Stock Transfer Cancel - Stock Entry Error",
                    message=f"{self.name} / {se_name}\n{frappe.get_traceback()}",
                )
                errors.append(f"Stock Entry {se_name}")
        elif self.transfer_item:
            # Submitted transfers always create an SE — missing link means
            # stock would stay in the target warehouse if we continue.
            errors.append("linked Stock Entry not found (cannot rollback warehouse qty)")

        # Stock is back in the source warehouse: give back any reservation
        # of the batch's own order line that the transfer moved.
        if not errors:
            errors.extend(self.restore_released_reservations())
        if not errors:
            self.restore_qc_holds(qc_records)

        if errors:
            frappe.throw(
                _(
                    "Stock Transfer {0} cancel incomplete — stock may still be in "
                    "the target warehouse. Failed: {1}"
                ).format(frappe.bold(self.name), ", ".join(errors)),
                title=_("Cancel Rollback Failed"),
            )

    def _resolve_linked_stock_entry(self):
        """Find Material Transfer for this ST even if stock_entry field is empty.

        Matching uses this document's source/target warehouses (any WH names).
        """
        if self.stock_entry and frappe.db.exists("Stock Entry", self.stock_entry):
            return self.stock_entry

        # Preferred: reverse link on Stock Entry
        if frappe.get_meta("Stock Entry").has_field("stock_transfer"):
            se_name = frappe.db.get_value(
                "Stock Entry",
                {"stock_transfer": self.name, "docstatus": ["<", 2]},
                "name",
                order_by="docstatus desc, creation desc",
            )
            if se_name:
                return se_name

        # Fallback for legacy docs (blank stock_entry / stock_transfer link):
        # match Material Transfer by this ST's warehouses + posting date + batch.
        #
        # Stock Entries owned by another Stock Transfer are excluded, otherwise
        # cancelling this transfer would reverse someone else's stock movement
        # when both moved the same batch between the same warehouses on the
        # same day. If more than one unowned candidate still matches, the match
        # is ambiguous and we return nothing so the caller fails loudly instead
        # of cancelling the wrong document.
        if not self.transfer_item:
            return None

        candidates = set()
        for row in self.transfer_item:
            batch_no = row.batch
            if not batch_no:
                continue

            from_wh = row.source_warehouse or self.source_warehouse
            to_wh = row.target_warehouse or self.target_warehouse
            if not from_wh or not to_wh:
                continue

            rows = frappe.db.sql(
                """
                SELECT DISTINCT se.name
                FROM `tabStock Entry` se
                INNER JOIN `tabStock Entry Detail` sed ON sed.parent = se.name
                WHERE se.docstatus = 1
                  AND se.stock_entry_type = 'Material Transfer'
                  AND se.from_warehouse = %(from_wh)s
                  AND se.to_warehouse = %(to_wh)s
                  AND se.posting_date = %(posting_date)s
                  AND sed.batch_no = %(batch_no)s
                  AND sed.item_code = %(item_code)s
                  AND IFNULL(se.stock_transfer, '') IN ('', %(name)s)
                  AND se.name NOT IN (
                      SELECT IFNULL(st.stock_entry, '')
                      FROM `tabStock Transfer` st
                      WHERE st.name != %(name)s
                        AND IFNULL(st.stock_entry, '') != ''
                  )
                """,
                {
                    "from_wh": from_wh,
                    "to_wh": to_wh,
                    "posting_date": self.posting_date,
                    "batch_no": batch_no,
                    "item_code": row.item_code,
                    "name": self.name,
                },
            )
            candidates.update(r[0] for r in rows)

        # One Stock Transfer always creates exactly one Material Transfer, so a
        # genuine match collapses to a single Stock Entry across all rows.
        if len(candidates) == 1:
            return candidates.pop()

        return None

    def validate(self):
        self.align_transfer_row_dimensions()
        self.validate_transfer_item_limits()
        self.add_customer_and_po_no()

    def align_transfer_row_dimensions(self):
        """Keep transferred Tonne qty authoritative when Pcs + Length are set.

        Aligns section_weight so qty ≈ pcs × length × sw / 1000, instead of
        silently rewriting qty from a mismatched Batch/Item section_weight.
        """
        for item in self.transfer_item or []:
            pieces = flt(item.pieces)
            length = flt(item.length)
            qty = flt(item.qty)
            if pieces > 0 and length > 0 and qty > 0:
                item.section_weight = flt((qty * 1000) / (pieces * length), 6)
        
    def add_customer_and_po_no(self):
        for row in self.transfer_item:
            if row.source_document_type == HOLD_SOURCE:
                so_name = frappe.db.get_value(HOLD_SOURCE, row.source_document_name, "voucher_no")
                so = frappe.db.get_value(
                    "Sales Order", so_name, ["customer", "customer_name", "po_no"], as_dict=True
                ) if so_name else None
                if so:
                    row.customer = so.customer
                    row.customer_name = so.customer_name
                    row.customer_po_no = so.po_no

            elif row.source_document_type == "Stock Entry" and self.pending_hold_of(row):
                hold = self.pending_hold_of(row)
                so = frappe.db.get_value(
                    "Sales Order", hold.sales_order, ["customer", "customer_name", "po_no"], as_dict=True
                ) or {}
                row.customer = so.get("customer")
                row.customer_name = so.get("customer_name")
                row.customer_po_no = so.get("po_no")

            elif row.source_document_type == "Stock Entry":
                work_order = frappe.db.get_value(
                    "Stock Entry",
                    row.source_document_name,
                    "work_order"
                )

                if work_order:
                    wo = frappe.get_doc("Work Order", work_order)
                    row.customer = wo.customer
                    row.customer_name = frappe.db.get_value(
                        "Customer", wo.customer, "customer_name"
                    )
                    row.customer_po_no = wo.po_no

            elif row.source_document_type == "Purchase Receipt":
                # Fetch Sales Order from Purchase Receipt Item
                pr_item = frappe.db.get_value(
                    "Purchase Receipt Item",
                    {
                        "parent": row.source_document_name,
                        "item_code": row.item_code, 
                        "batch_no": row.batch
                    },
                    ["sales_order", "sales_order_item"],
                    as_dict=True,
                )

                if pr_item and pr_item.sales_order:
                    so = frappe.db.get_value(
                        "Sales Order",
                        pr_item.sales_order,
                        ["customer", "po_no"],
                        as_dict=True,
                    )

                    if so:
                        row.customer = so.customer
                        row.customer_name = frappe.db.get_value(
                            "Customer",
                            so.customer,
                            "customer_name",
                        )
                        row.customer_po_no = so.po_no

    def before_submit(self):
        # MAD-199: what the order lines still had to plan, before the move.
        self._plan_before = self.lines_left_to_plan(self.rejected_order_lines())
        # Holds data collected while creating the Stock Entry so on_submit
        # can create the Stock Reservation Entries afterwards.
        # Build + validate reservation candidates BEFORE creating the Stock
        # Entry so a length-tolerance failure cannot leave an orphaned SE.
        self._fg_reservation_data = []
        skipped_warehouse = []
        # Stock held in QC for an order line: accept or reject it before the
        # stock moves (team feedback 7, Q5).
        self.release_qc_holds()

        for row in self.transfer_item:
            if not row.source_document_type or row.source_document_type == HOLD_SOURCE:
                continue
            if self.pending_hold_of(row):
                continue  # MAD-134: reserved in accept_qc_holds

            # Get work order name from the source document
            if row.source_document_type == "Stock Entry":
                wo_name = frappe.db.get_value(
                    row.source_document_type,
                    row.source_document_name,
                    "work_order"
                )
                if not wo_name:
                    continue

                # Fetch the Work Order doc to get sales_order and sales_order_item
                wor = frappe.get_doc("Work Order", wo_name)

                if not wor.sales_order or not wor.sales_order_item:
                    continue

                # Get the qty from the specific Sales Order Item linked to this WO
                so_qty = frappe.db.get_value(
                    "Sales Order Item",
                    wor.sales_order_item,   # this is the SO Item row name stored on WO
                    "qty"
                )

                if not so_qty:
                    continue

                # Auto-reserve only when Target Warehouse matches the SO
                # item warehouse (Finished Goods / SO line warehouse).
                # Do not key off Work Order.fg_warehouse — QI → FG transfers
                # must still reserve when the target is the SO warehouse.
                target_wh = row.target_warehouse or self.target_warehouse
                so_wh = frappe.db.get_value(
                    "Sales Order Item", wor.sales_order_item, "warehouse"
                )
                if so_wh and target_wh and so_wh == target_wh:
                    payload = self._build_fg_reservation_payload(
                        row,
                        so_qty=so_qty,
                        work_order=wo_name,
                        sales_order=wor.sales_order,
                        sales_order_item=wor.sales_order_item,
                    )
                    self._fg_reservation_data.append(payload)
                elif wor.sales_order:
                    skipped_warehouse.append((
                        wor.sales_order_item,
                        f"Row #{row.idx}: {row.item_code} "
                        f"(target {target_wh or '-'} ≠ SO warehouse {so_wh or '-'})"
                    ))
            elif row.source_document_type == "Purchase Receipt":
                pr_item = frappe.db.get_value(
                    "Purchase Receipt Item",
                    {
                        "parent": row.source_document_name,
                        "item_code": row.item_code,
                    },
                    ["sales_order", "sales_order_item"],
                    as_dict=True,
                )

                if not pr_item or not pr_item.sales_order or not pr_item.sales_order_item:
                    continue

                so_qty = frappe.db.get_value(
                    "Sales Order Item",
                    pr_item.sales_order_item,
                    "qty"
                )

                if not so_qty:
                    continue

                target_wh = row.target_warehouse or self.target_warehouse
                so_wh = frappe.db.get_value(
                    "Sales Order Item", pr_item.sales_order_item, "warehouse"
                )
                if so_wh and target_wh and so_wh == target_wh:
                    payload = self._build_fg_reservation_payload(
                        row,
                        so_qty=so_qty,
                        work_order=None,
                        sales_order=pr_item.sales_order,
                        sales_order_item=pr_item.sales_order_item,
                    )
                    self._fg_reservation_data.append(payload)
                else:
                    skipped_warehouse.append((
                        pr_item.sales_order_item,
                        f"Row #{row.idx}: {row.item_code} "
                        f"(target {target_wh or '-'} ≠ SO warehouse {so_wh or '-'})"
                    ))

        # Shown in on_submit, after the move: a row whose line the move gives
        # back to the Production Plan gets only that message (MAD-199).
        self._skipped_warehouse = skipped_warehouse

        self.create_stock_entry()

    def notify_reservation_skipped(self, back_lines=()):
        """The orange "Reservation Skipped" note, without the rows whose order
        line goes back to the Production Plan: stock rejected from Quality
        Inspection is not meant to be reserved, and the blue "Back to
        Production Plan" message already says what happens to it (fb12,
        MAD-199: the team saw both in one pop-up)."""
        skipped = [
            text for line, text in getattr(self, "_skipped_warehouse", None) or []
            if not (line and line in back_lines)
        ]
        if skipped:
            frappe.msgprint(
                _(
                    "Stock reservation was skipped because the Target Warehouse "
                    "does not match the Sales Order item warehouse:<br><ul><li>{0}</li></ul>"
                ).format("</li><li>".join(skipped)),
                title=_("Reservation Skipped"),
                indicator="orange",
            )

    def restore_released_reservations(self):
        """On cancel: give back an own-line reservation a round 3 transfer moved.

        Transfers no longer move reservations (feedback 3, 21 Nov 2026); this
        stays for transfers submitted on demo between 14 and 21 Nov 2026.
        """
        from madhav.madhav.doctype.party_transfer.party_transfer import (
            recreate_reservation,
            trim_reservation,
        )

        content = frappe.db.get_value(
            "Comment",
            {
                "reference_doctype": self.doctype, "reference_name": self.name,
                "content": ["like", RELEASED_SRE_PREFIX + "%"],
            },
            "content",
        )
        if not content:
            return []
        errors = []
        for r in json.loads(content[len(RELEASED_SRE_PREFIX):]):
            try:
                source = frappe.get_doc("Stock Reservation Entry", r["sre"])
                if source.docstatus == 1:
                    trim_reservation(source, r["batch_no"], -flt(r["qty"]), -cint(r["pieces"]))
                else:
                    recreate_reservation(source, frappe._dict(
                        transfer_qty=r["qty"], batch_no=r["batch_no"], warehouse=r["warehouse"],
                        transfer_pieces=r["pieces"], length=r["length"], section_weight=r["section_weight"],
                    ))
            except Exception:
                frappe.log_error(
                    title="Stock Transfer Cancel - restore reservation",
                    message=f"{self.name} / {r.get('sre')}\n{frappe.get_traceback()}",
                )
                errors.append(f"reservation {r.get('sre')}")
        return errors

    def _build_fg_reservation_payload(
        self, row, so_qty, work_order, sales_order, sales_order_item
    ):
        """Collect transfer-row qty/pcs/length for FG reservation (not SO line)."""
        return {
            "item_code": row.item_code,
            "warehouse": self.target_warehouse,
            "qty": flt(row.qty),
            "pieces": flt(row.pieces),
            "length": flt(row.length),
            "section_weight": flt(row.section_weight),
            "so_qty": so_qty,
            "name": self.name,
            "stock_uom": frappe.db.get_value("Item", row.item_code, "stock_uom"),
            "work_order": work_order,
            "sales_order": sales_order,
            "sales_order_item": sales_order_item,
            "batch_no": row.batch,
            "quality_required": 0,
            "from_voucher_type": self.doctype,
            "from_voucher_no": self.name,
            "from_voucher_detail_no": row.name,
        }

    def on_submit(self):
        # Re-persist SE link after submit save (guards against field wipe)
        if self.stock_entry:
            frappe.db.set_value(
                "Stock Transfer",
                self.name,
                "stock_entry",
                self.stock_entry,
                update_modified=False,
            )

        for data in getattr(self, "_fg_reservation_data", []):
            self.create_fg_stock_reservation(
                item_code=data["item_code"],
                warehouse=data["warehouse"],
                qty=data["qty"],
                so_qty=data["so_qty"],
                name=data["name"],
                stock_uom=data["stock_uom"],
                work_order=data["work_order"],
                sales_order=data["sales_order"],
                sales_order_item=data["sales_order_item"],
                batch_no=data["batch_no"],
                quality_required=data["quality_required"],
                from_voucher_type=data["from_voucher_type"],
                from_voucher_no=data["from_voucher_no"],
                from_voucher_detail_no=data["from_voucher_detail_no"],
                pieces=data.get("pieces"),
                length=data.get("length"),
                section_weight=data.get("section_weight"),
            )

        self.accept_qc_holds()
        back = self.back_to_production_plan()
        self.notify_reservation_skipped({l.line for l, _qty, _pcs in back})
        self.notify_back_to_production_plan(back)

    # ------------------------------------------------------------------
    # Rejected steel back to the Production Plan (team feedback 12, MAD-199)
    # ------------------------------------------------------------------

    def rejected_order_lines(self):
        """Order lines this transfer may give back to the Production Plan: rows
        sent to a rejected warehouse that are the line's own production (its
        Work Order's Manufacture entry, as production_demand counts rejected
        production, MAD-200) or stock held in QC for the line. The message
        shows only if what the line has left to plan really goes up."""
        lines = set()
        for row in self.transfer_item or []:
            target = row.target_warehouse or self.target_warehouse
            if not target or not frappe.db.get_value("Warehouse", target, "is_rejected_warehouse"):
                continue
            if row.source_document_type == HOLD_SOURCE and row.source_document_name:
                line = frappe.db.get_value(HOLD_SOURCE, row.source_document_name, "voucher_detail_no")
            elif self.pending_hold_of(row):
                # Stock moved to QC for the line (MAD-134).
                line = self.pending_hold_of(row).sales_order_item
            elif row.source_document_type == "Stock Entry" and row.source_document_name:
                line = frappe.db.sql(
                    """select wo.sales_order_item from `tabStock Entry` se
                    join `tabWork Order` wo on wo.name = se.work_order
                        and ifnull(wo.production_plan_sub_assembly_item, '') = ''
                    where se.name = %s and se.docstatus = 1 and se.purpose = 'Manufacture'
                        and wo.production_item = %s""",
                    (row.source_document_name, row.item_code),
                )
                line = line[0][0] if line else None
            else:
                line = None
            if line:
                lines.add(line)
        return lines

    def lines_left_to_plan(self, lines):
        """{line: (qty, pieces)} a new Production Plan would still take, for lines of
        submitted orders that Get Sales Orders lists (not Closed or Completed)."""
        from madhav.madhav.override.production_plan import (
            get_remaining_pieces_for_new_production_plan,
            get_remaining_unreserved_stock_qty,
        )

        out = {}
        for line in lines:
            soi = frappe.db.sql(
                """select soi.parent, soi.idx, soi.item_code, soi.pieces, soi.production_plan_pieces
                from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
                where soi.name = %s and so.docstatus = 1 and so.status not in ('Closed', 'Completed')""",
                line, as_dict=True,
            )
            if not soi:
                continue
            soi = soi[0]
            out[line] = frappe._dict(
                line=line, sales_order=soi.parent, idx=soi.idx, item_code=soi.item_code,
                qty=get_remaining_unreserved_stock_qty(line),
                pieces=get_remaining_pieces_for_new_production_plan(line, soi.pieces, soi.production_plan_pieces),
            )
        return out

    def back_to_production_plan(self):
        """[(line figures, qty, pieces)] that this transfer gave back to the plan."""
        before = getattr(self, "_plan_before", None) or {}
        after = self.lines_left_to_plan(before.keys())
        out = []
        for line, old in before.items():
            new = after.get(line)
            if not new:
                continue
            qty, pieces = flt(new.qty - old.qty, 3), cint(new.pieces - old.pieces)
            # The plan lists a line by its qty; the pieces go with it.
            if qty > 0.0005:
                out.append((new, qty, max(pieces, 0)))
        return out

    def notify_back_to_production_plan(self, back=None):
        if back is None:
            back = self.back_to_production_plan()
        if not back:
            return
        rows = "".join(
            "<li>{0} line {1} ({2}): {3} MT, {4} pcs</li>".format(
                l.sales_order, l.idx, l.item_code, frappe.format(qty, {"fieldtype": "Float", "precision": 3}), pcs)
            for l, qty, pcs in back
        )
        frappe.msgprint(
            _("This rejected quantity will come back into the Production Plan, to be planned again:")
            + "<ul>" + rows + "</ul>",
            title=_("Back to Production Plan"),
            indicator="blue",
        )

    # ------------------------------------------------------------------
    # QC holds (team feedback 7, Q5)
    # ------------------------------------------------------------------

    def qc_hold_rows(self):
        return [r for r in self.transfer_item or [] if r.source_document_type == HOLD_SOURCE]

    def pending_hold_of(self, row):
        """MAD-134: the pending hold (move to QC, not reserved) a row's source
        Stock Entry is, or None (the line's own production etc.)."""
        if row.source_document_type != "Stock Entry" or not row.source_document_name:
            return None
        from madhav.madhav.utils.qc_line import get_pending_hold

        cache = getattr(self, "_pending_hold_cache", None)
        if cache is None:
            cache = self._pending_hold_cache = {}
        key = (row.source_document_name, row.batch or "")
        if key not in cache:
            cache[key] = get_pending_hold(row.source_document_name, row.batch)
        return cache[key]

    def pending_hold_rows(self):
        return [r for r in self.transfer_item or [] if self.pending_hold_of(r)]

    def validate_pending_hold_rows(self):
        """Same rules as a QC hold: at most what is still under inspection,
        from the hold's warehouse, to Finished Goods (accept) or a rejected
        warehouse (reject)."""
        from madhav.madhav.utils.qc_line import is_qc_warehouse

        self._pending_hold_cache = None  # decisions may have changed since the last look
        totals = {}
        for row in self.pending_hold_rows():
            hold = self.pending_hold_of(row)
            source_wh = row.source_warehouse or self.source_warehouse
            target_wh = row.target_warehouse or self.target_warehouse
            if source_wh != hold.warehouse or row.item_code != hold.item_code:
                frappe.throw(
                    _("Row #{0}: {1} holds {2} in {3}.").format(
                        row.idx, row.source_document_name, hold.item_code, hold.warehouse
                    )
                )
            if not target_wh or is_qc_warehouse(target_wh):
                frappe.throw(
                    _(
                        "Row #{0}: stock under inspection for {1} goes to Finished Goods to accept it, "
                        "or to a Rejected warehouse to reject it."
                    ).format(row.idx, hold.sales_order),
                    title=_("QC Decision"),
                )
            bucket = totals.setdefault(
                (row.source_document_name, row.batch or ""), {"qty": 0.0, "pieces": 0, "idx": row.idx, "hold": hold}
            )
            bucket["qty"] += flt(row.qty)
            bucket["pieces"] += cint(flt(row.pieces))
        for bucket in totals.values():
            hold = bucket["hold"]
            if bucket["qty"] > flt(hold.open_qty) + 0.0005:
                frappe.throw(
                    _("Row #{0}: only {1} of batch {2} is under inspection for {3}.").format(
                        bucket["idx"], flt(hold.open_qty, 3), hold.batch_no, hold.sales_order
                    )
                )
            if hold.open_pieces and bucket["pieces"] > hold.open_pieces:
                frappe.throw(
                    _("Row #{0}: only {1} pieces of batch {2} are under inspection for {3}.").format(
                        bucket["idx"], hold.open_pieces, hold.batch_no, hold.sales_order
                    )
                )

    def validate_qc_hold_rows(self):
        """A row whose source is a QC hold moves at most what the hold still
        holds, from the hold's warehouse, to Finished Goods (accept) or a
        rejected warehouse (reject)."""
        from madhav.madhav.utils.qc_line import get_hold, is_qc_warehouse

        totals = {}
        for row in self.qc_hold_rows():
            hold = get_hold(row.source_document_name, row.batch)
            if not hold:
                frappe.throw(
                    _("Row #{0}: {1} is not stock waiting in Quality Inspection for batch {2} any more. Fetch Details again.").format(
                        row.idx, row.source_document_name, row.batch or "-"
                    )
                )
            source_wh = row.source_warehouse or self.source_warehouse
            target_wh = row.target_warehouse or self.target_warehouse
            if source_wh != hold.warehouse or row.item_code != hold.item_code:
                frappe.throw(
                    _("Row #{0}: {1} holds {2} in {3}.").format(
                        row.idx, row.source_document_name, hold.item_code, hold.warehouse
                    )
                )
            if not target_wh or is_qc_warehouse(target_wh):
                frappe.throw(
                    _(
                        "Row #{0}: stock under inspection for {1} goes to Finished Goods to accept it, "
                        "or to a Rejected warehouse to reject it."
                    ).format(row.idx, hold.sales_order),
                    title=_("QC Decision"),
                )
            key = (row.source_document_name, row.batch)
            bucket = totals.setdefault(key, {"qty": 0.0, "pieces": 0, "idx": row.idx, "hold": hold})
            bucket["qty"] += flt(row.qty)
            bucket["pieces"] += cint(flt(row.pieces))
        for (sre, batch), bucket in totals.items():
            hold = bucket["hold"]
            if bucket["qty"] > flt(hold.open_qty) + 0.0005:
                frappe.throw(
                    _("Row #{0}: only {1} of batch {2} is under inspection for {3}.").format(
                        bucket["idx"], flt(hold.open_qty, 3), batch, hold.sales_order
                    )
                )
            open_pieces = cint(round(flt(hold.open_pieces)))
            if open_pieces and bucket["pieces"] > open_pieces:
                frappe.throw(
                    _("Row #{0}: only {1} pieces of batch {2} are under inspection for {3}.").format(
                        bucket["idx"], open_pieces, batch, hold.sales_order
                    )
                )

    def release_qc_holds(self):
        from madhav.madhav.utils.qc_line import is_rejected_warehouse, release_hold

        self._qc_records = []
        for row in self.qc_hold_rows():
            target_wh = row.target_warehouse or self.target_warehouse
            record = release_hold(row.source_document_name, row.batch, flt(row.qty, 3), cint(flt(row.pieces)))
            record.update(row=row.name, target=target_wh, accepted=0 if is_rejected_warehouse(target_wh) else 1)
            self._qc_records.append(record)
        # MAD-134: a pending hold has no reservation to release; the accepted
        # part is reserved for its line in accept_qc_holds.
        for row in self.pending_hold_rows():
            target_wh = row.target_warehouse or self.target_warehouse
            self._qc_records.append({
                "kind": "move",
                "stock_entry": row.source_document_name,
                "batch_no": row.batch,
                "qty": flt(row.qty, 3),
                "pieces": cint(flt(row.pieces)),
                "length": flt(row.length),
                "section_weight": flt(row.section_weight),
                "row": row.name,
                "target": target_wh,
                "accepted": 0 if is_rejected_warehouse(target_wh) else 1,
            })

    def accept_qc_holds(self):
        """Accepted stock is reserved again for its line in the target
        warehouse; rejected stock stays free in the rejected warehouse."""
        from madhav.madhav.utils.qc_line import accept_hold, accept_pending_hold, get_pending_hold

        records = getattr(self, "_qc_records", None) or []
        if not records:
            return
        for record in records:
            if not record["accepted"]:
                continue
            if record.get("kind") == "move":
                record["accepted_sre"] = accept_pending_hold(
                    get_pending_hold(record["stock_entry"], record["batch_no"]), record["qty"], record["pieces"],
                    record["length"], record["section_weight"], record["target"],
                )
            else:
                record["accepted_sre"] = accept_hold(record["sre"], record, record["target"])
        frappe.get_doc(
            {
                "doctype": "Comment",
                "comment_type": "Info",
                "reference_doctype": self.doctype,
                "reference_name": self.name,
                "content": QC_DECISION_PREFIX + json.dumps(records),
            }
        ).insert(ignore_permissions=True)

    def get_qc_decisions(self):
        content = frappe.db.get_value(
            "Comment",
            {
                "reference_doctype": self.doctype, "reference_name": self.name,
                "content": ["like", QC_DECISION_PREFIX + "%"],
            },
            "content",
        )
        return json.loads(content[len(QC_DECISION_PREFIX):]) if content else []

    def cancel_accepted_reservations(self, records):
        for record in records:
            name = record.get("accepted_sre")
            if not name or not frappe.db.exists("Stock Reservation Entry", name):
                continue
            sre = frappe.get_doc("Stock Reservation Entry", name)
            if sre.docstatus != 1:
                continue
            if flt(sre.delivered_qty) > 0.0005:
                frappe.throw(
                    _(
                        "Stock this transfer accepted has already been delivered against {0} (reservation {1}). "
                        "Cancel the Delivery Note first."
                    ).format(sre.voucher_no, sre.name),
                    title=_("Cancel Rollback Failed"),
                )
            sre.flags.ignore_permissions = True
            sre.flags.ignore_links = True
            sre.cancel()

    def restore_qc_holds(self, records):
        from madhav.madhav.utils.qc_line import restore_hold

        for record in records:
            if record.get("kind") == "move":
                continue  # MAD-134: the stock is back in QC; the hold reopens by itself
            restore_hold(record)


    def validate_transfer_item_limits(self):
        self.validate_qc_hold_rows()
        self.validate_pending_hold_rows()
        for item in self.transfer_item:
            if not item.batch or item.source_document_type == HOLD_SOURCE or self.pending_hold_of(item):
                continue

            warehouse = item.source_warehouse or self.source_warehouse
            live_qty = get_live_batch_qty(item.item_code, warehouse, item.batch)
            live_pieces = get_live_batch_pieces(item.item_code, warehouse, item.batch)
            # Reserved stock never moves by Stock Transfer, not even for the
            # batch's own order line (team feedback 3, 21 Nov 2026).
            reserved = get_reserved_batch_map(warehouse, [item.batch]).get(item.batch) or {}
            batch_qty, batch_pieces = free_batch_limits(live_qty, live_pieces, reserved)
            item_pieces = flt(item.pieces)
            item_qty = flt(item.qty)
            reserved_note = ""
            if flt(reserved.get("qty")) > 0:
                reserved_note = _(
                    " {0} of it is reserved for a Sales Order; unreserve it on the Sales Order first to move it."
                ).format(flt(reserved.get("qty"), 3))

            if batch_pieces is not None and item_pieces > batch_pieces:
                frappe.throw(
                    f"Row #{item.idx}: Pieces {item_pieces} cannot exceed available Batch Pieces "
                    f"{batch_pieces} for Batch {item.batch}.{reserved_note}"
                )

            if flt(item_qty, 3) > batch_qty:
                frappe.throw(
                    f"Row #{item.idx}: Qty {item_qty} cannot exceed available Batch Qty "
                    f"{batch_qty} for Batch {item.batch}.{reserved_note}"
                )

    def create_stock_entry(self):
        if not self.transfer_item:
            frappe.throw(
                "No items in the Transfer Item table. Please fetch details before submitting."
            )

        se = frappe.new_doc("Stock Entry")
        se.stock_entry_type = "Material Transfer"
        if se.meta.has_field("stock_transfer"):
            se.stock_transfer = self.name
        se.set_posting_time = 1
        se.posting_date = self.posting_date
        se.company = self.company
        se.from_warehouse = self.source_warehouse
        se.to_warehouse = self.target_warehouse

        if self.sales_order:
            se.sales_order_no = self.sales_order

        for item in self.transfer_item:
            se.append(
                "items",
                {
                    "item_code": item.item_code,
                    "qty": item.qty,
                    "s_warehouse": item.source_warehouse or self.source_warehouse,
                    "t_warehouse": item.target_warehouse or self.target_warehouse,
                    "batch_no": item.batch,
                    "use_serial_batch_fields": 1,
                    "pieces": item.pieces,
                    "average_length": item.length,
                    "section_weight": item.section_weight,
                    "cost_center": self.cost_center,
                    "branch": self.branch,
                },
            )

        se.insert(ignore_permissions=True)
        se.submit()

        # Set on the in-memory doc so submit save persists the link.
        # db.set_value alone was wiped when Stock Transfer finished submitting.
        self.stock_entry = se.name
        frappe.db.set_value(
            "Stock Transfer", self.name, "stock_entry", se.name, update_modified=False
        )

        frappe.msgprint(
            f"Stock Entry <b><a href='/app/stock-entry/{se.name}'>{se.name}</a></b> created successfully.",
            alert=True,
        )

        return se
    def create_fg_stock_reservation(
        self,
        item_code,
        warehouse,
        qty,
        so_qty,
        name,
        stock_uom,
        work_order,
        sales_order=None,
        sales_order_item=None,
        batch_no=None,
        quality_required=False,
        from_voucher_type=None,
        from_voucher_no=None,
        from_voucher_detail_no=None,
        pieces=None,
        length=None,
        section_weight=None,
    ):
        if not sales_order:
            return
        from madhav.madhav.utils.close_sales_order import skip_reservation_for_closed_order

        if skip_reservation_for_closed_order(sales_order, item_code):
            return
        if quality_required:
            # Normal flow (goods wait for QC), not an error: log file only.
            frappe.logger("madhav.reservation").info(
                f"Skipping stock reservation for {item_code} in WO {work_order} "
                f"linked to SO {sales_order} because quality inspection is required."
            )
            return

        so_items = frappe.get_all(
            "Sales Order Item",
            filters={
                "parent": sales_order,
                "item_code": item_code,
                "name": sales_order_item,
                "docstatus": 1,
            },
            fields=["name", "qty", "stock_reserved_qty", "warehouse"],
        )
        so_warehouse = frappe.db.get_value(
            "Sales Order Item",
            {
                "parent": sales_order,
                "item_code": item_code,
                "name": sales_order_item,
            },
            "warehouse",
        )
        # Point 4: auto-reserve only when Target Warehouse = SO item warehouse.
        if so_warehouse != warehouse:
            return
        if not so_items:
            frappe.throw(f"❌ SO Item not found for {item_code} in {sales_order}")

        item = so_items[0]
        so_detail = item.name

        from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
            get_auto_reserve_available_qty,
            floor_qty,
        )

        # No length check here (team, 1 Dec 2026, answers 4.6 and Observation 9:
        # "Batch to batch and party to party transfer: we can reserve any length
        # size"; "No length restriction on reservations"). Finish Work Order keeps
        # its ±2 m check.

        # Client-confirmed: Max Reserved = Total SO Qty + Over Reservation
        # Allowance % from Stock Settings (e.g. 20% → up to 120% of SO total).
        over_pct = flt(
            frappe.db.get_single_value("Stock Settings", "over_reservation_allowance") or 0
        )
        available_qty_to_reserve = get_auto_reserve_available_qty(sales_order)

        if available_qty_to_reserve <= 0:
            frappe.msgprint(
                _(
                    "Stock reservation skipped for {0}: Sales Order {1} has no "
                    "remaining quantity within the Over Reservation Allowance "
                    "(Stock Settings allowance: {2}%). "
                    "Max reserved = Total SO Qty + allowance %."
                ).format(
                    frappe.bold(item_code),
                    frappe.bold(sales_order),
                    frappe.bold(over_pct),
                ),
                title=_("Reservation Skipped"),
                indicator="orange",
                alert=True,
            )
            return

        # Always reserve transferred tonne qty (not pcs×length×item weight).
        requested_qty = flt(qty)
        reserve_qty = floor_qty(min(requested_qty, available_qty_to_reserve), 3)
        if reserve_qty <= 0:
            return

        has_batch_no = frappe.get_cached_value("Item", item_code, "has_batch_no")

        # ERPNext requires a non-zero `available_qty` ("Available Qty to
        # Reserve") and means warehouse stock that can still be reserved.
        # Deriving it from the SO line's leftover qty made it 0 as soon as an
        # earlier transfer reserved the whole line, so a later transfer was
        # rejected with "Available Qty to Reserve is required" even though the
        # over-reservation allowance still permitted the reservation.
        # Warehouse level (no batch) matches ERPNext and stays correct for
        # bundle-tracked batches, where batch-level lookups read 0.
        physical_available_qty = flt(get_available_qty_to_reserve(item_code, warehouse))
        if physical_available_qty <= 0:
            return

        reserve_qty = floor_qty(min(reserve_qty, physical_available_qty), 3)
        if reserve_qty <= 0:
            return

        if reserve_qty + 0.0005 < requested_qty:
            frappe.msgprint(
                _(
                    "Stock reservation for {0} capped at {1} (requested {2}) on "
                    "Sales Order {3}. Remaining room under Over Reservation "
                    "Allowance ({4}% in Stock Settings) was only {1}."
                ).format(
                    frappe.bold(item_code),
                    frappe.bold(reserve_qty),
                    frappe.bold(requested_qty),
                    frappe.bold(sales_order),
                    frappe.bold(over_pct),
                ),
                title=_("Partial Reservation"),
                indicator="orange",
                alert=True,
            )

        sre = frappe.new_doc("Stock Reservation Entry")

        sre.item_code = item_code
        sre.warehouse = warehouse
        sre.company = self.company
        sre.stock_uom = stock_uom

        sre.voucher_type = "Sales Order"
        sre.voucher_no = sales_order
        sre.voucher_detail_no = so_detail
        sre.from_voucher_type = from_voucher_type
        sre.from_voucher_no = from_voucher_no
        sre.from_voucher_detail_no = from_voucher_detail_no
        sre.reserved_qty = reserve_qty
        sre.voucher_qty = flt(so_qty, 3)
        sre.available_qty = flt(physical_available_qty, 3)

        if batch_no and has_batch_no and reserve_qty > 0:
            sre.has_batch_no = 1
            sre.has_serial_no = 0
            sre.reservation_based_on = "Serial and Batch"
            sre.use_serial_batch_fields = 1

            # Prefer Stock Transfer row dimensions (what was actually moved).
            # Never overwrite from SO line or Item.weight_per_meter — that used
            # to store pcs×length×kg/m/1000 into section_weight (~0.788) and
            # show wrong Pcs/Length on the SRE.
            batch_vals = frappe.db.get_value(
                "Batch",
                batch_no,
                ["pieces", "average_length", "section_weight"],
                as_dict=True,
            ) or frappe._dict()

            entry_pieces, entry_length, entry_section_weight = resolve_sre_sb_dimensions(
                qty=reserve_qty,
                pieces=pieces,
                length=length,
                section_weight=section_weight,
                batch_vals=batch_vals,
            )

            sre.append(
                "sb_entries",
                {
                    "batch_no": batch_no,
                    "qty": reserve_qty,
                    "warehouse": warehouse,
                    "pieces": entry_pieces,
                    "length": entry_length,
                    "section_weight": entry_section_weight,
                },
            )

            # Keep explicitly selected batch (do not length-window re-pick)
            sre.auto_reserve_serial_and_batch = lambda *args, **kwargs: None
        else:
            sre.reservation_based_on = "Qty"

        sre.flags.ignore_permissions = True
        sre.insert()
        sre.submit()


@frappe.whitelist()
def get_batch_stock(
	source_warehouse=None,
	from_date=None,
	to_date=None,
	item_name=None,
	target_warehouse=None,
):
	"""Batches still physically in ``source_warehouse`` for Fetch Details.

	Qty is always the **live SLE balance** for that batch in the warehouse.
	That way a partial Stock Transfer leaves the remainder visible on the
	next Fetch Details — the old SABB ``SUM(qty - delivered_qty)`` path
	could drop remainders when date filters excluded the inward bundle or
	when bundle rows did not net cleanly after an outward Material Transfer.

	``from_date`` / ``to_date`` only restrict *which batches* appear (those
	with an inward posting in range). They never change how remaining qty
	is calculated.

	``target_warehouse`` is accepted for client compatibility; unused.
	"""
	if not source_warehouse:
		return []

	conditions = [
		"sle.warehouse = %(source_warehouse)s",
		"sle.is_cancelled = 0",
		"IFNULL(sle.serial_and_batch_bundle, '') != ''",
		"IFNULL(sbe.batch_no, '') != ''",
	]
	params = {"source_warehouse": source_warehouse}

	if item_name:
		conditions.append("i.item_name LIKE %(item_name)s")
		params["item_name"] = f"%{item_name}%"

	# Optional: only batches that received stock in this warehouse in range.
	# Remaining qty is still full live balance (includes older inwards).
	date_batch_filter = ""
	if from_date and to_date:
		date_batch_filter = """
			AND sbe.batch_no IN (
				SELECT sbe_d.batch_no
				FROM `tabStock Ledger Entry` sle_d
				INNER JOIN `tabSerial and Batch Entry` sbe_d
					ON sbe_d.parent = sle_d.serial_and_batch_bundle
				WHERE sle_d.warehouse = %(source_warehouse)s
				  AND sle_d.is_cancelled = 0
				  AND sle_d.actual_qty > 0
				  AND sle_d.posting_date BETWEEN %(from_date)s AND %(to_date)s
				  AND IFNULL(sbe_d.batch_no, '') != ''
			)
		"""
		params["from_date"] = from_date
		params["to_date"] = to_date

	where_clause = " AND ".join(conditions)

	data = frappe.db.sql(
		f"""
		SELECT
			sbe.batch_no,
			MAX(sle.item_code) AS item_code,
			MAX(i.item_name) AS item_name,

			SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)) AS qty,

			IFNULL(MAX(p.pieces), 0) AS pieces,

			MAX(b.average_length) AS average_length,
			MAX(b.section_weight) AS section_weight,
			MAX(b.reference_doctype) AS reference_doctype,
			MAX(b.reference_name) AS reference_name

		FROM `tabStock Ledger Entry` sle

		INNER JOIN `tabSerial and Batch Entry` sbe
			ON sbe.parent = sle.serial_and_batch_bundle

		LEFT JOIN `tabBatch` b
			ON b.name = sbe.batch_no

		LEFT JOIN `tabItem` i
			ON i.name = sle.item_code

		LEFT JOIN (
			SELECT
				pb.batch_no,
				pb.warehouse,
				SUM(pb.actual_qty) AS pieces
			FROM (
				SELECT
					COALESCE(
						NULLIF(psle.batch_no, ''),
						(
							SELECT MIN(sbe2.batch_no)
							FROM `tabSerial and Batch Entry` sbe2
							WHERE sbe2.parent = psle.serial_and_batch_bundle
							  AND IFNULL(sbe2.batch_no, '') != ''
							HAVING COUNT(DISTINCT sbe2.batch_no) = 1
						)
					) AS batch_no,
					psle.warehouse,
					psle.actual_qty
				FROM `tabPiece Stock Ledger Entry` psle
				WHERE IFNULL(psle.is_cancelled, 0) = 0
			) pb
			WHERE pb.batch_no IS NOT NULL
			GROUP BY
				pb.batch_no,
				pb.warehouse
		) p
			ON p.batch_no = sbe.batch_no
			AND p.warehouse = sle.warehouse

		WHERE
			{where_clause}
			{date_batch_filter}

		GROUP BY
			sbe.batch_no

		HAVING
			SUM(SIGN(sle.actual_qty) * ABS(sbe.qty)) > 0.0001

		ORDER BY
			MIN(sle.posting_date) ASC
		""",
		params,
		as_dict=1,
	)
	data = _exclude_reserved_stock(data, source_warehouse)
	_fill_missing_batch_dimensions(data)
	# Stock held in Quality Inspection for an order line (team feedback 7,
	# Q5): one row per hold; its source is the hold, so the transfer knows the
	# order line to accept it for.
	from madhav.madhav.utils.qc_line import get_hold_rows, get_pending_hold_rows

	data += get_hold_rows(source_warehouse, item_name=item_name, from_date=from_date, to_date=to_date)
	# MAD-134: held in QC for an order line, not reserved; its source is the
	# move to QC, which names the line.
	data += get_pending_hold_rows(source_warehouse, item_name=item_name, from_date=from_date, to_date=to_date)
	return data


def _exclude_reserved_stock(rows, warehouse):
	"""Leave out reserved stock: only free stock is offered.

	Round 3 (14 Nov 2026) still listed stock reserved for the batch's own
	order line and moved its reservation along. The team asked for reserved
	stock not to be fetched at all (feedback 3, 21 Nov 2026): a transfer of
	own-line stock out of Finished Goods left the reservation split over two
	warehouses, and the Delivery Note then failed.
	"""
	reserved_map = get_reserved_batch_map(warehouse, [r.get("batch_no") for r in rows or []])
	out = []
	for row in rows or []:
		reserved = reserved_map.get(row.get("batch_no"))
		if reserved:
			live_pieces = flt(row.get("pieces")) if flt(row.get("pieces")) > 0 else None
			free_qty, free_pieces = free_batch_limits(row.get("qty"), live_pieces, reserved)
			if free_qty <= 0.0001:
				continue
			row["reserved_qty"] = flt(reserved.get("qty"), 3)
			row["qty"] = free_qty
			if free_pieces is not None:
				row["pieces"] = free_pieces
		out.append(row)
	return out


@frappe.whitelist()
def get_transfer_batch_limits(item_code, warehouse, batch_no, source_document_type=None, source_document_name=None):
	"""Live qty/pieces in warehouse for Stock Transfer row validation.

	Batch.batch_qty / Batch.pieces are receipt-size totals and stay wrong
	after a partial Material Transfer — do not use them as transfer caps.
	Reserved stock is not free, whichever order line holds it. A row whose
	source is a QC hold may move what the hold still holds.
	"""
	if source_document_type == HOLD_SOURCE and source_document_name:
		from madhav.madhav.utils.qc_line import get_hold

		hold = get_hold(source_document_name, batch_no)
		if not hold or hold.warehouse != warehouse:
			return {"qty": 0, "pieces": 0, "reserved_qty": 0}
		return {"qty": flt(hold.open_qty, 3), "pieces": cint(round(flt(hold.open_pieces))), "reserved_qty": 0}
	if source_document_type == "Stock Entry" and source_document_name:
		from madhav.madhav.utils.qc_line import get_pending_hold

		hold = get_pending_hold(source_document_name, batch_no)
		if hold:
			if hold.warehouse != warehouse:
				return {"qty": 0, "pieces": 0, "reserved_qty": 0}
			return {"qty": flt(hold.open_qty, 3), "pieces": cint(hold.open_pieces), "reserved_qty": 0}
	reserved = get_reserved_batch_map(warehouse, [batch_no]).get(batch_no) or {}
	qty, pieces = free_batch_limits(
		get_live_batch_qty(item_code, warehouse, batch_no),
		get_live_batch_pieces(item_code, warehouse, batch_no),
		reserved,
	)
	return {"qty": qty, "pieces": pieces, "reserved_qty": flt(reserved.get("qty"), 3)}


def _fill_missing_batch_dimensions(rows):
	"""When Batch.average_length / section_weight were never stamped (common
	on FWO Manufacture batches), recover from the creating Stock Entry Detail
	so Stock Transfer Fetch Details still shows Length / Section Weight.
	Does not overwrite non-zero Batch values.
	"""
	missing = [
		r
		for r in (rows or [])
		if r.get("batch_no")
		and (not flt(r.get("average_length")) or not flt(r.get("section_weight")))
	]
	if not missing:
		return

	batch_nos = [r.batch_no for r in missing]
	placeholders = ", ".join(["%s"] * len(batch_nos))
	sed_rows = frappe.db.sql(
		f"""
		SELECT batch_no, average_length, section_weight, creation
		FROM `tabStock Entry Detail`
		WHERE batch_no IN ({placeholders})
		  AND (
			IFNULL(average_length, 0) > 0
			OR IFNULL(section_weight, 0) > 0
		  )
		ORDER BY creation DESC
		""",
		tuple(batch_nos),
		as_dict=1,
	)
	# First (latest) non-zero wins per batch.
	by_batch = {}
	for sed in sed_rows:
		cur = by_batch.setdefault(
			sed.batch_no, {"average_length": 0, "section_weight": 0}
		)
		if not cur["average_length"] and flt(sed.average_length):
			cur["average_length"] = flt(sed.average_length)
		if not cur["section_weight"] and flt(sed.section_weight):
			cur["section_weight"] = flt(sed.section_weight)

	for row in missing:
		dims = by_batch.get(row.batch_no) or {}
		if not flt(row.get("average_length")) and dims.get("average_length"):
			row.average_length = dims["average_length"]
		if not flt(row.get("section_weight")) and dims.get("section_weight"):
			row.section_weight = dims["section_weight"]
		# Heal Batch master only when blank — never overwrite existing Length /
		# Section Weight (keeps old correctly-stamped batches unchanged).
		cur = frappe.db.get_value(
			"Batch", row.batch_no, ["average_length", "section_weight"], as_dict=True
		) or {}
		updates = {}
		if dims.get("average_length") and not flt(cur.get("average_length")):
			updates["average_length"] = dims["average_length"]
		if dims.get("section_weight") and not flt(cur.get("section_weight")):
			updates["section_weight"] = dims["section_weight"]
		if updates:
			frappe.db.set_value("Batch", row.batch_no, updates, update_modified=False)
