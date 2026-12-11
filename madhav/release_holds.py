# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""What the live release of Dec 2026 holds back (team feedback 12, 10 Dec).

The team passed the round 4 work on demo, but asked to change four things.
Those changes are being built on demo, so live keeps today's behaviour for
them until the team has tested the new version. Same idea as the 5 Dec hold
(6a9e194). Revert the commit that adds this file when feature/round4 goes to
main with the reversals.

* HOLD_QC_STOCK_UPLOAD (MAD-147): Stock Upload reserves rows on a QC line
  directly, and the order's Reserve button does not refuse a QC line (as on
  live today). The team wants Stock Upload without QC and Reserve to send the
  stock to QC.
* HOLD_ASSORTED_RANGE (MAD-181): no 10-12 m / 5-7 m range on F/L and T/L
  lines. Reserve on such a line still takes nothing by itself: the list opens
  with every length to tick (the team: "selection should only be by
  selection").
* HOLD_FWO_EXACT_LENGTH (MAD-182, Q9-1b): the Finish Work Order and the
  order's own production reservation use the Sales Order length ± 2 m, as on
  live today, not the exact length.
* HOLD_WEIGHT_LOCK (MAD-187 / 188 / 198, Q9-3): Actual Ready Qty can be typed
  again and the PO Sheet's Ready Qty is that weight, as on live today.
"""

HOLD_QC_STOCK_UPLOAD = True
HOLD_ASSORTED_RANGE = True
HOLD_FWO_EXACT_LENGTH = True
HOLD_WEIGHT_LOCK = True
