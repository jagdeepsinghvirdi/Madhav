# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""One-time: close the open Work Orders of Sales Orders that are Completed or
To Bill (team feedback 7, decision of 3 Dec 2026).

close_work_orders_of_closed_orders closed the open Work Orders of Closed
orders only. An order that is Completed or To Bill has nothing left to
deliver, so nothing is left to make either. On the 2 Dec production copy:
MFG-WO-2026-03884 (MU-SO26-00458, Completed) and MFG-WO-2026-05142
(MU-SO26-00593, To Bill).

Same path as the Closed ones: ERPNext's own Work Order close, what was made
stays, the unmade balance drops; the order line's Work Order qty and pieces
are recounted. Each order gets a comment listing its Work Orders.
"""

import frappe


def execute():
	from madhav.madhav.utils.close_sales_order import close_work_orders_of_delivered_orders

	out = close_work_orders_of_delivered_orders(dry_run=False)
	print(
		f"close_work_orders_of_delivered_orders: {out.work_orders} Work Orders on {out.orders} "
		f"Completed / To Bill orders closed ({out.by_status}), {out.not_made_qty} t not made dropped"
	)
