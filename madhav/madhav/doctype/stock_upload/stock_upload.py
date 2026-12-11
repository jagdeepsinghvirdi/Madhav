# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""Stock Upload: bring stock in and reserve it for its order in one step.

Team requirement "Stock Reservation Tool" (30 Nov 2026). The team uploads
their stock report (Excel / CSV). On Submit:

1. one Material Receipt brings every row in; the ERP makes the batches as it
   does for any Material Receipt (length, pieces, section weight per row);
2. a row with a Sales Order is reserved whole on the order line with the same
   item and length while that line still has qty to deliver, even when the
   row's qty and pieces are more than the line still needs (team answer Q1,
   3 Dec 2026); the row says how much over the line it is. On a line already
   fully delivered only the order's shared 20 % is left, as in the
   reservation tool;
3. what does not match a line, or does not fit, comes in to For Mill instead,
   free, and the row says why;
4. a row for an order line with Quality Required (a QC line) then moves to
   the line's Quality Inspection warehouse by one Material Transfer and is
   held there for the line, without a reservation (MAD-147, the team's rule
   of 3 Dec 2026: every reservation on a QC line goes to QC first; MAD-134:
   it is reserved only after QC acceptance). The Stock Transfer that accepts
   it reserves it for the line, as for the Batch Wise Reservation Tool. A row
   that comes straight into a QC warehouse is held there by the Material
   Receipt itself (QC Route For = the upload).

Nothing else changes: Material Receipts, batches and the reservation tool
work as before. Cancel takes the reservations, the move to QC and the stock
back out; it is refused once a Stock Transfer has accepted or rejected stock
the upload sent to QC (cancel that Stock Transfer first), as for the tool.
"""

import re

import frappe
from frappe import _
from frappe.model.docstatus import DocStatus
from frappe.model.document import Document
from frappe.utils import cint, flt

LENGTH_MATCH = 0.005  # metres: "same length" to the centimetre
EPS = 0.0005

# Size (tested 2 Dec 2026 with the whole stock, 3,590 rows): Submit takes
# about 0.15 s and 32 writes a row, Cancel 0.11 s and 21 writes, so above
# QUEUE_ABOVE_ROWS both run as a background job, like ERPNext's Stock
# Reconciliation. MAX_ROWS keeps one upload to a few minutes of locks and far
# below Frappe's 200,000 writes in one action; split bigger files.
QUEUE_ABOVE_ROWS = 100
MAX_ROWS = 2000
JOB_TIMEOUT = 2 * 60 * 60  # below Frappe's 3-hour document lock

# Normalised column heading -> row field. Headings of Stock Report-Sales and
# of the team's own stock report.
HEADINGS = {
	"CUSTOMERID": "customer",
	"CUSTOMER": "customer",
	"CUSTOMERNAME": "customer_name",
	"CUSTOMERPONUMBER": "po_no",
	"CUSTOMERPONO": "po_no",
	"PONO": "po_no",
	"SALEORDERID": "sales_order",
	"SALESORDERID": "sales_order",
	"SALESORDER": "sales_order",
	"SALEORDER": "sales_order",
	"ITEMCODE": "item_code",
	"ITEMNAME": "item_name",
	"LENGTH": "length",
	"ASSORTEDLENGTH": "assorted_length",
	"PCS": "pieces",
	"PIECES": "pieces",
	"QUANTITYMT": "qty",
	"QUANTITY": "qty",
	"QTY": "qty",
	"WAREHOUSE": "warehouse",
	"SECTIONWEIGHT": "section_weight",
	"RATE": "rate",
}
CLOSED_ORDER = ("Closed", "Completed", "Cancelled", "On Hold")


def _norm(text):
	return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def parse_rows(rows):
	"""Turn sheet rows (lists of cells) into row dicts.

	The heading row is the first one naming at least Item Code and Quantity;
	rows above it are titles, rows without an item code (blank, TOTAL) are
	skipped.
	"""
	header, start = None, None
	for i, cells in enumerate(rows):
		fields = [HEADINGS.get(_norm(c)) for c in cells]
		if "item_code" in fields and "qty" in fields:
			header, start = fields, i + 1
			break
	if header is None:
		frappe.throw(_("No heading row found. The file needs at least the columns Item Code and Quantity (MT)."))

	out = []
	for cells in rows[start:]:
		row = {}
		for field, value in zip(header, cells):
			if field and field not in row and value not in (None, ""):
				row[field] = value.strip() if isinstance(value, str) else value
		code = str(row.get("item_code") or "").strip()
		if not code or _norm(code) == "TOTAL":
			continue
		for key in ("customer", "customer_name", "po_no", "sales_order", "item_code", "item_name",
				"assorted_length", "warehouse"):
			if key in row and row[key] is not None:
				row[key] = str(row[key]).strip()
		for key in ("length", "qty", "section_weight", "rate"):
			row[key] = flt(row.get(key))
		# The row keeps 3 decimals of length, as order lines do (11.725 m). The
		# preview must match what is saved, or a row shown as reserved goes to
		# For Mill on Submit.
		row["length"] = flt(row["length"], 3)
		row["pieces"] = cint(flt(row.get("pieces")))
		out.append(row)
	return out


def read_sheet(file_url):
	"""Rows of the first sheet of an attached .xlsx or .csv."""
	file_doc = frappe.get_doc("File", {"file_url": file_url})
	name = (file_doc.file_name or file_url or "").lower()
	if name.endswith(".csv"):
		from frappe.utils.csvutils import read_csv_content

		return read_csv_content(file_doc.get_content())
	if name.endswith(".xlsx"):
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		return read_xlsx_file_from_attached_file(fcontent=file_doc.get_content())
	frappe.throw(_("Please attach an .xlsx or .csv file."))


def whole_bars(qty, pieces, fit_qty):
	"""(qty, pieces) of the whole bars that fit in fit_qty; weight only when pieces are unknown."""
	qty, pieces, fit_qty = flt(qty), cint(pieces), flt(fit_qty)
	if fit_qty >= qty - EPS:
		return qty, pieces
	if fit_qty <= EPS:
		return 0, 0
	if pieces <= 0:
		return flt(fit_qty, 3), 0
	per_bar = qty / pieces
	bars = int((fit_qty + EPS) // per_bar)
	return flt(bars * per_bar, 3), bars


class StockUpload(Document):
	def onload(self):
		# Frappe's job removes the document lock when it starts, so the lock
		# alone says nothing while the job runs: the marker lasts until it ends.
		queued = bool(self.creation and (self.is_locked or frappe.cache.get_value(self._job_key())))
		self.set_onload("queued", queued)
		if not queued and self.creation:
			self.set_onload("failed", self._last_failed_job())

	def _job_key(self):
		return f"madhav:stock_upload_job:{self.name}"

	def _queue(self, action):
		frappe.cache.set_value(self._job_key(), action, expires_in_sec=JOB_TIMEOUT)
		self.queue_action(action, queue="long", timeout=JOB_TIMEOUT)
		self.set_onload("queued", True)

	def _run_job(self, action):
		"""Run Submit / Cancel; the job marker goes once the result is committed
		(at once on failure, as the job rolls back)."""
		key = self._job_key()
		try:
			result = action()
		except Exception:
			frappe.cache.delete_value(key)
			raise
		frappe.db.after_commit.add(lambda: frappe.cache.delete_value(key))
		return result

	def _submit(self):
		return self._run_job(super()._submit)

	def _cancel(self):
		return self._run_job(super()._cancel)

	def _last_failed_job(self):
		"""Message of a background Submit / Cancel that failed after the last change.

		Frappe's job only leaves an "Action Failed" comment on the upload; the
		form shows it at the top so the team sees why it is still Draft (or
		still Submitted)."""
		failed = frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": self.doctype,
				"reference_name": self.name,
				"comment_type": "Comment",
				"content": ["like", "Action Failed%"],
				"creation": [">=", self.modified],
			},
			fields=["content"],
			order_by="creation desc",
			limit=1,
		)
		if not failed:
			return None
		return re.sub(r"^Action Failed(<br>)*", "", failed[0].content).strip()

	def validate(self):
		if self.docstatus == 0:
			self._clear_submit_links()
		self._check_size(len(self.items))
		self.plan_rows()
		if getattr(self, "_action", None) == "submit":
			self._check_error_rows()
			self._check_cost_center()

	def _clear_submit_links(self):
		# Submit fills these. Amend copies every field, so an amended upload
		# arrived with the cancelled Material Receipt, batches and reservations.
		self.stock_entry = None
		for row in self.items:
			row.batch_no = row.for_mill_batch_no = row.stock_reservation_entry = None

	def _check_cost_center(self):
		# The Material Receipt needs a cost center on every row, and neither the
		# company nor the items give a default one; without it Submit fails.
		if self.cost_center or frappe.get_cached_value("Company", self.company, "cost_center"):
			return
		frappe.throw(_("Please set the Cost Center before Submit."), title=_("Cost Center missing"))

	def _check_size(self, rows):
		if rows > MAX_ROWS:
			frappe.throw(
				_("The file has {0} rows; one Stock Upload takes at most {1}. Split it into files of {1} rows or fewer, for example by warehouse.").format(rows, MAX_ROWS),
				title=_("File too large"),
			)

	def _check_error_rows(self):
		if self.error_rows:
			bad = [f"Row {r.idx}: {r.result}" for r in self.items if (r.result or "").startswith("Error")]
			frappe.throw(_("Please correct these rows first:") + "<br>" + "<br>".join(bad[:30]))

	def submit(self):
		if len(self.items) <= QUEUE_ABOVE_ROWS:
			return self._submit()
		# Checked here so errors show at once, not in the job.
		self._check_size(len(self.items))
		self.plan_rows()
		self._check_error_rows()
		self._check_cost_center()
		frappe.msgprint(
			_("Submitting {0} rows in the background. You can leave this page; the form updates when it is done.").format(len(self.items)),
			indicator="blue", alert=True,
		)
		self._queue("submit")
		# Frappe's Submit sets docstatus 1 on the copy it sends back to the
		# form; the upload is still a draft until the job has run.
		self.docstatus = DocStatus.draft()

	def cancel(self):
		if len(self.items) <= QUEUE_ABOVE_ROWS:
			return self._cancel()
		# Checked here so the refusal shows at once, not in the job.
		self._throw_if_qc_decided()
		frappe.msgprint(
			_("Cancelling in the background. You can leave this page; the form updates when it is done."),
			indicator="blue", alert=True,
		)
		self._queue("cancel")
		self.docstatus = DocStatus.submitted()

	@frappe.whitelist()
	def read_file(self):
		if not self.upload_file:
			frappe.throw(_("Please attach the file first."))
		rows = parse_rows(read_sheet(self.upload_file))
		if not rows:
			frappe.throw(_("The file has no rows with an Item Code."))
		self._check_size(len(rows))
		self.set("items", [])
		for row in rows:
			self.append("items", row)
		self.save()
		return len(rows)

	# ------------------------------------------------------------------
	# Preview: which line each row is reserved on, and what goes to For Mill
	# ------------------------------------------------------------------
	def plan_rows(self):
		self._line_base = {}
		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			get_so_line_allowance,
		)

		staged_line, staged_order = {}, {}
		assorted_options = _select_options("Stock Entry Detail", "assorted_length")
		for row in self.items:
			row.sales_order_item = None
			row.reserve_qty = row.reserve_pieces = row.for_mill_qty = row.for_mill_pieces = 0
			# t past what the line still needs, and past what the order's 20 % allows
			# (not saved; the result says it)
			row._over_line = row._past_allowance = 0
			if row.item_code and not row.item_name:
				row.item_name = frappe.db.get_value("Item", row.item_code, "item_name")
			if not row.section_weight and flt(row.qty) and cint(row.pieces) and flt(row.length):
				# kg per metre, as on the team's Material Receipts
				row.section_weight = flt(flt(row.qty) * 1000 / (cint(row.pieces) * flt(row.length)), 3)

			error = self._row_error(row, assorted_options)
			if error:
				row.result = _("Error: {0}").format(error)
				continue

			if not row.sales_order:
				row.result = _("No order: comes in to {0}, free.").format(row.warehouse)
				continue

			reason, line = self._order_line(row, staged_line, staged_order, get_so_line_allowance)
			over_line = past_allowance = 0
			if line and line.whole_row:
				# Team answer Q1: the whole row, past the line and the order's 20 %.
				reserve_qty, reserve_pieces = flt(row.qty, 3), cint(row.pieces)
				over_line = flt(reserve_qty - max(line.open_qty, 0), 3)
				past_allowance = flt(reserve_qty - line.allowance, 3)
			elif line:
				reserve_qty, reserve_pieces = whole_bars(row.qty, row.pieces, line.allowance)
			else:
				reserve_qty, reserve_pieces = 0, 0

			row.for_mill_qty = flt(flt(row.qty) - reserve_qty, 3)
			row.for_mill_pieces = max(cint(row.pieces) - reserve_pieces, 0)
			if reserve_qty > EPS:
				row.sales_order_item = line.name
				row.reserve_qty, row.reserve_pieces = reserve_qty, reserve_pieces
				staged_line[line.name] = staged_line.get(line.name, 0) + reserve_qty
				staged_order[row.sales_order] = staged_order.get(row.sales_order, 0) + reserve_qty

			if row.for_mill_qty <= EPS:
				row.for_mill_qty, row.for_mill_pieces = 0, 0
				row.result = _("Reserved on {0} line {1} ({2} m).").format(row.sales_order, line.idx, flt(line.length_size))
				if over_line > EPS:
					row._over_line = over_line
					row.result += " " + _("{0} t over what the line still needs ({1} t).").format(
						over_line, flt(max(line.open_qty, 0), 3))
				if past_allowance > EPS:
					row._past_allowance = past_allowance
					row.result += " " + _("{0} t of it is past the order's 20 % (more than the reservation tool allows).").format(past_allowance)
			elif reserve_qty > EPS:
				row.result = _(
					"Partly: {0} t reserved on {1} line {2}; {3} t to For Mill, because the order cannot take more."
				).format(reserve_qty, row.sales_order, line.idx, row.for_mill_qty)
			else:
				row.result = _("To For Mill: {0}").format(reason or _("the order cannot take more."))

			if row.reserve_qty > EPS:
				self._note_qc_route(row)

		self.total_qty = sum(flt(r.qty) for r in self.items)
		self.reserve_qty = sum(flt(r.reserve_qty) for r in self.items)
		self.for_mill_qty = sum(flt(r.for_mill_qty) for r in self.items)
		self.free_qty = sum(flt(r.qty) for r in self.items if not r.sales_order and not (r.result or "").startswith("Error"))
		self.error_rows = sum(1 for r in self.items if (r.result or "").startswith("Error"))

	def _qc_warehouse(self, row):
		"""Where a row reserved on a QC line is held: its own warehouse when
		that is a QC warehouse, else the line's QC warehouse; None for a line
		without QC. False when the company has no QC warehouse for the line."""
		from madhav.madhav.utils.qc_line import is_qc_warehouse, line_quality_required, qc_warehouse_for_line
		from madhav.release_holds import HOLD_QC_STOCK_UPLOAD

		if HOLD_QC_STOCK_UPLOAD:
			return None  # live release hold (MAD-147): reserved directly, as before
		if not row.sales_order_item or not line_quality_required(row.sales_order_item, row.sales_order):
			return None
		if is_qc_warehouse(row.warehouse):
			return row.warehouse
		return qc_warehouse_for_line(self.company, row.sales_order_item, throw=False) or False

	def _note_qc_route(self, row):
		"""Preview: a row reserved on a QC line says it goes to Quality Inspection."""
		qc_warehouse = self._qc_warehouse(row)
		if qc_warehouse is None:
			return
		if qc_warehouse is False:
			row.result = _("Error: {0}").format(
				_("order line {0} has Quality Required and company {1} has no Quality Inspection warehouse for it.").format(
					row.sales_order_item, self.company))
			return
		if qc_warehouse == row.warehouse:
			row.result += " " + _(
				"QC line: held in {0} (Under Inspection); reserved for the line only when a Stock Transfer accepts it."
			).format(qc_warehouse)
		else:
			row.result += " " + _(
				"QC line: goes on to Quality Inspection ({0}) and is held there (Under Inspection); "
				"reserved for the line only when a Stock Transfer accepts it."
			).format(qc_warehouse)

	def _row_error(self, row, assorted_options):
		if not row.item_code or not frappe.db.exists("Item", row.item_code):
			return _("Item {0} not found.").format(row.item_code or "")
		if not frappe.get_cached_value("Item", row.item_code, "has_batch_no"):
			return _("Item {0} is not kept in batches.").format(row.item_code)
		if not frappe.get_cached_value("Item", row.item_code, "create_new_batch"):
			return _("Item {0} does not make its batches by itself (Automatically Create New Batch is off).").format(row.item_code)
		if flt(row.qty) <= 0:
			return _("Quantity must be more than 0.")
		if not row.warehouse or not frappe.db.exists("Warehouse", row.warehouse):
			return _("Warehouse {0} not found.").format(row.warehouse or "")
		if flt(row.rate) <= 0:
			return _("Rate is missing.")
		if row.assorted_length and assorted_options and row.assorted_length not in assorted_options:
			return _("Assorted Length {0} is not one of {1}.").format(row.assorted_length, ", ".join(assorted_options))
		if row.sales_order and not frappe.db.exists("Sales Order", row.sales_order):
			return _("Sales Order {0} not found.").format(row.sales_order)
		return None

	def _order_line(self, row, staged_line, staged_order, get_so_line_allowance):
		"""(reason, line) for the order line this row is reserved on.

		Team answer Q1 (3 Dec 2026): a line with qty still to deliver takes the
		whole row (line.whole_row), whatever the row's qty and pieces. With
		several such lines: the first whose open qty (to deliver, not yet
		reserved) takes the whole row, else the first with any open qty, else
		the first with qty to deliver. Only when every line of this item
		and length is fully delivered does the row get what the order's shared
		20 % still allows (line.allowance), as in the reservation tool.
		"""
		so = frappe.db.get_value("Sales Order", row.sales_order, ["docstatus", "status", "customer"], as_dict=True)
		if so.docstatus != 1 or so.status in CLOSED_ORDER:
			return _("order {0} is {1}.").format(row.sales_order, _("not submitted") if so.docstatus != 1 else so.status), None
		if row.customer and row.customer != so.customer:
			return _("the order is for customer {0}, not {1}.").format(so.customer, row.customer), None
		lines = frappe.get_all(
			"Sales Order Item",
			filters={"parent": row.sales_order, "item_code": row.item_code},
			fields=["name", "idx", "length_size", "stock_qty", "delivered_qty", "conversion_factor"],
			order_by="idx asc",
		)
		lines = [l for l in lines if abs(flt(l.length_size) - flt(row.length)) <= LENGTH_MATCH]
		if not lines:
			return _("the order has no line for {0} at {1} m.").format(row.item_code, flt(row.length)), None
		# Team feedback 11, 1.3: an F/L / T/L line takes only its range.
		from madhav.madhav.utils.assorted_length import batch_refusal

		refusals = [batch_refusal(l.name, length=row.length, subject=_("The row"), bold=False) for l in lines]
		if all(refusals):
			return refusals[0], None
		lines = [l for l, refusal in zip(lines, refusals) if not refusal]

		undelivered = []
		for line in lines:
			line.whole_row = False
			pending = flt(line.stock_qty) - flt(line.delivered_qty) * (flt(line.conversion_factor) or 1)
			if pending > EPS:
				line.open_qty = flt(pending - self._reserved_now(line.name) - staged_line.get(line.name, 0), 3)
				undelivered.append(line)

		def allowance(line):
			# What the reservation tool would allow: the line plus the order's 20 %.
			return flt(get_so_line_allowance(
				row.sales_order, line.name,
				already_staged_qty=staged_line.get(line.name, 0),
				already_staged_tolerance_qty=self._staged_overflow(row.sales_order, staged_line),
				already_staged_total_qty=staged_order.get(row.sales_order, 0),
			))

		if undelivered:
			line = (
				next((l for l in undelivered if l.open_qty >= flt(row.qty) - EPS), None)
				or next((l for l in undelivered if l.open_qty > EPS), None)
				or undelivered[0]
			)
			line.whole_row = True
			line.allowance = allowance(line)
			return None, line

		for line in lines:
			line.allowance = allowance(line)
			if line.allowance > EPS:
				return None, line
		return _("the order line is fully reserved (with the order's allowance)."), lines[0]

	def _reserved_now(self, sales_order_item):
		"""Qty reserved on the line and not yet delivered, from any source (the
		order's 20 % rows too): what the line has before this upload."""
		return flt(frappe.db.sql(
			"""select sum(reserved_qty - delivered_qty) from `tabStock Reservation Entry`
			where voucher_type='Sales Order' and voucher_detail_no=%s and docstatus=1""",
			sales_order_item,
		)[0][0])

	def _staged_overflow(self, sales_order, staged_line):
		"""Order allowance this upload's earlier rows use up.

		A reservation that takes a line past its ordered qty spends the
		order's shared allowance (get_remaining_tolerance_qty counts that
		from the reservations once they exist); count it for rows not yet
		reserved too, so the preview gives what Submit will reserve.
		"""
		if not staged_line:
			return 0
		if not hasattr(self, "_line_base"):
			self._line_base = {}
		total = 0
		for line, staged in staged_line.items():
			if line not in self._line_base:
				ordered, parent = frappe.db.get_value("Sales Order Item", line, ["stock_qty", "parent"])
				reserved = frappe.db.sql(
					"""select ifnull(sum(reserved_qty), 0) from `tabStock Reservation Entry`
					where voucher_type='Sales Order' and voucher_detail_no=%s and docstatus=1
						and ifnull(custom_is_tolerance, 0)=0""",
					line,
				)[0][0]
				self._line_base[line] = (parent, flt(ordered), flt(reserved))
			parent, ordered, reserved = self._line_base[line]
			if parent != sales_order:
				continue
			total += max(0, reserved + staged - ordered) - max(0, reserved - ordered)
		return total

	# ------------------------------------------------------------------
	# Submit / cancel
	# ------------------------------------------------------------------
	def on_submit(self):
		se, parts = self._make_stock_entry()
		self._mark_receipt_as_qc_hold(se, parts)
		se.insert()
		se.submit()
		self.db_set("stock_entry", se.name)
		batches = {d.idx: _row_batch(d) for d in se.items}

		from madhav.madhav.doctype.batch_wise_reservation_tool.batch_wise_reservation_tool import (
			BatchWiseReservationTool,
		)

		tool = frappe.new_doc("Batch Wise Reservation Tool")
		tool.company = self.company
		tool._reservation_warnings = []
		to_reserve = []
		for se_idx, (row, kind) in parts.items():
			batch_no = batches.get(se_idx)
			if kind == "for_mill":
				frappe.db.set_value("Stock Upload Item", row.name, "for_mill_batch_no", batch_no, update_modified=False)
				continue
			frappe.db.set_value("Stock Upload Item", row.name, "batch_no", batch_no, update_modified=False)
			if kind == "reserve":
				to_reserve.append((row, batch_no))

		# QC lines (MAD-147, MAD-134): the reserved part moves on to Quality
		# Inspection and is held there for the line; a Stock Transfer that
		# accepts it reserves it, as for the reservation tool.
		held_in = self._move_qc_rows(se, to_reserve)
		for row, batch_no in to_reserve:
			if held_in.get(row.name):
				continue
			BatchWiseReservationTool.create_fg_stock_reservation(
				tool,
				item_code=row.item_code,
				warehouse=held_in.get(row.name) or row.warehouse,
				qty=flt(row.reserve_qty, 3),
				so_qty=frappe.db.get_value("Sales Order Item", row.sales_order_item, "qty"),
				stock_uom=frappe.get_cached_value("Item", row.item_code, "stock_uom"),
				sales_order=row.sales_order,
				sales_order_item=row.sales_order_item,
				batch_no=batch_no,
				is_tolerance=0,
				from_voucher_type=self.doctype,
				from_voucher_no=self.name,
				from_voucher_detail_no=row.name,
				pieces=cint(row.reserve_pieces),
			)
			sre = frappe.db.get_value(
				"Stock Reservation Entry",
				{"from_voucher_type": self.doctype, "from_voucher_no": self.name,
					"from_voucher_detail_no": row.name, "docstatus": 1},
				"name",
			)
			frappe.db.set_value("Stock Upload Item", row.name, "stock_reservation_entry", sre, update_modified=False)

		if held_in:
			frappe.msgprint(
				_(
					"Rows for order lines with QC are in Quality Inspection{0}. They are Under Inspection "
					"and are reserved for their order line only when a Stock Transfer accepts them to Finished Goods."
				).format(
					" (" + frappe.utils.get_link_to_form("Stock Entry", self._qc_move) + ")" if self._qc_move else ""
				),
				title=_("Sent to Quality Inspection"),
				indicator="blue",
			)
		if tool._reservation_warnings:
			# Should not happen: the preview used the same limits. Say so rather than hide it.
			frappe.msgprint("<br>".join(tool._reservation_warnings), title=_("Reserved less than planned"), indicator="orange")
		self._summary_message()

	def _mark_receipt_as_qc_hold(self, se, parts):
		"""A row for a QC line that comes straight into a QC warehouse has no
		move to QC: the Material Receipt holds it (QC Route For = this upload,
		no row: its batch names the row)."""
		if not se.meta.has_field("qc_for_doctype"):
			return
		for row, kind in parts.values():
			if kind == "reserve" and self._qc_warehouse(row) == row.warehouse:
				se.qc_for_doctype = self.doctype
				se.qc_for_name = self.name
				se.qc_for_detail = None
				return

	def _move_qc_rows(self, receipt, to_reserve):
		"""Move the reserved part of rows on QC lines to their QC warehouse
		(one Material Transfer, QC Route For = this upload, at the receipt's
		date and time). Returns {row name: QC warehouse it is held in} for rows
		on QC lines; a row already in a QC warehouse stays where it is."""
		from madhav.madhav.utils.qc_line import move_to_qc, qc_warehouse_for_line

		self._qc_move = None
		held_in, moves = {}, []
		for row, batch_no in to_reserve:
			qc_warehouse = self._qc_warehouse(row)
			if qc_warehouse is None:
				continue
			if qc_warehouse is False:
				qc_warehouse_for_line(self.company, row.sales_order_item)  # says what is missing
			held_in[row.name] = qc_warehouse
			if qc_warehouse == row.warehouse:
				continue
			batch = frappe.db.get_value("Batch", batch_no, ["average_length", "section_weight"], as_dict=True) or {}
			moves.append({
				"item_code": row.item_code, "batch_no": batch_no,
				"qty": flt(row.reserve_qty, 3), "pieces": cint(row.reserve_pieces),
				"length": flt(batch.get("average_length")) or flt(row.length),
				"section_weight": flt(batch.get("section_weight")) or flt(row.section_weight),
				"s_warehouse": row.warehouse, "t_warehouse": qc_warehouse,
			})
		if moves:
			self._qc_move = move_to_qc(
				self.company, moves, self.doctype, self.name,
				posting_date=receipt.posting_date, posting_time=receipt.posting_time,
			)
		return held_in

	def _make_stock_entry(self):
		se = frappe.new_doc("Stock Entry")
		se.stock_entry_type = "Material Receipt"
		se.purpose = "Material Receipt"
		se.company = self.company
		se.posting_date = self.posting_date
		se.set_posting_time = 1
		if self.get("branch"):
			se.branch = self.branch
			series = frappe.db.get_value(
				"Stock Entry",
				{"branch": self.branch, "stock_entry_type": "Material Receipt", "docstatus": 1},
				"naming_series",
				order_by="creation desc",
			)
			if series:
				se.naming_series = series
		if self.get("cost_center"):
			se.cost_center = self.cost_center
		se.remarks = _("Stock Upload {0}").format(self.name)

		parts = {}

		def add(row, qty, pieces, warehouse, kind):
			if flt(qty) <= EPS:
				return
			item = se.append("items", {
				"item_code": row.item_code,
				"qty": flt(qty, 3),
				"t_warehouse": warehouse,
				"basic_rate": flt(row.rate),
				"pieces": cint(pieces),
				"average_length": flt(row.length),
				"section_weight": flt(row.section_weight),
				"assorted_length": row.assorted_length or None,
				"use_serial_batch_fields": 1,
			})
			if self.get("cost_center"):
				item.cost_center = self.cost_center
			if self.get("branch") and frappe.get_meta("Stock Entry Detail").has_field("branch"):
				item.branch = self.branch
			parts[len(se.items)] = (row, kind)

		for row in self.items:
			if not row.sales_order:
				add(row, row.qty, row.pieces, row.warehouse, "free")
				continue
			add(row, row.reserve_qty, row.reserve_pieces, row.warehouse, "reserve")
			add(row, row.for_mill_qty, row.for_mill_pieces, self.for_mill_warehouse, "for_mill")
		if not se.items:
			frappe.throw(_("Nothing to bring in."))
		return se, parts

	def _summary_message(self):
		# Rows over their line by what the order's 20 % covers are only noted on the
		# row (most are bars a few kg over); the pop-up lists what only Q1 allows.
		over = [r for r in self.items if flt(r.get("_past_allowance")) > EPS]
		if over:
			lines = "".join(
				f"<tr><td>{r.idx}</td><td>{r.sales_order}</td><td>{r.item_code}</td><td>{flt(r.length)}</td>"
				f"<td>{flt(r.reserve_qty, 3)}</td><td>{frappe.utils.escape_html(r.result or '')}</td></tr>"
				for r in over
			)
			frappe.msgprint(
				"<table class='table table-bordered'><tr><th>Row</th><th>Order</th><th>Item</th><th>Length</th>"
				f"<th>Reserved (t)</th><th>Result</th></tr>{lines}</table>",
				title=_("Rows reserved past their order line and the order's 20 %"),
				wide=True,
			)
		for_mill = [r for r in self.items if flt(r.for_mill_qty) > EPS]
		if not for_mill:
			return
		lines = "".join(
			f"<tr><td>{r.idx}</td><td>{r.sales_order or ''}</td><td>{r.item_code}</td>"
			f"<td>{flt(r.length)}</td><td>{flt(r.for_mill_qty, 3)}</td><td>{frappe.utils.escape_html(r.result or '')}</td></tr>"
			for r in for_mill
		)
		frappe.msgprint(
			"<table class='table table-bordered'><tr><th>Row</th><th>Order</th><th>Item</th><th>Length</th>"
			f"<th>To For Mill (t)</th><th>Why</th></tr>{lines}</table>",
			title=_("Rows sent to {0}").format(self.for_mill_warehouse),
			wide=True,
		)

	def before_cancel(self):
		# The reservations (and the Material Receipt) are cancelled in
		# on_cancel; their links to this upload must not block it first.
		self.ignore_linked_doctypes = ["Stock Reservation Entry", "Stock Entry"]
		# Before the cancel is written (MAD-147).
		self._throw_if_qc_decided()

	def _throw_if_qc_decided(self):
		"""A Stock Transfer that accepted or rejected stock this upload sent
		to QC must be cancelled first, as for the reservation tool."""
		from madhav.madhav.utils.qc_line import throw_if_decided

		throw_if_decided(self.doctype, self.name)

	def on_cancel(self):
		from madhav.madhav.utils.qc_line import cancel_qc_moves

		for name in frappe.get_all(
			"Stock Reservation Entry",
			filters={"from_voucher_type": self.doctype, "from_voucher_no": self.name, "docstatus": 1},
			pluck="name",
		):
			frappe.get_doc("Stock Reservation Entry", name).cancel()
		# Not yet inspected: back from Quality Inspection to the row's
		# warehouse, so the Material Receipt can take it out.
		cancel_qc_moves(self.doctype, self.name)
		if self.stock_entry and frappe.db.get_value("Stock Entry", self.stock_entry, "docstatus") == 1:
			frappe.get_doc("Stock Entry", self.stock_entry).cancel()


def planned_row_reserve_qty(from_voucher_type, from_voucher_no, from_voucher_detail_no, sales_order_item):
	"""Qty a submitted Stock Upload row reserves on this order line; 0 for any other reservation.

	Team answer Q1 (3 Dec 2026): an upload row is reserved whole on its line,
	past the line's qty and the order's 20 %. The reservation tool and the
	Stock Reservation Entry check let such a reservation go up to this qty
	(only the stock limits it); every other reservation keeps the order's limits.
	"""
	if from_voucher_type != "Stock Upload" or not from_voucher_detail_no:
		return 0
	row = frappe.db.get_value(
		"Stock Upload Item", from_voucher_detail_no,
		["parent", "sales_order_item", "reserve_qty", "docstatus"], as_dict=True,
	)
	if not row or row.docstatus != 1 or row.parent != from_voucher_no or row.sales_order_item != sales_order_item:
		return 0
	return flt(row.reserve_qty)


def _row_batch(se_item):
	if se_item.batch_no:
		return se_item.batch_no
	bundle = frappe.db.get_value("Stock Entry Detail", se_item.name, "serial_and_batch_bundle") or se_item.get(
		"serial_and_batch_bundle"
	)
	if bundle:
		return frappe.db.get_value("Serial and Batch Entry", {"parent": bundle}, "batch_no")
	return frappe.db.get_value("Stock Entry Detail", se_item.name, "batch_no")


def _select_options(doctype, fieldname):
	field = frappe.get_meta(doctype).get_field(fieldname)
	if not field or field.fieldtype != "Select":
		return []
	return [o for o in (field.options or "").split("\n") if o]
