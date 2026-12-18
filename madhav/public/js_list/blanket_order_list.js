// Team item 8 (16 Dec 2026): On Hold / Closed Blanket Orders show their status.
frappe.listview_settings["Blanket Order"] = Object.assign(frappe.listview_settings["Blanket Order"] || {}, {
    add_fields: ["madhav_status", "docstatus"],
    get_indicator(doc) {
        if (doc.docstatus === 1 && doc.madhav_status === "On Hold") {
            return [__("On Hold"), "orange", "madhav_status,=,On Hold"];
        }
        if (doc.docstatus === 1 && doc.madhav_status === "Closed") {
            return [__("Closed"), "gray", "madhav_status,=,Closed"];
        }
    },
});
