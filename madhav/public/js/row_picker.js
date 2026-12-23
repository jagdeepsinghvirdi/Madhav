// Team feedback 23 (24 Dec 2026, points 2 and 9): one dialog to pick rows of other documents, used by
// Purchase Receipt > Get Items From > Material Request and Material Request > Get Items From > Sales Order.
// A filter box under each column heading narrows the rows as you type; ticked rows stay ticked when the
// filters change. All rows are fetched at once, so the filters search every row and not only those shown.
//
// opts: title, fields (dialog fields above the table), columns [{key, label, type, width, html}], key,
//       fetch(values) -> Promise of rows, note(rows), action(keys, dialog), empty
frappe.provide("madhav");

madhav.row_picker = function (opts) {
    const PAGE = 200;
    const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
    const selected = new Map();
    let rows = [];
    let limit = PAGE;
    let timer = null;
    let request = 0;

    const text = (row, c) => {
        const v = row[c.key];
        if (c.type === "Date") return v ? frappe.datetime.str_to_user(v) : "";
        if (c.type === "Int") return String(cint(v));
        if (c.type === "Float") return String(flt(v, 3));
        if (c.type === "Check") return cint(v) ? __("Yes") : __("No");
        return v == null ? "" : String(v);
    };
    const right = (c) => (["Int", "Float"].includes(c.type) ? ' class="text-right"' : "");

    const d = new frappe.ui.Dialog({
        title: opts.title,
        size: "extra-large",
        fields: [
            ...(opts.fields || []).map((df) => ({ ...df, change: () => reload() })),
            { fieldtype: "Section Break" },
            { fieldtype: "HTML", fieldname: "rows_html" },
        ],
        primary_action_label: __("Get Items"),
        primary_action() {
            if (!selected.size) {
                frappe.msgprint(__("Tick the rows to add first."));
                return;
            }
            opts.action(Array.from(selected.keys()), d, Array.from(selected.values()));
        },
    });
    d.$wrapper.find(".modal-dialog").css({ "max-width": "min(1400px, 96vw)", width: "96vw" });

    const $area = d.fields_dict.rows_html.$wrapper.html(`
        <div class="madhav-picker">
            <div class="flex justify-between align-center" style="gap:12px;margin-bottom:8px">
                <div class="madhav-picker-count text-muted small"></div>
                <label class="small" style="margin:0"><input type="checkbox" class="madhav-picker-only"> ${__("Show only ticked rows")}</label>
            </div>
            <div style="max-height:55vh;overflow:auto;border:1px solid var(--border-color);border-radius:6px">
                <table class="table table-condensed" style="margin:0;font-size:13px">
                    <thead style="position:sticky;top:0;background:var(--card-bg,#fff);z-index:1">
                        <tr><th style="width:32px"><input type="checkbox" class="madhav-picker-all" title="${__("Tick every row that matches the filters")}"></th>
                            ${opts.columns.map((c) => `<th${right(c)} style="min-width:${c.width || 90}px;white-space:nowrap">${esc(c.label)}</th>`).join("")}</tr>
                        <tr><th></th>${opts.columns.map((c) => `<th style="padding:2px 4px"><input type="text" class="form-control input-xs madhav-picker-filter"
                            data-key="${c.key}" placeholder="${__("Filter")}" aria-label="${esc(__("Filter {0}", [c.label]))}"></th>`).join("")}</tr>
                    </thead><tbody></tbody>
                </table>
            </div>
            <div class="text-center" style="margin-top:8px"><button class="btn btn-default btn-xs madhav-picker-more">${__("Show more")}</button></div>
            <div class="madhav-picker-selected" style="margin-top:8px"></div>
        </div>`);

    // every word typed must be in the column; ">5", "<=6" and "5:12" work on numbers, as in the reports
    function matches(row, c, typed) {
        const value = text(row, c);
        if (["Int", "Float"].includes(c.type)) {
            const range = typed.match(/^(-?[\d.]+)\s*:\s*(-?[\d.]+)$/);
            const number = flt(row[c.key], 3);
            if (range) return number >= flt(range[1]) && number <= flt(range[2]);
            const compare = typed.match(/^(>=|<=|>|<|=)\s*(-?[\d.]+)$/);
            if (compare) {
                const n = flt(compare[2]);
                return { ">": number > n, "<": number < n, ">=": number >= n, "<=": number <= n, "=": number === n }[compare[1]];
            }
            return value.startsWith(typed);
        }
        const low = value.toLowerCase();
        return typed.toLowerCase().split(/\s+/).every((word) => low.includes(word));
    }

    function filtered() {
        const filters = [];
        $area.find(".madhav-picker-filter").each(function () {
            const typed = ($(this).val() || "").trim();
            if (typed) filters.push([opts.columns.find((c) => c.key === $(this).attr("data-key")), typed]);
        });
        const from = $area.find(".madhav-picker-only").prop("checked") ? Array.from(selected.values()) : rows;
        return from.filter((row) => filters.every(([c, typed]) => matches(row, c, typed)));
    }

    function render() {
        const found = filtered();
        const shown = found.slice(0, limit);
        $area.find("tbody").html(
            shown.length
                ? shown.map((row) => `<tr><td><input type="checkbox" class="madhav-picker-row" data-key="${esc(row[opts.key])}" ${selected.has(row[opts.key]) ? "checked" : ""}></td>
                    ${opts.columns.map((c) => `<td${right(c)}>${c.html ? c.html(row, esc) : esc(text(row, c))}</td>`).join("")}</tr>`).join("")
                : `<tr><td colspan="${opts.columns.length + 1}" class="text-muted text-center" style="padding:24px">${rows.length ? __("No row matches these filters.") : opts.empty}</td></tr>`
        );
        $area.find(".madhav-picker-count").text(__("{0} of {1} rows shown, {2} match the filters", [shown.length, rows.length, found.length]));
        $area.find(".madhav-picker-more").toggle(found.length > shown.length);
        $area.find(".madhav-picker-all").prop("checked", found.length > 0 && found.every((row) => selected.has(row[opts.key])));
        render_selected();
    }

    function render_selected() {
        const ticked = Array.from(selected.values());
        $area.find(".madhav-picker-selected").html(
            ticked.length ? `<b>${opts.note(ticked)}</b> <a class="madhav-picker-clear small">${__("Untick all")}</a>` : `<span class="text-muted">${__("Nothing ticked yet.")}</span>`
        );
        d.set_primary_action(ticked.length ? __("Get Items ({0})", [ticked.length]) : __("Get Items"), d.primary_action);
    }

    $area.on("input", ".madhav-picker-filter", () => {
        limit = PAGE;
        render();
    });
    // Enter in a filter box must not add the rows
    $area.on("keydown", ".madhav-picker-filter", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            e.stopPropagation();
        }
    });
    $area.on("change", ".madhav-picker-only", render);
    $area.on("click", ".madhav-picker-more", () => {
        limit += PAGE;
        render();
    });
    $area.on("click", ".madhav-picker-clear", () => {
        selected.clear();
        render();
    });
    $area.on("change", ".madhav-picker-all", function () {
        const on = $(this).prop("checked");
        filtered().forEach((row) => (on ? selected.set(row[opts.key], row) : selected.delete(row[opts.key])));
        render();
    });
    $area.on("change", ".madhav-picker-row", function () {
        const key = $(this).attr("data-key");
        const row = rows.find((r) => r[opts.key] === key);
        if ($(this).prop("checked") && row) selected.set(key, row);
        else selected.delete(key);
        render_selected();
    });

    function reload() {
        clearTimeout(timer);
        timer = setTimeout(load, 250);
    }

    function load() {
        const mine = ++request;
        opts.fetch(d.get_values(true) || {}).then((result) => {
            if (mine !== request) return; // an older answer that came late
            rows = result || [];
            limit = PAGE;
            render();
        });
    }

    // start in the first column filter: a Link field in focus opens its list over the rows
    d.focus_on_first_input = () => $area.find(".madhav-picker-filter").first().trigger("focus");
    d.show();
    load();
    return d;
};
