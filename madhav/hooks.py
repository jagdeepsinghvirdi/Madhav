app_name = "madhav"
app_title = "Madhav"
app_publisher = "Finbyz pvt. ltd."
app_description = "App for Madhav Group"
app_email = "info@finbyz.tech"
app_license = "gpl-3.0"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "madhav",
# 		"logo": "/assets/madhav/logo.png",
# 		"title": "Madhav",
# 		"route": "/madhav",
# 		"has_permission": "madhav.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/madhav/css/madhav.css"
# app_include_js = "/assets/madhav/js/madhav.js"

# include js, css files in header of web template
# web_include_css = "/assets/madhav/css/madhav.css"
# web_include_js = "/assets/madhav/js/madhav.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "madhav/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
doctype_js = {
    "Stock Entry": "public/js/stock_entry.js",
    "BOM": "public/js/bom.js",
    "Sales Order": "public/js/sales_order.js",
    "Sales Invoice": "public/js/sales_invoice.js",
    "Work Order": "public/js/work_order.js",
    "Production Plan": "public/js/production_plan.js",
    "Material Request": ["public/js/row_picker.js", "public/js/material_request.js"],
    "Quality Inspection": "public/js/quality_inspection.js",
    "Delivery Note": "public/js/delivery_note.js",
    "Purchase Order": "public/js/purchase_order.js",
    # MAD-244: raw-material check (Verify button) on both
    "Purchase Invoice": ["public/js/purchase_invoice.js", "public/js/rm_verification.js"],
    "Journal Entry": "public/js/journal_entry.js",
    "Purchase Receipt": ["public/js/row_picker.js", "public/js/purchase_receipt.js", "public/js/rm_verification.js"],
    "Stock Reservation Entry": "public/js/stock_reservation_entry.js",
    "Payment Entry": "public/js/payment_entry.js",
    # Team item 8 (16 Dec 2026): Status > Hold / Close / Re-open
    "Blanket Order": "public/js/blanket_order.js",
    # MAD-244 (team, 21 Dec): Inspection Required before Purchase is with the admin
    "Item": "public/js/item.js",
}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
doctype_list_js = {
    "Work Order" : "public/js_list/work_order_list.js",
    "Blanket Order": "public/js_list/blanket_order_list.js",
    # "Purchase Order" : "public/js/purchase_order_list.js"
}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

auto_cancel_exempted_doctypes = [
	"Work Order",
]
# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "madhav/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "madhav.utils.jinja_methods",
# 	"filters": "madhav.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "madhav.install.before_install"
# after_install = "madhav.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "madhav.uninstall.before_uninstall"
# after_uninstall = "madhav.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "madhav.utils.before_app_install"
# after_app_install = "madhav.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "madhav.utils.before_app_uninstall"
# after_app_uninstall = "madhav.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "madhav.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

override_doctype_class = {
    "BOM":"madhav.madhav.override.bom.BOM",
    "Production Plan":"madhav.madhav.override.production_plan.CustomProductionPlan",
    "Purchase Receipt": "madhav.madhav.override.purchase_receipt.PurchaseReceipt",
    "Stock Entry": "madhav.madhav.override.stock_entry.CustomStockEntry",
    "Blanket Order": "madhav.madhav.override.blanket_order.BlanketOrder",
    "Stock Reconciliation" : "madhav.madhav.override.stock_reconciliation.StockReconciliation",
    "Work Order": "madhav.madhav.override.work_order.WorkOrder",
    "Stock Reservation Entry": "madhav.madhav.override.stock_reservation_entry.StockReservationEntry",
    # "Purchase Receipt": "madhav.madhav.override.purchase_rPurchaseReceipteceipt.",
}

# Document Events
# ---------------
# Hook on document methods and events 

doc_events = {
    "Stock Reconciliation": {
        "before_submit": "madhav.doc_events.stock_reconciliation.on_submit",
        # Separate module so no_reload workers can import after_submit fresh.
        "on_submit": "madhav.doc_events.stock_reconciliation_hooks.after_submit",
        "validate": "madhav.doc_events.stock_reconciliation.validate",
    },

    "Serial and Batch Bundle":{
        "before_cancel":"madhav.doc_events.serial_and_batch_bundle.before_cancel"
        },
    "BOM": {
        "on_submit": "madhav.doc_events.bom.mark_item_as_manufacture",
    },
	"Stock Ledger Entry": {
        "on_submit": "madhav.doc_events.stock_ledger_entry.create_piece_stock_ledger_entry",
	},
    "Stock Entry":{
        "before_validate": [
            "madhav.doc_events.stock_entry.auto_calculation",
            # MAD-050: Material Issue from For Mill fills free batches, oldest first
            "madhav.madhav.utils.material_issue_batches.fill_material_issue_batches",
            # MAD-228: addresses of the places of business for the challan / e-Waybill
            "madhav.madhav.utils.own_transfer.set_transfer_addresses",
        ],
        "on_submit": [
            "madhav.doc_events.stock_entry.after_submit",
            # MAD-228: reserved stock stays reserved in the target warehouse
            "madhav.madhav.utils.own_transfer.reserve_moved_stock",
            # MAD-234: the Repack's new batch is reserved for the order line chosen
            "madhav.madhav.utils.repack_reserve.reserve_repack_rows",
            # MAD-208: a Finish Work Order roll back takes the row off its Work Order
            "madhav.madhav.doctype.finish_work_order.roll_back.after_roll_back_submit",
        ],
        "before_submit": [
            "madhav.doc_events.stock_entry.validation_section_weight",
            # Repack "Unreserve and use" (round 4)
            "madhav.madhav.utils.repack_batches.release_reservations_for_repack",
            # ...then a Repack may only take free stock (team feedback 3)
            "madhav.madhav.utils.repack_batches.validate_repack_reserved_stock",
            # MAD-134: stock held in QC for an order line leaves QC only by Stock Transfer
            "madhav.madhav.utils.qc_line.validate_held_stock_not_taken",
            # MAD-219: plates between Unit 3 and Unit 2 move by Material Transfer, not Receipt
            "madhav.doc_events.unit_receipt_guard.refuse_unit_material_receipt",
            # MAD-228: a Material Transfer stays within one GSTIN (Finance Head may go ahead);
            # then the reservations of what it moves leave the source warehouse
            "madhav.madhav.utils.own_transfer.refuse_cross_gstin_transfer",
            "madhav.madhav.utils.own_transfer.release_reservations_for_transfer",
            # MAD-208: a Finish Work Order's production is taken back only by Roll back rows
            "madhav.madhav.doctype.finish_work_order.roll_back.refuse_manual_disassembly",
        ],
        "validate": [
            "madhav.doc_events.stock_entry.validate",
            # MAD-234: a Repack's finished row may be reserved for an order line
            "madhav.madhav.utils.repack_reserve.validate_repack_reservations",
        ],
        "before_cancel": [
            "madhav.doc_events.stock_entry.cancel_linked_psles",
            "madhav.madhav.utils.own_transfer.take_back_moved_reservations",  # MAD-228
            # MAD-234: the Repack's reservations go before its stock does
            "madhav.madhav.utils.repack_reserve.release_repack_reservations",
            # MAD-208: a roll back is cancelled only while its raw material is still there
            "madhav.madhav.doctype.finish_work_order.roll_back.before_roll_back_cancel",
        ],
        "on_cancel": [
            "madhav.doc_events.stock_entry.on_cancel",
            "madhav.madhav.utils.repack_batches.restore_reservations_after_repack_cancel",
            "madhav.madhav.utils.own_transfer.restore_reservations_after_transfer_cancel",  # MAD-228
            # MAD-208: cancelling a roll back puts the reservations and Work Order back
            "madhav.madhav.doctype.finish_work_order.roll_back.after_roll_back_cancel",
        ],
    },
    "Purchase Invoice": {
    # MAD-229: from an own unit, from the start date: an internal transfer, not a purchase.
    "before_validate": "madhav.madhav.utils.own_units.set_internal_transfer",
    "before_save": [
        # "madhav.doc_events.purchase_invoice.validate_limit_on_saved_before_submit",
        # "madhav.madhav.override.purchase_invoice.before_save",
        "madhav.doc_events.purchase_invoice.validate_pr_rejected_qty_has_return",
    ],
    # MAD-244: raw-material rows checked (Verify) before Submit, also a workflow Approve
    "validate": [
        "madhav.madhav.utils.rm_verification.validate",
        # MAD-244 (team, 22 Dec): direct invoice = Update Stock on; value credit / debit note = off
        "madhav.madhav.utils.update_stock_rule.validate",
    ],
    "before_submit": "madhav.madhav.utils.rm_verification.before_submit",
    "on_submit": "madhav.doc_events.purchase_invoice.on_submit",
},
    "Purchase Receipt": {
        "before_insert":"madhav.doc_events.purchase_receipt.before_insert",
        "before_save": [
            "madhav.doc_events.purchase_receipt.set_actual_rate_per_kg",
            # "madhav.doc_events.purchase_receipt.round_off_stock_qty",
            "madhav.doc_events.purchase_receipt.validate_limit_on_save",
        ],  
        "before_validate": [
            # MAD-229: from an own unit, from the start date: an internal transfer, not a purchase.
            "madhav.madhav.utils.own_units.set_internal_transfer",
            "madhav.doc_events.purchase_receipt.auto_calculation",
            # Team feedback 23: section weight from the item
            "madhav.doc_events.purchase_receipt.set_section_weight",
            "madhav.doc_events.purchase_receipt.prevent_edit_after_quality_inspection",
            # MAD-247: rate of a row against a Blanket Order = ingot rate + processing charge
            "madhav.madhav.utils.blanket_receipt.set_rates",
            ],
        "validate":[ "madhav.doc_events.purchase_receipt.create_qi","madhav.doc_events.purchase_receipt.validate",
            # MAD-244: raw-material check needed / cleared when the rows change
            "madhav.madhav.utils.rm_verification.validate",
            # MAD-256: rows from a Material Request for an order line: QC line to Quality
            # Inspection, other lines to the line's warehouse, extra rows to For Mill (EXTRA)
            "madhav.madhav.utils.mr_receipt.route_rows"],
        "before_submit": [
            # MAD-244: raw-material rows checked (Verify) before Submit
            "madhav.madhav.utils.rm_verification.before_submit",
            "madhav.doc_events.purchase_receipt.validation_section_weight",
            "madhav.doc_events.purchase_receipt.ensure_quality_inspections_submitted",
        ],
        # MAD-256: the reservations the receipt made go before its stock does
        "before_cancel": "madhav.madhav.utils.mr_receipt.cancel_receipt_reservations",
        "on_submit": ["madhav.doc_events.purchase_receipt.after_submit",
                    #   "madhav.doc_events.purchase_receipt.create_stock_reservation"
                    #    "madhav.doc_events.purchase_receipt.round_off_stock_qty"
                    # MAD-247: count the receipt on its Blanket Orders
                    "madhav.madhav.utils.blanket_receipt.update_blanket_orders",
                    ],
        "on_cancel": "madhav.madhav.utils.blanket_receipt.update_blanket_orders",
    },
    "Purchase Order": {
        "before_save": [
            "madhav.doc_events.purchase_order.validate_limit_on_save"],
        "validate": [
            "madhav.doc_events.purchase_order.validate",
            # Team item 8 (16 Dec 2026): no On Hold / Closed Blanket Order on a new order
            "madhav.madhav.utils.blanket_order.validate_order_blanket_orders",
            ],
        "on_submit": [
            "madhav.doc_events.purchase_order.on_submit"
            ],
    },
    "Batch Group":{
        "autoname":"madhav.doc_events.batch_group.autoname"
    },
    "Batch":{
        "autoname":"madhav.doc_events.batch.autoname",
        "before_insert":"madhav.doc_events.batch.before_insert"
    },
    "Sales Order":{
        "before_validate":"madhav.doc_events.sales_order.calculate_qty_in_tonne",
        # Team feedback 7, Q5: QC is per line; the header sets every line.
        "validate": [
            "madhav.madhav.utils.qc_line.apply_header_to_lines",
            # Team item 8 (16 Dec 2026): no On Hold / Closed Blanket Order on a new order
            "madhav.madhav.utils.blanket_order.validate_order_blanket_orders",
        ],
        # Audit 8 Dec (MAD-172): PO number and delivery dates follow the order.
        "on_update_after_submit":"madhav.madhav.utils.order_reference_sync.on_update_after_submit",
    },
    "Stock Reservation Entry": {
        # MAD-246: no new reservation for an order line closed by Close Lines.
        "validate": [
            "madhav.madhav.utils.close_lines.refuse_reservation_for_closed_line",
            # MAD-254 (team, 22 Dec): not by hand for the Extra Production Customer.
            "madhav.madhav.utils.extra_production.refuse_reservation_entry",
        ],
        "on_submit": "madhav.doc_events.stock_reservation_entry.on_submit",
        "on_update": "madhav.doc_events.stock_reservation_entry.on_update",
        "before_update_after_submit": "madhav.doc_events.stock_reservation_entry.before_update_after_submit",
        "on_cancel": "madhav.doc_events.stock_reservation_entry.on_cancel",
    },

    "Sales Invoice": {
        # A partial return with Update Stock takes back its share of the pieces (team feedback 7, Q6)
        "before_validate": [
            # MAD-229: to an own unit, from the start date: an internal transfer, not a sale.
            "madhav.madhav.utils.own_units.set_internal_transfer",
            "madhav.madhav.override.sales_return.scale_invoice_return_pieces",
            # Team answer D2 (sheet 8, 5 Dec): scrap invoices take the scrap out of stock.
            "madhav.doc_events.sales_invoice.scrap_takes_stock",
        ],
        "validate": [
            # Audit 12 Dec (gap 1): no direct invoice while a Delivery Note waits to be billed.
            "madhav.doc_events.sales_invoice.refuse_direct_invoice_when_note_waits",
            # Audit 12 Dec (gap 7): a stock credit note keeps the link to its invoice.
            "madhav.doc_events.sales_invoice.credit_note_needs_its_invoice",
            # MAD-216 / MAD-158: from "Delivery Note first from" (Selling Settings), stock items
            # are invoiced only from a Delivery Note.
            "madhav.doc_events.sales_invoice.delivery_note_first",
        ],
    },
    "Delivery Note": {
        "before_insert":"madhav.doc_events.delivery_note.before_insert",
        "before_validate": [
            "madhav.doc_events.delivery_note.before_validate",
            # MAD-229: to an own unit, from the start date: an internal transfer, not a sale.
            "madhav.madhav.utils.own_units.set_internal_transfer",
        ],
        "on_submit": [
            "madhav.doc_events.delivery_note.on_submit",
            # MAD-143: a delivery that completes the order closes its open Work Orders.
            "madhav.madhav.utils.close_on_delivery.on_delivery_note_submit",
            # MAD-159 (team answer A2): TRF / DCO / DC / DCI challans are not invoiced: Closed on Submit.
            "madhav.madhav.utils.close_challans.close_on_submit",
        ],
        "validate": [
            "madhav.doc_events.delivery_note.validate",
            # Team feedback 7, Q5: no delivery of stock under inspection.
            "madhav.madhav.utils.qc_line.validate_delivery_not_under_inspection",
            # MAD-134: nor of stock held in QC for another order line.
            "madhav.madhav.utils.qc_line.validate_held_stock_not_taken",
            # MAD-246: nor for an order line closed by Close Lines.
            "madhav.madhav.utils.close_lines.refuse_delivery_of_closed_lines",
        ],
        "before_submit":"madhav.doc_events.delivery_note.before_submit",
        "before_cancel": "madhav.doc_events.delivery_note.before_cancel",
        "on_cancel": [
            "madhav.doc_events.delivery_note.on_cancel",
            "madhav.madhav.utils.close_on_delivery.on_delivery_note_cancel",
        ],
    },

   "Production Plan": {
    "before_save": [
        "madhav.doc_events.production_plan.duplicate_po_items_to_assembly_items_without_consolidate",
        # "madhav.doc_events.production_plan.consolidate_assembly_items",
    ],

    "on_submit": [
        "madhav.doc_events.production_plan.update_so_pieces",
    ],

    "on_cancel": [
        "madhav.doc_events.production_plan.revert_so_pieces",
        
    ],
    },
    "Item": {
        # MAD-244 (team, 21 Dec): only a System Manager changes Inspection Required before Purchase.
        "validate": "madhav.doc_events.item.lock_inspection_required",
        # MAD-252 (team, 22 Dec): new round and flat trading items are sold by weight only.
        "before_insert": "madhav.doc_events.item.tick_round_and_flat",
    },
    "Customer": {
        # Audit 12 Dec (gap 9): no second active customer with the same GSTIN.
        "validate": "madhav.doc_events.customer.refuse_duplicate_gstin",
    },
    "Payment Entry": {
        "validate": [
            "madhav.doc_events.payment_entry.validate_cash_limit",
            # MAD-160 / MAD-217: a receipt whose Paid Amount includes the deductions.
            "madhav.doc_events.payment_entry.refuse_deductions_left_unallocated",
            # MAD-160 / MAD-217: set_receipt_split_remark (the split in the receipt's remarks) is not hooked:
            # the team found the remarks option not workable (18 Dec); the Customer Ledger Receipt Split report replaces it.
        ],
        "on_submit": [
            "madhav.doc_events.payment_entry.validate_cash_limit",
            # Audit 12 Dec (gap 4, MAD-160): money left unallocated while invoices are outstanding.
            "madhav.doc_events.payment_entry.warn_unallocated_receipt",
        ],
    },
    # "Material Request": {
    #     "on_submit": "madhav.doc_events.material_request.round_off_stock_qty"
    # }
    "Quality Inspection": {
        "before_validate": "madhav.doc_events.quality_inspection.fill_sample_size",
        "on_submit": "madhav.doc_events.quality_inspection.update_purchase_receipt_quantities",
        "validate": "madhav.doc_events.quality_inspection.validate"
    },
    "Work Order":{
        # "on_update_after_submit":"madhav.doc_events.work_order.validate",
        "validate":"madhav.doc_events.work_order.validate",
        "on_submit": "madhav.doc_events.work_order.update_so_pieces_from_work_order",
        "on_cancel": "madhav.doc_events.work_order.revert_so_pieces_from_work_order"
    }
}

# Madhav's patches to ERPNext: applied here (hooks.py import) and again in
# every request and job, since a worker may never import hooks.py
# (team feedback 11, 3.1). See madhav/monkey_patches.py.
from madhav.monkey_patches import apply as _apply_monkey_patches

_apply_monkey_patches()

before_request = ["madhav.monkey_patches.apply"]
before_job = ["madhav.monkey_patches.apply"]

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"madhav.tasks.all"
# 	],
# 	"daily": [
# 		"madhav.tasks.daily"
# 	],
# 	"hourly": [
# 		"madhav.tasks.hourly"
# 	],
# 	"weekly": [
# 		"madhav.tasks.weekly"
# 	],
# 	"monthly": [
# 		"madhav.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "madhav.install.before_tests"

# Overriding Methods
# ------------------------------
#
override_whitelisted_methods = {
    # MAD-229: Sales Invoice > Create > Internal Purchase Invoice between our own units
    "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_inter_company_purchase_invoice": "madhav.madhav.utils.own_units.make_inter_company_purchase_invoice",
    "erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry": "madhav.madhav.override.work_order.make_stock_entry",
    "erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_invoice": "madhav.madhav.override.purchase_invoice.custom_make_purchase_invoice",
    "erpnext.manufacturing.doctype.production_plan.production_plan.get_open_sales_orders":"madhav.madhav.override.production_plan.get_open_sales_orders",
    "erpnext.manufacturing.doctype.production_plan.production_plan.sales_order_query":"madhav.madhav.override.production_plan.sales_order_query",
    "erpnext.manufacturing.doctype.blanket_order.blanket_order.make_order":"madhav.madhav.override.blanket_order.make_order",
    # Customer returns of order lines go to the Rejected warehouse (team feedback 7, Q6)
    "erpnext.stock.doctype.delivery_note.delivery_note.make_sales_return": "madhav.madhav.override.sales_return.make_delivery_note_return",
    "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return": "madhav.madhav.override.sales_return.make_sales_invoice_return",
    # Sales Order Close tried again after a deadlock (8 Dec 2026 bulk closes)
    "erpnext.selling.doctype.sales_order.sales_order.update_status": "madhav.madhav.utils.close_sales_order.update_status",
    "erpnext.selling.doctype.sales_order.sales_order.close_or_unclose_sales_orders": "madhav.madhav.utils.close_sales_order.close_or_unclose_sales_orders",
    # MAD-243 (17 Dec 2026): a Purchase Order from a Material Request takes only the qty not on
    # another order (drafts included)
    "erpnext.stock.doctype.material_request.material_request.make_purchase_order": "madhav.madhav.override.material_request.make_purchase_order",
    "erpnext.stock.doctype.material_request.material_request.make_purchase_order_based_on_supplier": "madhav.madhav.override.material_request.make_purchase_order_based_on_supplier",
}

# after_migrate = [
#     "madhav.madhav.monkey_patch.ignore_psle_links.setup_ignore_links"
# ]
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "madhav.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------
# ignore_links_on_delete = ["Communication", "ToDo"]
ignore_links_on_delete = ["Piece Stock Ledger Entry"]

# Request Events
# ----------------
# before_request = ["madhav.utils.before_request"]
# after_request = ["madhav.utils.after_request"]

# Job Events
# ----------
# before_job = ["madhav.utils.before_job"]
# after_job = ["madhav.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"madhav.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

fixtures = [
    {
        "dt": "Custom Field",
        "filters": {"module": ["in", ["Madhav"]]},
    },
    {
        "dt": "Property Setter",
        "filters": {"module": ["in", ["Madhav"]]},
    }
]
