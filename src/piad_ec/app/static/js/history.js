// Inspection history: GET /inspections with filters (outcome, category, source type, edge-only / escalated, time
// range, id / filename search) and paging. Filters live in the URL (#/history?outcome=REJECT&...). New decisions are
// announced in a bar ("N new") instead of shifting rows while the user reads; nothing is inserted twice.
// Rows can be selected for export (CSV or ZIP with images and heatmaps) or deletion (confirmed; POST /data/delete).
import * as api from "./api.js";
import * as C from "./components.js";
import { OUTCOME_LABEL, OUTCOMES, badge, confirmDialog, el, empty, fmtBytes, fmtMs, fmtNum, fmtScore, fmtTime, icon, shortId, sourceLabel, toast } from "./ui.js";

const PAGE = 50;
const FIELDS = ["outcome", "category", "source_type", "route", "since", "until", "q"];

const toIso = (local) => (local ? new Date(local + "Z").toISOString() : undefined);        // inputs are UTC
const toLocal = (iso) => (iso ? iso.slice(0, 16) : "");

export function download(href) {                     // start a browser download without leaving the page
  const a = el("a", { href, download: "" });
  document.body.appendChild(a); a.click(); a.remove();
}

export async function deleteInspections(ids, { what } = {}) {
  const n = ids.length;
  const ok = await confirmDialog({
    title: `Delete ${n} inspection${n > 1 ? "s" : ""}?`, danger: true, confirmText: "Delete permanently", type: "delete",
    body: [`${what || `The selected inspection${n > 1 ? "s" : ""}`} will be removed with ${n > 1 ? "their" : "its"} stored image, thumbnail and heatmaps. This cannot be undone.`,
      "A record of the deletion (who, when, how many, which outcomes) is kept in the audit log. Model files, the dataset and demo folders are never touched."],
  });
  if (!ok) return null;
  const r = await api.post("/data/delete", { item_ids: ids, confirm: "delete", reason: "deleted from the dashboard" });
  if (!r.ok) { toast(r.status === 0 ? "The station is not reachable; nothing was deleted." : api.errText(r), "error", 8000); return null; }
  const d = r.data;
  toast(`Deleted ${d.deleted.inspections} inspection(s) and ${d.files_removed} file(s), ${fmtBytes(d.bytes_freed)} freed.` +
    (d.file_errors && d.file_errors.length ? ` ${d.file_errors.length} file(s) could not be removed; see Data management.` : ""), d.file_errors && d.file_errors.length ? "" : "ok");
  return d;
}

export async function mount(root, app) {
  const f = Object.fromEntries(FIELDS.map((k) => [k, app.query.get(k) || ""]));
  const st = { offset: Number(app.query.get("offset") || 0), fresh: 0, alive: true, shown: new Set(), selected: new Set(), items: [] };
  const alive = () => st.alive && (!app.alive || app.alive());
  const cats = await api.get("/categories");
  if (!alive()) return () => {};
  const sel = (id, label, opts, value) => {
    const s = el("select", { id }, ...opts.map(([v, t]) => el("option", { value: v, text: t })));
    s.value = value; return el("label", { class: "field" }, label, s);
  };
  const inp = (id, label, type, value, ph) => el("label", { class: "field" }, label, el("input", { id, type, value, placeholder: ph || "" }));
  const filters = el("form", { class: "filters", id: "hist-filters" },
    sel("f-outcome", "Decision", [["", "All"], ...OUTCOMES.map((k) => [k, OUTCOME_LABEL[k]])], f.outcome),
    sel("f-category", "Category", [["", "All"], ...(cats.ok ? cats.data.categories.map((c) => [c.category_key, c.category_key]) : [])], f.category),
    sel("f-source", "Source", [["", "All"], ["folder", "Folder"], ["browser_camera", "Browser camera"], ["device_camera", "Device camera"], ["api_upload", "Image upload"]], f.source_type),
    sel("f-route", "Routing", [["", "All"], ["edge", "Edge only"], ["cloud", "Sent to cloud"]], f.route),
    inp("f-since", "From (UTC)", "datetime-local", toLocal(f.since)), inp("f-until", "To (UTC)", "datetime-local", toLocal(f.until)),
    inp("f-q", "Inspection ID / file", "search", f.q, "id prefix or file name"),
    el("div", { class: "field narrow" }, " ", el("button", { class: "btn primary", type: "submit", id: "f-apply" }, icon("search"), "Apply")),
    el("div", { class: "field narrow" }, " ", el("button", { class: "btn", type: "button", id: "f-reset", text: "Reset" })));
  const exportCsv = el("a", { class: "btn", id: "hist-export", download: "", title: "All inspections matching the filters, with model versions and routing thresholds (UTC)" }, icon("download"), "Export CSV");
  const exportZip = el("a", { class: "btn", id: "hist-export-zip", download: "", title: "Results, original images and heatmap overlays of the matching inspections" }, icon("archive"), "Export ZIP");
  const newbar = el("div", { class: "newbar hidden", id: "hist-new" });
  const bulk = el("div", { class: "bulkbar hidden", id: "hist-bulk" });
  const tbody = el("tbody", { id: "hist-body" });
  const count = el("span", { class: "sub", id: "hist-total" });
  const pager = el("div", { class: "pager" });
  const all = el("input", { type: "checkbox", id: "hist-all", "aria-label": "Select all on this page" });
  root.replaceChildren(el("div", { class: "stack" }, el("div", { class: "card" }, filters),
    el("div", { class: "card flush" }, el("div", { class: "card-h pad-h" }, el("h2", null, icon("list"), "Inspections"),
      el("div", { class: "actions" }, count, exportCsv, exportZip)), newbar, bulk,
      el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
        el("thead", null, el("tr", null, el("th", { class: "sel" }, all), ...["", "Inspection ID", "Time (UTC)", "Source", "Category", "Edge score", "Cloud score", "Routing", "Decision", "Decision time"]
          .map((h, i) => el("th", { class: i >= 5 && i !== 7 && i !== 8 ? "r" : null, text: h })))), tbody)), pager)));

  const params = () => ({
    outcome: f.outcome || undefined, category: f.category || undefined, source_type: f.source_type || undefined,
    escalated: f.route === "cloud" ? "true" : f.route === "edge" ? "false" : undefined,
    since: f.since || undefined, until: f.until || undefined, q: f.q || undefined });

  function renderBulk() {
    const n = st.selected.size;
    bulk.classList.toggle("hidden", n === 0);
    all.checked = st.items.length > 0 && st.items.every((x) => st.selected.has(x.item_id));
    all.indeterminate = !all.checked && st.items.some((x) => st.selected.has(x.item_id));
    if (!n) return;
    const ids = [...st.selected];
    bulk.replaceChildren(el("span", { class: "count", text: `${n} selected` }),
      el("button", { class: "btn sm", type: "button", id: "bulk-zip", onclick: () => download(`${api.API}/exports/inspections.zip?heatmaps=true&ids=${ids.join(",")}`) }, icon("archive"), "Export ZIP"),
      el("button", { class: "btn sm", type: "button", id: "bulk-csv", onclick: () => download(`${api.API}/exports/inspections.csv?ids=${ids.join(",")}`) }, icon("download"), "Export CSV"),
      el("button", { class: "btn sm danger", type: "button", id: "bulk-delete", onclick: async () => {
        const d = await deleteInspections(ids);
        if (d && alive()) { st.selected.clear(); load(); }
      } }, icon("trash"), "Delete…"),
      el("button", { class: "btn sm", type: "button", id: "bulk-clear", onclick: () => { st.selected.clear(); tbody.querySelectorAll("input[type=checkbox]").forEach((c) => { c.checked = false; c.closest("tr").classList.remove("selected"); }); renderBulk(); } }, "Clear"));
  }
  all.addEventListener("change", () => {
    for (const x of st.items) { if (all.checked) st.selected.add(x.item_id); else st.selected.delete(x.item_id); }
    tbody.querySelectorAll("tr.link").forEach((tr) => { const on = st.selected.has(tr.dataset.item); tr.classList.toggle("selected", on); const c = tr.querySelector("input"); if (c) c.checked = on; });
    renderBulk();
  });

  async function load() {
    exportCsv.href = `${api.API}/exports/inspections.csv` + api.qs(params());
    exportZip.href = `${api.API}/exports/inspections.zip` + api.qs({ ...params(), heatmaps: "true" });
    tbody.parentElement.classList.add("loading");
    const r = await api.get("/inspections" + api.qs({ ...params(), limit: PAGE, offset: st.offset }));
    if (!alive()) return;
    tbody.parentElement.classList.remove("loading");
    st.fresh = 0; newbar.classList.add("hidden");
    if (!r.ok) { tbody.replaceChildren(el("tr", null, el("td", { colspan: 11 }, empty("The inspections could not be loaded", api.errText(r), null, "alert")))); return; }
    const { total, items } = r.data;
    st.items = items;
    st.shown = new Set(items.map((x) => x.item_id));
    count.textContent = total ? `${fmtNum(total)} matching · showing ${st.offset + 1}–${st.offset + items.length}` : "0 matching";
    exportZip.classList.toggle("hidden", !total);
    if (!items.length) {
      tbody.replaceChildren(el("tr", null, el("td", { colspan: 11 }, empty("No inspections match", "Change or reset the filters to see more results.", null, "search"))));
    } else {
      tbody.replaceChildren(...items.map((x) => {
        const box = el("input", { type: "checkbox", "aria-label": `Select ${shortId(x.item_id)}`, checked: st.selected.has(x.item_id) });
        const tr = el("tr", { class: "link" + (st.selected.has(x.item_id) ? " selected" : ""), dataset: { item: x.item_id }, tabindex: 0, title: x.item_id },
          el("td", { class: "sel", onclick: (e) => e.stopPropagation() }, box),
          el("td", null, el("img", { class: "th", src: `${api.API}/inspections/${x.item_id}/thumbnail`, alt: "", loading: "lazy" })),
          el("td", { class: "mono", text: shortId(x.item_id) }), el("td", { text: fmtTime(x.created_utc) }),
          el("td", null, sourceLabel(x), x.filename ? el("div", { class: "muted small", text: x.filename }) : null),
          el("td", { text: x.category_key }), el("td", { class: "r", text: fmtScore(x.edge_score) }), el("td", { class: "r", text: fmtScore(x.cloud_score) }),
          el("td", { text: C.routeText(x) }),
          el("td", null, badge(x.outcome)), el("td", { class: "r", text: fmtMs(x.latency_ms) }));
        box.addEventListener("change", () => {
          if (box.checked) st.selected.add(x.item_id); else st.selected.delete(x.item_id);
          tr.classList.toggle("selected", box.checked); renderBulk();
        });
        const open = () => app.navigate(`#/inspection/${x.item_id}`);
        tr.addEventListener("click", open);
        tr.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
        return tr;
      }));
    }
    renderBulk();
    pager.replaceChildren(
      el("button", { class: "btn sm", id: "pg-prev", disabled: st.offset === 0, onclick: () => { st.offset = Math.max(0, st.offset - PAGE); syncUrl(); } }, icon("back"), "Newer"),
      el("span", { text: total ? `page ${Math.floor(st.offset / PAGE) + 1} of ${Math.max(1, Math.ceil(total / PAGE))}` : "" }),
      el("button", { class: "btn sm", id: "pg-next", disabled: st.offset + PAGE >= total, onclick: () => { st.offset += PAGE; syncUrl(); } }, "Older", icon("chevron")));
  }

  function readForm() {
    const v = (id) => root.querySelector("#" + id).value;
    Object.assign(f, { outcome: v("f-outcome"), category: v("f-category"), source_type: v("f-source"), route: v("f-route"),
      since: toIso(v("f-since")) || "", until: toIso(v("f-until")) || "", q: v("f-q").trim() });
  }
  function syncUrl() {                       // the URL carries the filters; replaceState avoids a re-mount
    const q = api.qs({ ...Object.fromEntries(FIELDS.map((k) => [k, f[k]])), offset: st.offset || undefined });
    history.replaceState(null, "", "#/history" + q);
    load();
  }
  filters.addEventListener("submit", (e) => { e.preventDefault(); readForm(); st.offset = 0; st.selected.clear(); syncUrl(); });
  root.querySelector("#f-reset").addEventListener("click", () => {
    for (const k of FIELDS) f[k] = "";
    filters.reset(); root.querySelectorAll("#hist-filters select").forEach((s) => { s.value = ""; });
    root.querySelectorAll("#hist-filters input").forEach((i) => { i.value = ""; });
    st.offset = 0; st.selected.clear(); syncUrl();
  });

  await load();
  const offs = [
    app.on("inspection", (row) => {
      if (st.shown.has(row.item_id)) return;
      st.fresh += 1;
      newbar.replaceChildren(el("span", { text: `${st.fresh} new inspection${st.fresh > 1 ? "s" : ""} since this list was loaded.` }),
        el("button", { class: "btn sm", id: "hist-refresh", type: "button", onclick: () => { st.offset = 0; syncUrl(); } }, icon("replay"), "Refresh"));
      newbar.classList.remove("hidden");
    }),
    app.on("resync", () => load()),
  ];
  return () => { st.alive = false; offs.forEach((x) => x()); };
}
