# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""One-time: close the open Work Orders of Sales Orders that are already Closed
(team feedback 7, answer Q3, 3 Dec 2026).

"If a sale order is closed, its pending Work Orders should be closed." From
now on closing an order does that (utils/close_sales_order.py). Orders closed
before kept their Work Orders open: on the 2 Dec production copy 913 Work
Orders (860 In Process, 53 Not Started) on Closed orders, 1,763 t never made,
showing as pending production in Finish Work Order and as planned qty.

Each is closed through ERPNext's own Work Order close: what was made stays,
the unmade balance drops; the order line's Work Order qty and pieces are
recounted. Each order gets a comment listing its Work Orders.
"""

import frappe


def execute():
	from madhav.madhav.utils.close_sales_order import close_work_orders_of_closed_orders

	out = close_work_orders_of_closed_orders(dry_run=False)
	print(
		f"close_work_orders_of_closed_orders: {out.work_orders} Work Orders on {out.orders} Closed orders "
		f"closed ({out.by_status}), {out.not_made_qty} t not made dropped"
	)
