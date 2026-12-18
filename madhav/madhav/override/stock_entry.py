import frappe
from frappe import _, bold
from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry as _StockEntry
from frappe.utils import (
	cint,
	comma_or,
	cstr,
	flt,
	format_time,
	formatdate,
	get_link_to_form,
	getdate,
	nowdate,
)
class CustomStockEntry(_StockEntry):
    def validate(self):
        # FWO Manufacture SE only: drop stray zero-qty rows before core
        # validate_qty_is_not_zero (P4: "Quantity for Item RMxxxx cannot be zero").
        # Normal Manufacture / Transfer / Issue SE paths are unchanged.
        if self.flags.get("madhav_fwo_manufacture"):
            from madhav.madhav.doctype.finish_work_order.finish_work_order import (
                _sanitize_fwo_manufacture_stock_entry,
            )
            self._reapply_fwo_row_qty(stage="before core validate")
            _sanitize_fwo_manufacture_stock_entry(self, self.work_order or self.name)

        self._fill_rows_from_header()
        # from_bom=0 only: core clears fg_completed_qty during validate.
        self._restore_fg_completed_qty_for_manual_manufacture()
        super().validate()
        self._restore_fg_completed_qty_for_manual_manufacture()

        if self.flags.get("madhav_fwo_manufacture") and self._reapply_fwo_row_qty(
            stage="after core validate"
        ):
            # Keep derived values in step with the restored quantities.
            self.set_transfer_qty()
            self.calculate_rate_and_amount()

    def _fill_rows_from_header(self):
        """MAD-234 (team feedback 18, 18 Dec): a row left without cost centre or branch takes the
        header's, and a row's Stock UOM is its item's (a row added by a script got the system
        default "Nos"); an empty UOM is the Stock UOM."""
        for d in self.get("items") or []:
            if not d.get("cost_center") and self.get("cost_center"):
                d.cost_center = self.cost_center
            if d.meta.has_field("branch") and not d.get("branch") and self.get("branch"):
                d.branch = self.branch
            if not d.get("item_code"):
                continue
            stock_uom = frappe.get_cached_value("Item", d.item_code, "stock_uom")
            if stock_uom and d.get("stock_uom") != stock_uom:
                if not d.get("uom") or d.get("uom") == d.get("stock_uom"):
                    d.uom = stock_uom
                    d.conversion_factor = 1
                d.stock_uom = stock_uom
            elif stock_uom and not d.get("uom"):
                d.uom = stock_uom
                d.conversion_factor = 1

    def _reapply_fwo_row_qty(self, stage):
        """Put back the consume / scrap / FG quantities Finish Work Order built.

        Returns True when any row had been changed. Matches rows by position and
        item code; if the row layout no longer matches, nothing is touched.
        """
        intended = self.flags.get("madhav_fwo_row_qty")
        rows = self.get("items") or []
        if not intended or len(intended) != len(rows):
            return False
        if any(r.item_code != item for r, (item, _qty) in zip(rows, intended)):
            return False

        changed = []
        for r, (item, qty) in zip(rows, intended):
            if qty > 0 and abs(flt(r.qty) - qty) > 1e-9:
                changed.append({"item_code": item, "was": flt(r.qty), "restored": qty})
                r.qty = qty

        if changed:
            frappe.log_error(
                title="FWO Stock Entry qty restored",
                message=frappe.as_json(
                    {"work_order": self.work_order, "stage": stage, "rows": changed},
                    indent=2,
                ),
            )
        return bool(changed)

    def set_basic_rate(self, reset_outgoing_rate=True, raise_error_if_no_rate=True):
        super().set_basic_rate(reset_outgoing_rate, raise_error_if_no_rate)
        if self.purpose == "Disassemble" and self.get("source_stock_entry"):
            # MAD-208 roll back of a Finish Work Order row: balanced, no profit and loss.
            from madhav.madhav.doctype.finish_work_order.roll_back import set_roll_back_rates

            set_roll_back_rates(self)

    def get_sle_for_source_warehouse(self, sl_entries, finished_item_row):
        start = len(sl_entries)
        super().get_sle_for_source_warehouse(sl_entries, finished_item_row)
        if self.purpose == "Disassemble" and self.get("source_stock_entry"):
            # MAD-208 roll back: scrap goes out at its production's rate (team feedback 18).
            from madhav.madhav.doctype.finish_work_order.roll_back import set_roll_back_outgoing_rates

            set_roll_back_outgoing_rates(self, sl_entries[start:])

    def validate_finished_goods(self):
        # FWO posts mill Calculated Qty, which can exceed planned WO qty.
        # Expand the Work Order first so core "allowed quantity" matches.
        if (
            self.flags.get("madhav_fwo_manufacture")
            and self.purpose == "Manufacture"
            and self.work_order
        ):
            from madhav.madhav.doctype.finish_work_order.finish_work_order import (
                ensure_work_order_covers_fg,
            )

            ensure_work_order_covers_fg(self.work_order, self.fg_completed_qty)
        super().validate_finished_goods()

    def _restore_fg_completed_qty_for_manual_manufacture(self):
        if self.purpose != "Manufacture" or cint(self.from_bom):
            return
        fg_qty = sum(
            flt(d.qty) for d in (self.get("items") or []) if cint(d.is_finished_item)
        )
        if fg_qty:
            self.fg_completed_qty = fg_qty

    def validate_work_order(self):
        if self.purpose in (
            "Manufacture",
            "Material Transfer for Manufacture",
            "Material Consumption for Manufacture",
            "Disassemble",
        ):
            # check if work order is entered

            if (
                self.purpose == "Material Consumption for Manufacture"
            ) and self.work_order:
                if not self.fg_completed_qty:
                    frappe.throw(_("For Quantity (Manufactured Qty) is mandatory Custom"))
                self.check_if_operations_completed()
                self.check_duplicate_entry_for_work_order()
        elif self.purpose not in ["Material Transfer","Manufacture"]:
            self.work_order = None
            
    def validate_component_and_quantities(self):
        if self.purpose not in ["Manufacture", "Material Transfer for Manufacture"]:
            return

        if not frappe.db.get_single_value("Manufacturing Settings", "validate_components_quantities_per_bom"):
            return

        if not self.fg_completed_qty:
            return

        raw_materials = self.get_bom_raw_materials(self.fg_completed_qty)

        precision = frappe.get_precision("Stock Entry Detail", "qty")
        for item_code, details in raw_materials.items():
            if matched_item := self.get_matched_items(item_code):
                if flt(details.get("qty"), precision) != flt(matched_item.qty, precision):
                    frappe.throw(
                        _("For the item {0}, the quantity should be {1} according to the BOM {2}.").format(
                            frappe.bold(item_code),
                            flt(details.get("qty")),
                            get_link_to_form("BOM", self.bom_no),
                        ),
                        title=_("Incorrect Component Quantity"),
                    )
            else:
                frappe.throw(
                    _("According to the BOM {0}, the Item '{1}' is missing in the stock entry.").format(
                        get_link_to_form("BOM", self.bom_no), frappe.bold(item_code)
                    ),
                    title=_("Missing Item"),
                )
