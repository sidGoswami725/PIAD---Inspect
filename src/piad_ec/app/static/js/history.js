// Inspection history: GET /inspections with filters (outcome, category, source type, edge-only / escalated, time
// range, id / filename search) and paging. Filters live in the URL (#/history?outcome=REJECT&...). New decisions are
// announced in a bar ("N new") instead of shifting rows while the user reads; nothing is inserted twice.
import * as api from "./api.js";
import { OUTCOME_LABEL, OUTCOMES, badge, el, empty, fmtMs, fmtNum, fmtScore, fmtTime, shortId, sourceLabel } from "./ui.js";

const PAGE = 50;
const FIELDS = ["outcome", "category", "source_type", "route", "since", "until", "q"];

const toIso = (local) => (local ? new Date(local + "Z").toISOString() : undefined);        // inputs are UTC
const toLocal = (iso) => (iso ? iso.slice(0, 16) : "");

export async function mount(root, app) {
  const f = Object.fromEntries(FIELDS.map((k) => [k, app.query.get(k) || ""]));
  const st = { offset: Number(app.query.get("offset") || 0), fresh: 0, alive: true, shown: new Set() };
  const cats = await api.get("/categories");
  const sel = (id, label, opts, value) => {
    const s = el("select", { id }, ...opts.map(([v, t]) => el("option", { value: v, text: t })));
    s.value = value; return el("label", { class: "field" }, label, s);
  };
  const inp = (id, label, type, value, ph) => el("label", { class: "field" }, label, el("input", { id, type, value, placeholder: ph || "" }));
  const filters = el("form", { class: "filters", id: "hist-filters" },
    sel("f-outcome", "Decision", [["", "All"], ...OUTCOMES.map((k) => [k, OUTCOME_LABEL[k]])], f.outcome),
    sel("f-category", "Category", [["", "All"], ...(cats.ok ? cats.data.categories.map((c) => [c.category_key, c.category_key]) : [])], f.category),
    sel("f-source", "Source", [["", "All"], ["folder", "Folder"], ["browser_camera", "Browser camera"], ["device_camera", "Device camera"], ["api_upload", "API upload"]], f.source_type),
    sel("f-route", "Routing", [["", "All"], ["edge", "Edge-only"], ["cloud", "Cloud-escalated"]], f.route),
    inp("f-since", "From (UTC)", "datetime-local", toLocal(f.since)), inp("f-until", "To (UTC)", "datetime-local", toLocal(f.until)),
    inp("f-q", "Inspection ID / file", "search", f.q, "id prefix or filename"),
    el("div", { class: "field narrow" }, " ", el("button", { class: "btn primary", type: "submit", id: "f-apply", text: "Apply" })),
    el("div", { class: "field narrow" }, " ", el("button", { class: "btn", type: "button", id: "f-reset", text: "Reset" })),
    el("div", { class: "field narrow" }, "\u00a0", el("a", { class: "btn", id: "hist-export", download: "", text: "Export CSV",
      title: "All inspections matching the current filters, with model versions and routing thresholds (UTC)" })));
  const newbar = el("div", { class: "newbar hidden", id: "hist-new" });
  const tbody = el("tbody", { id: "hist-body" });
  const count = el("span", { class: "sub", id: "hist-total" });
  const pager = el("div", { class: "pager" });
  root.replaceChildren(el("div", { class: "stack" }, el("div", { class: "card" }, filters),
    el("div", { class: "card flush" }, el("div", { class: "card-h pad-h" }, el("h2", { text: "Inspections" }), count), newbar,
      el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
        el("thead", null, el("tr", null, ...["", "Inspection ID", "Time (UTC)", "Source", "Category", "Edge score", "Cloud score", "Routing", "Decision", "Decision time"]
          .map((h, i) => el("th", { class: i >= 5 && i !== 7 && i !== 8 ? "r" : null, text: h })))), tbody)), pager)));

  const params = () => ({
    outcome: f.outcome || undefined, category: f.category || undefined, source_type: f.source_type || undefined,
    escalated: f.route === "cloud" ? "true" : f.route === "edge" ? "false" : undefined,
    since: f.since || undefined, until: f.until || undefined, q: f.q || undefined });

  async function load() {
    root.querySelector("#hist-export").href = `${api.API}/exports/inspections.csv` + api.qs(params());
    tbody.parentElement.classList.add("loading");
    const r = await api.get("/inspections" + api.qs({ ...params(), limit: PAGE, offset: st.offset }));
    if (!st.alive) return;
    tbody.parentElement.classList.remove("loading");
    st.fresh = 0; newbar.classList.add("hidden");
    if (!r.ok) { tbody.replaceChildren(el("tr", null, el("td", { colspan: 10, text: api.errText(r) }))); return; }
    const { total, items } = r.data;
    st.shown = new Set(items.map((x) => x.item_id));
    count.textContent = total ? `${fmtNum(total)} matching · showing ${st.offset + 1}–${st.offset + items.length}` : "0 matching";
    if (!items.length) {
      tbody.replaceChildren(el("tr", null, el("td", { colspan: 10 }, empty("No inspections match", "Change or reset the filters. History only lists inspections stored in the database."))));
    } else {
      tbody.replaceChildren(...items.map((x) => {
        const tr = el("tr", { class: "link", dataset: { item: x.item_id }, tabindex: 0, title: x.item_id },
          el("td", null, el("img", { class: "th", src: `${api.API}/inspections/${x.item_id}/thumbnail`, alt: "", loading: "lazy" })),
          el("td", { class: "mono", text: shortId(x.item_id) }), el("td", { text: fmtTime(x.created_utc) }),
          el("td", null, sourceLabel(x), x.filename ? el("div", { class: "muted small", text: x.filename }) : null),
          el("td", { text: x.category_key }), el("td", { class: "r", text: fmtScore(x.edge_score) }), el("td", { class: "r", text: fmtScore(x.cloud_score) }),
          el("td", { text: x.escalated ? `edge → cloud${x.source === "cloud" ? "" : " (no verdict)"}` : "edge-only" }),
          el("td", null, badge(x.outcome)), el("td", { class: "r", text: fmtMs(x.latency_ms) }));
        const open = () => app.navigate(`#/inspection/${x.item_id}`);
        tr.addEventListener("click", open);
        tr.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
        return tr;
      }));
    }
    pager.replaceChildren(
      el("button", { class: "btn sm", id: "pg-prev", disabled: st.offset === 0, text: "← Newer", onclick: () => { st.offset = Math.max(0, st.offset - PAGE); syncUrl(); } }),
      el("span", { text: total ? `page ${Math.floor(st.offset / PAGE) + 1} of ${Math.max(1, Math.ceil(total / PAGE))}` : "" }),
      el("button", { class: "btn sm", id: "pg-next", disabled: st.offset + PAGE >= total, text: "Older →", onclick: () => { st.offset += PAGE; syncUrl(); } }));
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
  filters.addEventListener("submit", (e) => { e.preventDefault(); readForm(); st.offset = 0; syncUrl(); });
  root.querySelector("#f-reset").addEventListener("click", () => {
    for (const k of FIELDS) f[k] = "";
    filters.reset(); root.querySelectorAll("#hist-filters select").forEach((s) => { s.value = ""; });
    root.querySelectorAll("#hist-filters input").forEach((i) => { i.value = ""; });
    st.offset = 0; syncUrl();
  });

  await load();
  const offs = [
    app.on("inspection", (row) => {
      if (st.shown.has(row.item_id)) return;
      st.fresh += 1;
      newbar.replaceChildren(el("span", { text: `${st.fresh} new inspection${st.fresh > 1 ? "s" : ""} recorded since this list was loaded (filters not yet applied to them).` }),
        el("button", { class: "btn sm", id: "hist-refresh", text: "Refresh", onclick: () => { st.offset = 0; syncUrl(); } }));
      newbar.classList.remove("hidden");
    }),
    app.on("resync", () => load()),
  ];
  return () => { st.alive = false; offs.forEach((x) => x()); };
}
