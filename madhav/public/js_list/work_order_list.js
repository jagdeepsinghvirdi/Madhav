frappe.listview_settings["Work Order"] = {
	add_fields: [
		"bom_no",
		"status",
		"sales_order",
		"qty",
		"produced_qty",
		"expected_delivery_date",
		"planned_start_date",
		"planned_end_date",
	],

	filters: [["status", "!=", "Stopped"]],

	get_indicator: function (doc) {
		if (doc.status === "Submitted") {
			return [__("Not Started"), "orange", "status,=,Submitted"];
		}

		return [
			__(doc.status),
			{
				Draft: "red",
				Stopped: "red",
				"Not Started": "red",
				"In Process": "orange",
				Completed: "green",
				Closed: "gray",
				Cancelled: "gray",
			}[doc.status],
			"status,=," + doc.status,
		];
	},

	refresh(listview) {
		// List and report view both call this on every refresh: add the action once.
		if (listview.close_action_added) return;
		listview.close_action_added = true;

		// MAD-221: close each selected Work Order as the form's Status > Close does.
		// (Actions > Edit > Status = Closed is refused by ERPNext: a bulk edit is not Close.)
		listview.page.add_action_item(__("Close selected"), () => {
			const names = listview.get_checked_items(true);
			if (!names.length) {
				frappe.msgprint(__("Please select at least one Work Order."));
				return;
			}

			const message =
				(names.length === 1
					? __("Close 1 selected Work Order?")
					: __("Close {0} selected Work Orders?", [names.length])) +
				"<br>" +
				__("Once a Work Order is Closed it can't be resumed. Work Orders that can't be closed are skipped and listed.");

			frappe.confirm(message, () => {
				frappe.call({
					method: "madhav.madhav.utils.close_work_orders.close_selected",
					args: { names: names },
					freeze: true,
					freeze_message: __("Closing Work Orders"),
					callback(r) {
						const out = r.message || {};
						if (out.queued || out.already_running) {
							frappe.msgprint({
								title: __("Close selected Work Orders"),
								indicator: "blue",
								message: out.already_running
									? __("These {0} Work Orders are already being closed in the background.", [out.count])
									: __("Closing {0} Work Orders in the background. You will get a message with the result when it is done.", [out.count]),
							});
						} else {
							frappe.msgprint({
								title: __("Close selected Work Orders"),
								indicator: (out.skipped || []).length ? "orange" : "green",
								message: out.summary,
							});
						}
						listview.clear_checked_items && listview.clear_checked_items();
						listview.refresh();
					},
				});
			});
		});
	},
};
