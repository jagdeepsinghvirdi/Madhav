# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-151: free the reserved weight above each order line's need (team answer 10 Dec 2026: "Free the extra").

The team's list (9 Dec 02:30) has 245 lines where more is reserved than the line still needs
(ordered - delivered), mostly from double uploads. Each line keeps reserved exactly what it still
needs; the rest is released, newest reservation first, and a part batch keeps its bars pro rata.
Every release goes in the Reservation Release Log (reason "Cleanup") and the order gets a comment.

No stock or accounts entry is made: the freed weight stays in its warehouse as free stock.
A line is skipped (and printed) if its order is Closed/Completed now, if it is no longer the listed
item, or if its extra is not what the list says. Running it again changes nothing.
Same logic as the rehearsed step `mad151` (Madhav ERP notes, tools/golive/fb12/steps.py).
"""

import frappe
from frappe.utils import cint, flt

EPS = 0.0005

# (Sales Order, line no., item, extra on the list in t)
LINES = (
	("MU-SO26-00423", 20, "FG001386", 0.72),
	("MU-SO26-00502", 17, "FG000985", 0.85),
	("MU-SO26-00536", 11, "FG001377", 0.4),
	("MU-SO26-00596", 1, "FG001624", 2.717),
	("MU-SO26-00431", 58, "FG001109", 0.22),
	("MU-SO26-00554", 10, "FG003190", 4.015),
	("MU-SO26-00691", 2, "FG000360", 0.19),
	("MU-SO26-00600", 2, "FG001120", 1.357),
	("MU-SO26-00520", 229, "FG000560", 0.225),
	("MU-SO26-00307", 12, "FG000693", 7.1),
	("MU-SO26-00536", 12, "FG001377", 3.34),
	("MU-SO26-00590", 4, "FG000949", 7.175),
	("MU-SO26-00543", 7, "FG000693", 1.22),
	("MU-SO26-00431", 21, "FG001109", 0.312),
	("MU-SO26-00596", 2, "FG001624", 1.954),
	("MU-SO26-00510", 64, "FG000520", 0.287),
	("MU-SO26-00654", 1, "FG000408", 0.127),
	("MU-SO26-00431", 59, "FG001318", 0.389),
	("MU-SO26-00584", 89, "FG000503", 0.289),
	("MU-SO26-00520", 227, "FG003776", 0.074),
	("MU-SO26-00613", 29, "FG000873", 0.162),
	("MU-SO26-00613", 44, "FG001329", 0.459),
	("MU-SO26-00587", 4, "FG000949", 3.53),
	("MU-SO26-00594", 2, "FG002268", 1.07),
	("MU-SO26-00630", 3, "FG000474", 0.44),
	("MU-SO26-00442", 17, "FG000521", 0.494),
	("MU-SO26-00608", 3, "FG002250", 0.499),
	("MU-SO26-00482", 3, "FG002791", 1.62),
	("MU-SO26-00594", 15, "FG000863", 0.34),
	("MU-SO26-00674", 5, "FG001320", 0.963),
	("MU-SO26-00654", 41, "FG000436", 0.118),
	("MU-SO26-00502", 14, "FG001061", 0.615),
	("MU-SO26-00632", 10, "FG001377", 0.51),
	("MU-SO26-00625", 14, "FG000693", 0.218),
	("MU-SO26-00407", 10, "FG001061", 0.44),
	("MU-SO26-00423", 14, "FG002537", 0.917),
	("MU-SO26-00402", 6, "FG001052", 0.33),
	("MU-SO26-00654", 43, "FG000455", 0.899),
	("MU-SO26-00442", 6, "FG000977", 0.297),
	("MU-SO26-00402", 8, "FG001109", 0.224),
	("MU-SO26-00420", 20, "FG001033", 3.094),
	("MU-SO26-00597", 8, "FG000997", 0.646),
	("MU-SO26-00584", 104, "FG001016", 0.67),
	("MU-SO26-00584", 94, "FG000522", 0.161),
	("MU-SO26-00536", 6, "FG001605", 1.025),
	("MU-SO26-00639-1", 5, "FG000531", 0.92),
	("MU-SO26-00409", 3, "FG000484", 0.503),
	("MU-SO26-00407", 8, "FG001118", 1.49),
	("MU-SO26-00589", 3, "FG003769", 1.937),
	("MU-SO26-00423", 12, "FG000949", 0.61),
	("MU-SO26-00439", 1, "FG002240", 2),
	("MU-SO26-00409", 7, "FG000493", 0.32),
	("MU-SO26-00574", 15, "FG000635", 0.168),
	("MU-SO26-00613", 12, "FG000693", 0.382),
	("MU-SO26-00630", 2, "FG000569", 0.355),
	("MU-SO26-00654", 10, "FG000902", 0.039),
	("MU-SO26-00479", 3, "FG002537", 1.753),
	("MU-SO26-00654", 37, "FG000417", 0.132),
	("MU-SO26-00578", 1, "FG002268", 0.616),
	("MU-SO26-00625", 16, "FG000655", 0.546),
	("MU-SO26-00597", 69, "FG000978", 0.36),
	("MU-SO26-00584", 119, "FG003776", 0.492),
	("MU-SO26-00625", 7, "FG000446", 0.202),
	("MU-SO26-00574", 66, "FG001718", 1.346),
	("MU-SO26-00597", 25, "FG000560", 0.126),
	("MU-SO26-00520", 204, "FG001434", 0.611),
	("MU-SO26-00543", 10, "FG000560", 0.645),
	("MU-SO26-00520", 73, "FG000484", 0.424),
	("MU-SO26-00442", 35, "FG000240", 0.148),
	("MU-SO26-00431", 8, "FG000311", 0.279),
	("MU-SO26-00420", 43, "FG001014", 0.313),
	("MU-SO26-00594", 11, "FG000835", 0.616),
	("MU-SO26-00594", 12, "FG000835", 0.175),
	("MU-SO26-00597", 19, "FG000873", 0.372),
	("MU-SO26-00594", 6, "FG000241", 0.229),
	("MU-SO26-00510", 61, "FG000558", 0.2),
	("MU-SO26-00409", 1, "FG000484", 0.15),
	("MU-SO26-00442", 22, "FG000407", 0.443),
	("MU-SO26-00502", 13, "FG001061", 0.975),
	("MU-SO26-00442", 24, "FG000312", 0.584),
	("MU-SO26-00467", 1, "FG003868", 0.485),
	("MU-SO26-00543", 6, "FG000902", 0.35),
	("MU-SO26-00442", 7, "FG000977", 0.262),
	("MU-SO26-00613", 46, "FG001386", 0.725),
	("MU-SO26-00482", 6, "FG003791", 0.244),
	("MU-SO26-00520", 162, "FG000493", 0.253),
	("MU-SO26-00514", 2, "FG001434", 0.676),
	("MU-SO26-00654", 3, "FG000446", 0.1),
	("MU-SO26-00574", 17, "FG000635", 0.883),
	("MU-SO26-00442", 2, "FG001015", 0.318),
	("MU-SO26-00412", 12, "FG003822", 1.11),
	("MU-SO26-00625", 12, "FG000522", 0.085),
	("MU-SO26-00625", 15, "FG000655", 0.19),
	("MU-SO26-00420", 25, "FG001109", 1.71),
	("MU-SO26-00520", 151, "FG000569", 0.965),
	("MU-SO26-00584", 122, "FG003782", 0.174),
	("MU-SO26-00609", 12, "FG002240", 0.458),
	("MU-SO26-00532", 33, "FG000241", 0.695),
	("MU-SO26-00502", 11, "FG001118", 0.07),
	("MU-SO26-00519", 5, "FG000873", 0.263),
	("MU-SO26-00613", 33, "FG000987", 0.143),
	("MU-SO26-00420", 18, "FG001014", 0.362),
	("MU-SO26-00574", 7, "FG000492", 0.111),
	("MU-SO26-00584", 120, "FG003782", 0.12),
	("MU-SO26-00520", 77, "FG000503", 0.421),
	("MU-SO26-00598", 12, "FG000978", 0.26),
	("MU-SO26-00536", 8, "FG001415", 0.11),
	("MU-SO26-00482", 9, "FG003794", 0.107),
	("MU-SO26-00442", 37, "FG000240", 0.404),
	("MU-SO26-00520", 78, "FG000503", 0.442),
	("MU-SO26-00597", 22, "FG000693", 0.33),
	("MU-SO26-00442", 1, "FG001015", 0.333),
	("MU-SO26-00442", 4, "FG000977", 0.381),
	("MU-SO26-00641", 14, "FG000559", 0.234),
	("MU-SO26-00597", 80, "FG000241", 0.093),
	("MU-SO26-00609", 5, "FG002250", 0.398),
	("MU-SO26-00420", 19, "FG001033", 0.335),
	("MU-SO26-00442", 23, "FG000331", 0.656),
	("MU-SO26-00625", 10, "FG000522", 0.235),
	("MU-SO26-00639-1", 6, "FG000531", 0.517),
	("MU-SO26-00420", 13, "FG000976", 1.009),
	("MU-SO26-00594", 10, "FG000645", 0.25),
	("MU-SO26-00543", 12, "FG000560", 0.305),
	("MU-SO26-00584", 87, "FG000503", 0.401),
	("MU-SO26-00459", 3, "FG003792", 0.495),
	("MU-SO26-00613", 11, "FG000693", 0.182),
	("MU-SO26-00442", 39, "FG000164", 0.247),
	("MU-SO26-00536", 1, "FG001719", 1.565),
	("MU-SO26-00409", 2, "FG000484", 0.512),
	("MU-SO26-00532", 18, "FG000902", 0.996),
	("MU-SO26-00520", 90, "FG000522", 0.302),
	("MU-SO26-00520", 211, "FG001757", 1.71),
	("MU-SO26-00442", 16, "FG000559", 0.123),
	("MU-SO26-00431", 7, "FG000311", 0.532),
	("MU-SO26-00598", 6, "FG000569", 0.065),
	("MU-SO26-00597", 12, "FG000978", 0.139),
	("MU-SO26-00495", 1, "FG002731", 0.203),
	("MU-SO26-00442", 40, "FG000164", 0.212),
	("MU-SO26-00574", 28, "FG000844", 0.679),
	("MU-SO26-00613", 49, "FG001386", 0.315),
	("MU-SO26-00520", 80, "FG000503", 0.271),
	("MU-SO26-00574", 73, "FG000701", 0.092),
	("MU-SO26-00584", 118, "FG003776", 0.176),
	("MU-SO26-00536", 9, "FG001415", 0.09),
	("MU-SO26-00599", 14, "FG000978", 0.735),
	("MU-SO26-00442", 31, "FG000320", 0.037),
	("MU-SO26-00520", 76, "FG000484", 0.132),
	("MU-SO26-00437", 1, "FG003791", 0.32),
	("MU-SO26-00442", 10, "FG000730", 0.158),
	("MU-SO26-00520", 74, "FG000484", 0.124),
	("MU-SO26-00587", 1, "FG003869", 2.556),
	("MU-SO26-00409", 6, "FG000493", 0.11),
	("MU-SO26-00442", 5, "FG000977", 0.614),
	("MU-SO26-00474", 4, "FG003092", 0.155),
	("MU-SO26-00532", 16, "FG000864", 0.832),
	("MU-SO26-00584", 117, "FG003776", 0.178),
	("MU-SO26-00613", 37, "FG001063", 0.086),
	("MU-SO26-00442", 19, "FG000445", 0.742),
	("MU-SO26-00566", 7, "FG002731", 3.928),
	("MU-SO26-00613", 18, "FG000417", 0.108),
	("MU-SO26-00625", 11, "FG000522", 0.197),
	("MU-SO26-00474", 5, "FG003110", 0.175),
	("MU-SO26-00502", 12, "FG001061", 0.13),
	("MU-SO26-00520", 208, "FG001453", 0.64),
	("MU-SO26-00482", 1, "FG003787", 0.091),
	("MU-SO26-00626", 2, "FG001166", 0.009),
	("MU-SO26-00420", 34, "FG001014", 0.486),
	("MU-SO26-00442", 15, "FG000559", 0.157),
	("MU-SO26-00567", 3, "FG003791", 0.177),
	("MU-SO26-00574", 23, "FG000654", 0.151),
	("MU-SO26-00614", 36, "FG001168", 0.005),
	("MU-SO26-00423", 11, "FG002268", 0.468),
	("MU-SO26-00520", 88, "FG000522", 0.138),
	("MU-SO26-00442", 32, "FG000320", 0.113),
	("MU-SO26-00626", 3, "FG001166", 0.297),
	("MU-SO26-00584", 72, "FG000484", 0.072),
	("MU-SO26-00603", 2, "FG003867", 0.445),
	("MU-SO26-00407", 9, "FG001061", 0.14),
	("MU-SO26-00519", 7, "FG001120", 0.154),
	("MU-SO26-00532", 17, "FG000902", 0.544),
	("MU-SO26-00575", 2, "FG002295", 0.39),
	("MU-SO26-00554", 1, "FG003791", 0.195),
	("MU-SO26-00567", 10, "FG002731", 0.032),
	("MU-SO26-00431", 38, "FG000311", 0.073),
	("MU-SO26-00519", 3, "FG000531", 0.043),
	("MU-SO26-00542", 2, "FG000569", 0.055),
	("MU-SO26-00420", 31, "FG000976", 0.283),
	("MU-SO26-00574", 43, "FG000483", 0.083),
	("MU-SO26-00597", 71, "FG000978", 0.062),
	("MU-SO26-00641", 44, "FG000416", 0.392),
	("MU-SO26-00423", 17, "FG002240", 0.24),
	("MU-SO26-00495", 2, "FG003791", 0.098),
	("MU-SO26-00639-1", 2, "FG000455", 0.07),
	("MU-SO26-00420", 26, "FG001109", 0.333),
	("MU-SO26-00613", 30, "FG000873", 0.011),
	("MU-SO26-00609", 3, "FG002250", 0.094),
	("MU-SO26-00641", 6, "FG000730", 0.014),
	("MU-SO26-00479", 1, "FG002537", 1.021),
	("MU-SO26-00557", 3, "FG003792", 0.204),
	("MU-SO26-00545", 2, "FG002250", 0.132),
	("MU-SO26-00574", 10, "FG000502", 0.084),
	("MU-SO26-00564", 1, "FG002250", 0.115),
	("MU-SO26-00565", 4, "FG003820", 0.04),
	("MU-SO26-00590", 1, "FG003869", 0.213),
	("MU-SO26-00597", 10, "FG000978", 0.036),
	("MU-SO26-00613", 27, "FG000873", 0.004),
	("MU-SO26-00401", 17, "FG001244", 0.025),
	("MU-SO26-00407", 13, "FG000605", 0.065),
	("MU-SO26-00639-1", 4, "FG000455", 0.033),
	("MU-SO26-00420", 30, "FG000976", 0.082),
	("MU-SO26-00431", 39, "FG000311", 0.008),
	("MU-SO26-00307", 52, "FG000911", 0.001),
	("MU-SO26-00401", 8, "FG001149", 0.028),
	("MU-SO26-00401", 9, "FG001149", 0.028),
	("MU-SO26-00431", 22, "FG001318", 0.012),
	("MU-SO26-00586", 13, "FG001149", 0.031),
	("MU-SO26-00614", 21, "FG001168", 0.004),
	("MU-SO26-00621", 2, "FG001185", 0.095),
	("MU-SO26-00626", 7, "FG001185", 0.006),
	("MU-SO26-00412", 7, "FG003867", 0.155),
	("MU-SO26-00482", 8, "FG003792", 0.047),
	("MU-SO26-00626", 8, "FG001185", 0.005),
	("MU-SO26-00407", 14, "FG000605", 0.025),
	("MU-SO26-00407", 4, "FG001327", 0.125),
	("MU-SO26-00442", 29, "FG000160", 0.03),
	("MU-SO26-00543", 1, "FG001320", 0.005),
	("MU-SO26-00565", 2, "FG003822", 0.025),
	("MU-SO26-00597", 9, "FG000978", 0.019),
	("MU-SO26-00412", 6, "FG003822", 0.075),
	("MU-SO26-00502", 15, "FG001061", 0.01),
	("MU-SO26-00520", 68, "FG000484", 0.016),
	("MU-SO26-00520", 75, "FG000484", 0.021),
	("MU-SO26-00584", 79, "FG000493", 0.004),
	("MU-SO26-00614", 3, "FG000427", 0.039),
	("MU-SO26-00614", 38, "FG001320", 0.007),
	("MU-SO26-00625", 9, "FG000522", 0.002),
	("MU-SO26-00641", 3, "FG000863", 0.007),
	("MU-SO26-00520", 209, "FG001453", 0.011),
	("MU-SO26-00542", 4, "FG000531", 0.005),
	("MU-SO26-00574", 38, "FG000644", 0.001),
	("MU-SO26-00625", 19, "FG000930", 0.003),
	("MU-SO26-00632", 5, "FG001329", 0.006),
	("MU-SO26-00529", 4, "FG002541", 0.035),
	("MU-SO26-00543", 4, "FG001111", 0.005),
	("MU-SO26-00609", 9, "FG002250", 0.003),
)


def open_sres(so_detail):
	return frappe.get_all(
		"Stock Reservation Entry",
		filters={"voucher_type": "Sales Order", "voucher_detail_no": so_detail, "docstatus": 1,
			"status": ["not in", ["Delivered", "Cancelled"]]},
		fields=["name", "reserved_qty", "delivered_qty", "creation"],
		order_by="creation desc",
	)


def open_entries(sre_name):
	out = []
	for e in frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": sre_name, "parenttype": "Stock Reservation Entry"},
		fields=["name", "batch_no", "qty", "delivered_qty", "pieces"], order_by="idx desc",
	):
		open_qty = flt(e.qty) - flt(e.delivered_qty)
		if e.batch_no and open_qty > EPS:
			e.open_qty = flt(open_qty, 6)
			out.append(e)
	return out


def execute():
	from madhav.doc_events.delivery_note import _release_leftover_on_sre
	from madhav.madhav.utils.reservation_release_log import CLEANUP, cancelled_reservation_record, log_releases

	done, freed_total, skipped = 0, 0.0, []
	for so, line, item, listed in LINES:
		key = f"{so} line {line}"
		li = frappe.db.get_value("Sales Order Item", {"parent": so, "idx": line},
			["name", "item_code", "stock_qty", "delivered_qty", "conversion_factor"], as_dict=True)
		if not li or li.item_code != item:
			skipped.append((key, "line not found or another item"))
			continue
		status = frappe.db.get_value("Sales Order", so, "status")
		if status in ("Closed", "Completed"):
			skipped.append((key, f"order is {status} now"))
			continue
		sres = open_sres(li.name)
		held = sum(flt(s.reserved_qty) - flt(s.delivered_qty) for s in sres)
		need = flt(li.stock_qty) - flt(li.delivered_qty) * flt(li.conversion_factor or 1)
		extra = flt(min(held - need, held), 6)
		if extra <= EPS:
			skipped.append((key, "nothing above the need any more"))
			continue
		if abs(extra - flt(listed)) > 0.001:
			skipped.append((key, f"changed: {flt(extra, 3)} t extra now, {listed} t on the list"))
			continue
		left = extra
		records = []
		for s in sres:
			if left <= EPS:
				break
			keep = {}
			for e in open_entries(s.name):  # newest batch row first
				if left <= EPS:
					keep[e.name] = (flt(e.qty), None)
				elif e.open_qty <= left + EPS:
					left -= e.open_qty  # the whole open part goes
				else:
					new_qty = flt(e.qty) - left
					keep[e.name] = (flt(new_qty, 6), cint(round(flt(e.pieces) * new_qty / flt(e.qty))))
					left = 0
			if not keep and flt(s.delivered_qty) <= EPS:
				records.append(cancelled_reservation_record(s.name))
				doc = frappe.get_doc("Stock Reservation Entry", s.name)
				doc.flags.ignore_permissions = True
				doc.cancel()
			else:
				records.append(_release_leftover_on_sre(s.name, keep=keep))
		log_releases([r for r in records if r], "Sales Order", so, CLEANUP)
		freed = flt(extra - left, 3)
		frappe.get_doc({
			"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Sales Order", "reference_name": so,
			"content": f"MAD-151 clean-up: line {line} ({item}) held {flt(held, 3)} t for {flt(need, 3)} t still "
				f"to deliver; {freed} t above the need was freed (team answer 10 Dec).",
		}).insert(ignore_permissions=True)
		freed_total += freed
		done += 1
	print(f"MAD-151: {done} lines freed, {flt(freed_total, 3)} t; skipped {len(skipped)}")
	for key, why in skipped:
		print(f"  skipped {key}: {why}")
