"""PO Sheet QC columns (team feedback 7: PO 3, PO 4, PO 5; answer Q5, 3 Dec 2026).

Per order line, in pieces and qty:

* Ready: made by Finish Work Order (bought, for trading lines), less what a
  Party Transfer gave to another order from the line's own production.
* Reserved: reservations of free stock for the line by the Batch Wise
  Reservation Tool, a Party Transfer or a Stock Upload. Not the reservations
  of the line's own production (Finish Work Order, Stock Transfer) or other
  reservations of it (the Sales Order's Reserve button), which are already
  in Ready, so nothing is counted twice. Stock reserved for a QC line and
  then rejected in QC still counts here (it was reserved; it shows as
  Rejected).
* QC Rejected: moved to a rejected warehouse by Stock Transfer, plus what the
  customer returned (team feedback 7, Q6: rejected material is not delivered),
  plus what the Finish Work Order made straight into a rejected warehouse
  (team feedback 10, 3.1). That last part is not in Ready either.
* QC Accepted: a line without QC: Ready + Reserved - Rejected. A line with
  QC: production a Stock Transfer moved from Quality Inspection to a good
  warehouse (or made straight into one), plus reserved stock outside
  Quality Inspection.
* Under Inspection = Ready + Reserved - Accepted - Rejected, where Rejected
  leaves out what the mill made straight into a rejected warehouse (it is not
  in Ready; the row keeps it as mill_rejected_pc / mill_rejected_weight).
* Pending To Ready = SO - Ready - Reserved + Rejected, never more than the
  line has left to dispatch (SO - Dispatched; team feedback 10, point 1: a
  line delivered from other stock needs nothing rolled), and never below 0
  in pieces or qty (team feedback 11, 2.1: 618 pcs ready on a 601 pcs line
  showed -17).
* RFD = Accepted - Dispatched. A customer return comes off Accepted as well as
  off Dispatched, so it is not ready to dispatch: it is pending again.

The column field names of the qty figures are kept from before (Clearance =
QC Accepted, Pending CLR = Under Inspection, After CLR (Rejected) = QC
Rejected), so saved column settings and other reports keep working.
"""

from frappe.utils import flt

# Reservations of free stock: the Reserved column.
RESERVED_SOURCES = ("Batch Wise Reservation Tool", "Party Transfer", "Stock Upload")


class PcQty:
	"""Pieces and qty together."""

	__slots__ = ("pcs", "qty")

	def __init__(self, pcs=0.0, qty=0.0):
		self.pcs = flt(pcs)
		self.qty = flt(qty)

	def __add__(self, other):
		return PcQty(self.pcs + other.pcs, self.qty + other.qty)

	def __sub__(self, other):
		return PcQty(self.pcs - other.pcs, self.qty - other.qty)

	def floor0(self):
		return PcQty(max(0.0, self.pcs), max(0.0, self.qty))

	def __repr__(self):
		return f"PcQty({self.pcs}, {self.qty})"

	def __eq__(self, other):
		return abs(self.pcs - other.pcs) < 1e-6 and abs(self.qty - other.qty) < 1e-6


ZERO = PcQty()


def is_reserved_source(from_voucher_type):
	return (from_voucher_type or "") in RESERVED_SOURCES


def qc_figures(
	qc,
	so,
	dispatch,
	ready=ZERO,
	given=ZERO,
	reserved=ZERO,
	reserved_in_qc=ZERO,
	hold_rejected=ZERO,
	rejected=ZERO,
	accepted_production=ZERO,
	returned=ZERO,
	made_rejected=ZERO,
	line_dispatch=None,
):
	"""The QC columns of one line (or one batch row of it).

	qc: the line has QC. so / dispatch: the line's order and dispatched
	figures. ready: made (or bought) for the line. given: own production a
	Party Transfer gave away. reserved: reservations of free stock, in any
	state. reserved_in_qc: the part of it waiting in Quality Inspection.
	hold_rejected: reserved stock rejected in QC (its reservation was
	released). rejected: own production rejected. accepted_production (QC
	lines only): own production accepted. returned: what the customer sent
	back (Delivery Note / Update Stock invoice returns of the line).
	made_rejected: own production the Finish Work Order made straight into a
	rejected warehouse; it is not in ready (team feedback 10, 3.1: PEN-WO-00660
	rows 2 and 4 counted as Ready and QC Accepted, QC Rejected 0).
	line_dispatch: the whole line's dispatch, when dispatch is one batch row's.

	A return comes off Dispatched (it is not delivered). It used to stay in
	QC Accepted, so RFD rose by the returned weight though the stock sits in
	Rejected, not reserved to the order (MU-SO26-00649: RFD -0.06 -> 9.94
	after a 10 t return). It now counts as rejected: off Accepted, so RFD is
	unchanged, and Pending To Ready asks for it again (team feedback 7, Q6:
	"Rejected material cannot be counted as delivered").
	"""
	ready_net = (ready - given).floor0()
	reserved_total = reserved + hold_rejected
	rejected_total = rejected + hold_rejected + returned
	if qc:
		accepted = ((accepted_production - given).floor0() + (reserved - reserved_in_qc).floor0() - returned).floor0()
		# Never more than there is: a transfer can weigh a little more than
		# Finish Work Order did (MU-SO26-00509: 18.965 moved, 18.93 made).
		most = (ready_net + reserved_total - rejected_total).floor0()
		accepted = PcQty(min(accepted.pcs, most.pcs), min(accepted.qty, most.qty))
	else:
		accepted = (ready_net + reserved_total - rejected_total).floor0()
	under = (ready_net + reserved_total - accepted - rejected_total).floor0()
	# made_rejected is not in ready_net, so it is already still to make.
	pending = so - ready_net - reserved_total + rejected_total
	pending = capped_by_dispatch(pending, so, dispatch if line_dispatch is None else line_dispatch)
	rfd = accepted - dispatch
	rejected_total = rejected_total + made_rejected
	return {
		"ready_pc": ready_net.pcs,
		"ready_weight": ready_net.qty,
		"reserved_pc": reserved_total.pcs,
		"reserved_weight": reserved_total.qty,
		"qc_accepted_pc": accepted.pcs,
		"clearence": accepted.qty,
		"qc_rejected_pc": rejected_total.pcs,
		"after_clr_rejected": rejected_total.qty,
		"under_inspection_pc": under.pcs,
		"pending_clr": under.qty,
		# Never below 0 (team feedback 11, 2.1, MU-SO26-00566: Ready 618 pcs on
		# a 601 pcs line showed Pending To Ready -17). More ready than ordered
		# is nothing to make; the Total row adds these, so it matches.
		"pending_ready_pc": max(0.0, pending.pcs),
		"pending_ready_weight": max(0.0, pending.qty),
		"rfd_pc": rfd.pcs,
		"rfd": rfd.qty,
		# Not a column: the part of QC Rejected the mill made straight into a
		# rejected warehouse (team feedback 10, 3.1).
		"mill_rejected_pc": made_rejected.pcs,
		"mill_rejected_weight": made_rejected.qty,
	}


def capped_by_dispatch(pending, so, dispatch):
	"""Pending To Ready is never more than the line has left to dispatch.

	Team feedback 10 (7 Dec 2026), point 1: a line delivered from stock not
	made under it (old stock, another order's bars) still showed Pending To
	Ready, so the PO Sheet was 35.819 t above FG Pending To Roll on 10 fully
	dispatched lines (MU-SO26-00401 A 180X180X19: 32 ordered, 35 dispatched,
	19 pending). Pieces are capped only when the line has pieces.

	While pieces are left to send, the weight left is at least their share of
	the order weight: bars sent heavier than ordered must not leave a bar
	still to roll at 0 t (MU-SO26-00401 A 160X160X17: 16 of 17 sent, 6.16 of
	6.121 t, 1 bar = 0.360 t).
	"""
	left = (so - dispatch).floor0()
	pcs = pending.pcs
	left_qty = left.qty
	if so.pcs > 0:
		pcs = min(pending.pcs, left.pcs)
		if left.pcs > 0:
			left_qty = max(left_qty, so.qty * left.pcs / so.pcs)
	return PcQty(pcs, min(pending.qty, left_qty))


def transfer_split(rows, qc_warehouses, rejected_warehouses):
	"""Stock Transfer rows of the line's own stock, split by what they did:
	(accepted from QC, rejected, rejected after it had left QC).

	Accepted is net: stock moved back from a good warehouse into QC is under
	inspection again (MU-SO26-00434: made into Finished Goods, moved to QC,
	then accepted back)."""
	accepted, rejected, rejected_late = ZERO, ZERO, ZERO
	for r in rows or []:
		amount = PcQty(r.get("pieces"), r.get("qty"))
		source, target = r.get("source_warehouse"), r.get("target_warehouse")
		if target in rejected_warehouses:
			rejected = rejected + amount
			if source not in qc_warehouses:
				rejected_late = rejected_late + amount
		elif source in qc_warehouses and target not in qc_warehouses:
			accepted = accepted + amount
		elif target in qc_warehouses and source not in qc_warehouses and source not in rejected_warehouses:
			accepted = accepted - amount
	return accepted, rejected, rejected_late


def reservation_split(sre_rows, qc_warehouses, rejected_warehouses=()):
	"""(reserved, reserved_in_qc) of a line's free-stock reservations.

	Each row: reserved_qty, pieces, warehouse, from_voucher_type. Delivered
	reservations keep counting: the stock was reserved for the line. A
	reservation in a rejected warehouse does not count."""
	reserved, in_qc = ZERO, ZERO
	for r in sre_rows or []:
		if not is_reserved_source(r.get("from_voucher_type")) or r.get("warehouse") in rejected_warehouses:
			continue
		amount = PcQty(r.get("pieces"), r.get("reserved_qty"))
		reserved = reserved + amount
		if r.get("warehouse") in qc_warehouses:
			in_qc = in_qc + amount
	return reserved, in_qc
