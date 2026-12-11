// Data management: storage use (GET /data/storage), session-level export (ZIP / CSV) and deletion (POST /data/delete,
// confirmed), clean-up of files that no inspection refers to (POST /data/cleanup). Deleting is refused by the backend
// for the running session, items still being inspected and items decided seconds ago; model weights, the dataset,
// demo folders, configuration and logs are never deleted here. Every deletion is recorded in the audit log.
import * as api from "./api.js";
import { deleteInspections, download } from "./history.js";
import { ACTIVE, OUTCOMES, confirmDialog, el, empty, fmtBytes, fmtNum, fmtTime, humanize, icon, toast } from "./ui.js";

const DIRS = [["images", "Original images"], ["thumbs", "Thumbnails"], ["heatmaps", "Heatmaps"], ["renders", "Heatmap overlays"],
  ["database", "Database"], ["logs", "Logs (kept)"]];
const PAGE = 25;

export async function mount(root, app) {
  const st = { alive: true, offset: 0 };
  const alive = () => st.alive && (!app.alive || app.alive());
  const storageBox = el("div", { id: "data-storage" }, el("span", { class: "skel" }), el("span", { class: "skel" }));
  const countsBox = el("div", { id: "data-counts" });
  const orphanBox = el("div", { id: "data-orphans" });
  const sessBody = el("tbody", { id: "data-sessions" });
  const pager = el("div", { class: "pager" });
  root.replaceChildren(el("div", { class: "grid g-data" },
    el("div", { class: "stack" },
      el("div", { class: "card flush" },
        el("div", { class: "card-h pad-h" }, el("h2", null, icon("clock"), "Sessions"),
          el("span", { class: "sub", text: "every acquisition session with its stored inspections" })),
        el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
          el("thead", null, el("tr", null, ...["Started (UTC)", "Source / category", "State", "Inspections", "Outcomes A / Rv / Rj / F", ""]
            .map((h, i) => el("th", { class: i === 3 ? "r" : null, text: h })))), sessBody)), pager),
      el("div", { class: "card" },
        el("div", { class: "card-h" }, el("h2", null, icon("image"), "Single-image uploads"), el("span", { class: "sub", text: "inspections that belong to no session" })),
        el("p", { class: "small muted", text: "Uploads are managed in the inspection history: filter by Source = Image upload, select the rows, then export or delete them." }),
        el("a", { class: "btn", href: "#/history?source_type=api_upload" }, icon("list"), "Open uploads in the history"))),
    el("div", { class: "stack" },
      el("div", { class: "card" }, el("div", { class: "card-h" }, el("h2", null, icon("database"), "Storage"), el("span", { class: "sub", id: "data-total" })), storageBox),
      el("div", { class: "card" }, el("div", { class: "card-h" }, el("h2", null, icon("layers"), "Stored records")), countsBox),
      el("div", { class: "card" }, el("div", { class: "card-h" }, el("h2", null, icon("archive"), "Unreferenced files")), orphanBox),
      el("div", { class: "protected", id: "data-protected" }, icon("shield"),
        el("div", null, el("b", { text: "Protected: " }), "model weights, the PIAD dataset, demo folders, configuration and logs are never deleted here. " +
          "Deletions are refused for the running session and for parts decided in the last few seconds, and each one is written to the audit log.")))));

  async function loadStorage() {
    const r = await api.get("/data/storage");
    if (!alive()) return null;
    if (!r.ok) { storageBox.replaceChildren(empty("Storage unavailable", api.errText(r), null, "alert")); return null; }
    const s = r.data, total = s.total_bytes || 0;
    document.getElementById("data-total").textContent = `${fmtBytes(total)} in total`;
    const bar = el("div", { class: "storage-bar", role: "img", "aria-label": "Storage by kind" });
    const legend = el("div", { class: "slegend" });
    DIRS.forEach(([k, label], i) => {
      const v = s.storage[k] || { files: 0, bytes: 0 };
      if (v.bytes && total) { const seg = el("span", { class: `s${i}`, title: `${label}: ${fmtBytes(v.bytes)}` }); seg.style.width = `${(100 * v.bytes) / total}%`; bar.appendChild(seg); }
      legend.append(el("span", { class: `swatch s${i}` }), el("span", { text: label }), el("span", { class: "r", text: k === "database" ? "" : `${fmtNum(v.files)} files` }),
        el("span", { class: "r", text: fmtBytes(v.bytes) }));
    });
    storageBox.replaceChildren(bar, legend);
    const c = s.counts;
    countsBox.replaceChildren(el("dl", { class: "kv" },
      ...[["Inspections", c.inspections], ["Decisions", c.decisions], ["Model predictions", c.predictions], ["Gate records", c.actuator_records],
        ["Events (incl. audit log)", c.events], ["Sessions", c.sessions]].flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { class: "num", text: fmtNum(v) })])));
    const o = s.orphans;
    const btn = el("button", { class: "btn", id: "data-cleanup", type: "button", disabled: !o.files }, icon("trash"), "Remove unreferenced files…");
    btn.addEventListener("click", async () => {
      const ok = await confirmDialog({ title: `Remove ${o.files} unreferenced file${o.files === 1 ? "" : "s"}?`, danger: true, confirmText: "Remove files",
        body: [`These ${fmtBytes(o.bytes)} of images, thumbnails or heatmaps belong to no stored inspection (for example after an interrupted write or a failed deletion). Only files older than ${Math.round(o.min_age_s / 60)} minutes are removed.`] });
      if (!ok) return;
      const r2 = await api.post("/data/cleanup", { confirm: "delete" });
      if (!r2.ok) { toast(api.errText(r2), "error", 8000); return; }
      toast(`Removed ${r2.data.files_removed} file(s), ${fmtBytes(r2.data.bytes_freed)} freed.`, r2.data.file_errors && r2.data.file_errors.length ? "" : "ok");
      refresh();
    });
    orphanBox.replaceChildren(el("p", { class: "small", text: o.files ? `${fmtNum(o.files)} file(s), ${fmtBytes(o.bytes)}, are not referenced by any inspection.`
      : "Every stored file belongs to an inspection." }), btn);
    return s;
  }

  async function loadSessions(activeId) {
    const r = await api.get(`/sessions?limit=${PAGE}&offset=${st.offset}`);
    if (!alive()) return;
    if (!r.ok) { sessBody.replaceChildren(el("tr", null, el("td", { colspan: 6 }, empty("Sessions unavailable", api.errText(r), null, "alert")))); return; }
    const rows = r.data.sessions;
    if (!rows.length) {
      sessBody.replaceChildren(el("tr", null, el("td", { colspan: 6 }, empty("No sessions recorded", "Sessions appear here once an image source has been started on the Live page.", null, "clock"))));
    } else {
      sessBody.replaceChildren(...rows.map((s) => {
        const c = s.counters || {}, o = c.outcomes || {};
        const n = OUTCOMES.reduce((a, k) => a + (o[k] || 0), 0);
        const running = ACTIVE.includes(s.state) || s.session_id === activeId;
        const del = el("button", { class: "btn sm danger", type: "button", title: running ? "Stop the session before deleting it" : "Delete this session and its inspections",
          disabled: running, dataset: { session: s.session_id }, "aria-label": "Delete session" }, icon("trash"));
        del.addEventListener("click", () => deleteSession(s, n));
        return el("tr", { dataset: { session: s.session_id } },
          el("td", { text: fmtTime(s.started_utc || s.created_utc) }), el("td", null, el("div", { text: s.category_key === "auto" ? "automatic category" : s.category_key }),
            el("div", { class: "small muted", text: humanize(s.source_type) })), el("td", null, el("span", { class: `state ${s.state}`, text: s.state })),
          el("td", { class: "r", text: fmtNum(n) }), el("td", { text: OUTCOMES.map((k) => o[k] || 0).join(" / ") }),
          el("td", null, el("div", { class: "actions" },
            el("button", { class: "btn sm", type: "button", title: "Results, images and heatmap overlays", disabled: !n,
              onclick: () => download(`${api.API}/exports/inspections.zip?session_id=${s.session_id}&heatmaps=true`) }, icon("archive"), "ZIP"),
            el("button", { class: "btn sm", type: "button", disabled: !n, title: "Results as CSV", onclick: () => download(`${api.API}/exports/inspections.csv?session_id=${s.session_id}`) }, icon("download"), "CSV"),
            del)));
      }));
    }
    const total = r.data.total ?? null;
    pager.replaceChildren(
      el("button", { class: "btn sm", disabled: st.offset === 0, onclick: () => { st.offset = Math.max(0, st.offset - PAGE); refresh(); } }, icon("back"), "Newer"),
      el("span", { text: total != null ? `${fmtNum(total)} session(s)` : "" }),
      el("button", { class: "btn sm", disabled: total != null ? st.offset + PAGE >= total : rows.length < PAGE, onclick: () => { st.offset += PAGE; refresh(); } }, "Older", icon("chevron")));
  }

  async function deleteSession(s, n) {
    const ok = await confirmDialog({
      title: "Delete this session?", danger: true, confirmText: "Delete permanently", type: "delete",
      body: [`Session ${s.session_id.slice(0, 8)} (${humanize(s.source_type)}, started ${fmtTime(s.started_utc || s.created_utc)} UTC) and its ${fmtNum(n)} inspection(s) will be removed with every stored image, thumbnail and heatmap. This cannot be undone.`,
        "Export it first if you need the results. A record of the deletion is kept in the audit log."],
    });
    if (!ok) return;
    const r = await api.post("/data/delete", { session_ids: [s.session_id], confirm: "delete", reason: "session deleted from Data management" });
    if (!r.ok) { toast(r.status === 0 ? "The station is not reachable; nothing was deleted." : api.errText(r), "error", 8000); return; }
    const d = r.data;
    toast(`Deleted the session, ${d.deleted.inspections} inspection(s) and ${d.files_removed} file(s); ${fmtBytes(d.bytes_freed)} freed.`, "ok");
    refresh();
  }

  async function refresh() {
    const s = await loadStorage();
    if (!alive()) return;
    await loadSessions(s ? s.active_session_id : null);
  }

  await refresh();
  const offs = [app.on("session", (v) => { if (!ACTIVE.includes(v.state)) refresh(); }), app.on("resync", refresh)];
  return () => { st.alive = false; offs.forEach((f) => f()); };
}

export { deleteInspections };
