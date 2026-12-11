// Live inspection page: acquisition controls and live pacing, session telemetry, the inspection stage (current part,
// heatmaps, scores against thresholds, gate command), the conveyor of recent inspections and recent sessions.
// Data: session views and inspection rows from the live-update stream; details from GET /inspections/{id}.
import * as api from "./api.js";
import { mountControls, setView, unmountControls } from "./acquire.js";
import { mountUpload } from "./upload.js";
import * as C from "./components.js";
import { PATHS } from "./icons.js";
import { $, ACTIVE, OUTCOME_LABEL, OUTCOMES, el, put, empty, fmtDetail, fmtTime, humanize, sentence, throttle } from "./ui.js";

const STRIP = 18;
const svg = (name) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="${PATHS[name]}"/></svg>`;   // static markup

const LAYOUT = `
<div class="grid g-live">
  <div class="stack">
    <section class="card" id="acq-card"></section>
    <section class="card" id="upload-card"></section>
  </div>
  <div class="stack">
    <section class="card" id="session-card">
      <div class="session-head"><div class="left"><h2>Session</h2><span class="state" id="s-state">loading</span></div>
        <span class="sub" id="s-when"></span></div>
      <div class="meta" id="s-meta">…</div>
      <div class="hidden" id="s-progress"><div class="bar"><div class="fill" id="s-progress-fill"></div></div><div class="ptext" id="s-progress-text"></div></div>
      <div class="counters">
        <div class="ctr"><span class="v" id="c-captured">–</span><span class="k">captured</span></div>
        <div class="ctr"><span class="v" id="c-submitted">–</span><span class="k">submitted</span></div>
        <div class="ctr"><span class="v" id="c-processed">–</span><span class="k">processed</span></div>
        <div class="ctr"><span class="v" id="c-inflight">–</span><span class="k">in progress</span></div>
        <div class="ctr"><span class="v" id="c-rate">–</span><span class="k">items / s</span></div>
        <div class="ctr"><span class="v" id="c-dropped">–</span><span class="k">dropped</span></div>
        <div class="ctr"><span class="v" id="c-failed">–</span><span class="k">failed</span></div>
        <div class="ctr"><span class="v" id="c-cancelled">–</span><span class="k">cancelled</span></div>
      </div>
      <div class="telemetry-row">
        <div><div class="qhead"><span>Queue</span><span id="q-text">–</span></div>
          <div class="bar"><div class="fill q" id="q-fill"></div></div><div class="qmeta" id="q-meta"></div></div>
        <div class="outcomes" id="s-outcomes"></div>
      </div>
      <details class="failures hidden" id="s-failures-wrap"><summary>Failures <span id="s-failures-n">0</span></summary><ul id="s-failures"></ul></details>
      <div class="summary hidden" id="s-summary"></div>
    </section>
    <section class="card stage" id="current-card">
      <div class="card-h"><h2>${svg("monitor")}<span id="cur-title">Current inspection</span></h2><span class="sub" id="cur-sub"></span></div>
      <div id="cur-body"><span class="skel"></span><span class="skel"></span></div>
    </section>
    <section class="card conveyor">
      <div class="card-h"><h2>${svg("list")}Recent inspections</h2><span class="sub">newest first · updates live</span></div>
      <div class="strip" id="strip"></div>
    </section>
    <section class="card flush">
      <div class="card-h pad-h"><h2>${svg("clock")}Recent sessions</h2><span class="sub">times in UTC · <a href="#/data">manage stored data</a></span></div>
      <div class="table-wrap"><table class="tbl"><thead><tr><th>Started (UTC)</th><th>Source</th><th>Category</th><th>State</th>
        <th class="r">Processed</th><th title="ACCEPT / REVIEW / REJECT / SYSTEM FAILURE">Outcomes A / Rv / Rj / F</th><th>End</th><th></th></tr></thead>
        <tbody id="recent-body"></tbody></table></div>
    </section>
  </div>
</div>`;

const ROOT_LABEL = { demo: "Demo folders", piad: "PIAD dataset", images: "My images" };
const catText = (k) => (k === "auto" ? "automatic category" : k);

export async function mount(root, app) {
  root.innerHTML = LAYOUT;                       // static markup only
  const st = { session: null, strip: new Map(), detailId: null, pending: null, loading: false, alive: true };
  const alive = () => st.alive && (!app.alive || app.alive());

  // ---------------------------------------------------------------- session panel
  const renderSession = (v) => {
    st.session = v;
    setView(v);
    const badgeEl = $("s-state");
    if (!badgeEl) return;
    badgeEl.textContent = v ? v.state : "no session";
    badgeEl.className = "state " + (v ? v.state : "");
    if (!v) {
      $("s-meta").textContent = "No active session. Choose an image source and press Start session.";
      $("s-when").textContent = "";
      for (const id of ["c-captured", "c-submitted", "c-processed", "c-dropped", "c-failed", "c-cancelled", "c-inflight", "c-rate"]) $(id).textContent = "–";
      $("s-progress").classList.add("hidden"); $("q-text").textContent = "–"; $("q-fill").style.width = "0"; $("q-meta").textContent = "";
      renderOutcomes(null); $("s-summary").classList.add("hidden"); $("s-failures-wrap").classList.add("hidden");
      return;
    }
    const c = v.counters || {};
    const cfg = v.config || {};
    const src = v.source_type === "folder" ? `folder ${ROOT_LABEL[cfg.root] || cfg.root}/${cfg.path || ""}${cfg.recursive ? " (with sub-folders)" : ""}`
      : v.source_type === "device_camera" ? `device camera ${cfg.device}` : `browser camera ${cfg.device_label || ""}`;
    $("s-meta").textContent = `${src} · ${catText(v.category_key)} · policy ${v.policy_id || "per category"} · session ${v.session_id.slice(0, 8)}` +
      (v.replay_of ? ` · replay of ${v.replay_of.slice(0, 8)}` : "") + (v.end_reason ? ` · ended: ${humanize(v.end_reason)}` : "") +
      (v.error ? ` · error: ${v.error.message || v.error.code}` : "");
    $("s-when").textContent = v.started_utc ? `started ${fmtTime(v.started_utc)} UTC` : "";
    const p = v.progress;
    $("s-progress").classList.toggle("hidden", !p);
    if (p) {
      $("s-progress-fill").style.width = Math.min(100, 100 * p.fraction).toFixed(1) + "%";
      $("s-progress-text").textContent = `${p.done} / ${p.total} done · ${p.read} read · ${p.remaining} remaining` +
        (p.current_file && ACTIVE.includes(v.state) ? ` · reading ${p.current_file}` : "");
    }
    const set = (id, x) => { $(id).textContent = x === undefined || x === null ? "–" : String(x); };
    set("c-captured", c.captured); set("c-submitted", c.submitted); set("c-processed", c.processed); set("c-dropped", c.dropped);
    set("c-failed", v.failed); set("c-cancelled", c.cancelled);
    set("c-inflight", v.accounting ? v.accounting.in_flight + v.accounting.in_queue : null);
    set("c-rate", v.throughput_per_s != null ? v.throughput_per_s.toFixed(2) : null);
    const q = v.queue;
    if (q) {
      $("q-text").textContent = `${q.depth} / ${q.capacity} (${humanize(q.policy)})`;
      $("q-fill").style.width = (100 * q.depth / q.capacity).toFixed(0) + "%";
      $("q-fill").classList.toggle("full", q.depth >= q.capacity);
      $("q-meta").textContent = `high-water ${q.high_water} · waits for space ${q.backpressure_waits} (${(q.backpressure_ms / 1000).toFixed(1)} s)` +
        ` · dropped ${q.dropped} · workers busy ${v.busy_workers ?? "–"}/${v.inspection_workers ?? "–"}`;
    } else { $("q-text").textContent = "–"; $("q-fill").style.width = "0"; $("q-meta").textContent = "not started"; }
    renderOutcomes(c.outcomes);
    const fl = $("s-failures"); fl.replaceChildren();
    const nfail = (v.failures || []).length + (v.cancelled_names || []).length;
    $("s-failures-n").textContent = String(v.failed ?? 0);
    $("s-failures-wrap").classList.toggle("hidden", !nfail && !v.failed);
    for (const f of v.failures || []) fl.appendChild(el("li", { text: `${f.name} — ${humanize(f.stage)}: ${humanize(f.reason)} (${f.message})` }));
    for (const n of v.cancelled_names || []) fl.appendChild(el("li", { text: `${n} — cancelled at stop (not inspected)` }));
    renderSummary(v);
  };

  const renderOutcomes = (o) => {
    const box = $("s-outcomes");
    box.replaceChildren(...OUTCOMES.map((k) => el("span", { class: "ocount" }, el("span", { class: `swatch ${k}` }),
      OUTCOME_LABEL[k], el("b", { id: "o-" + k, text: o ? o[k] || 0 : 0 }))));
  };

  const renderSummary = (v) => {
    const box = $("s-summary"), s = v.summary;
    if (!s || ACTIVE.includes(v.state)) { box.classList.add("hidden"); return; }
    box.classList.remove("hidden");
    const c = v.counters, f = (x) => (x == null ? "—" : Number(x).toFixed(1));
    const rows = [
      ["Inspections stored", s.inspections], ["Decided / gate commands", `${s.decided} / ${s.actuator_commands}`],
      ["Captured / processed", `${c.captured} / ${c.processed}`], ["Failed (read / pipeline)", `${c.read_failed} / ${c.submit_failed}`],
      ["Dropped / cancelled", `${c.dropped} / ${c.cancelled}`],
      ["ACCEPT / REVIEW / REJECT / SYSTEM FAILURE", OUTCOMES.map((o) => s.outcomes[o]).join(" / ")],
      ["Edge only / sent to cloud (cloud decided)", `${s.routing.edge_only} / ${s.routing.escalated} (${s.routing.decided_by_cloud})`],
      ["Deadline missed / late cloud results", `${s.deadline_missed} / ${s.late_cloud_records}`],
      ["Decision time p50 / p90 (ms)", `${f(s.latency_ms.decision.p50)} / ${f(s.latency_ms.decision.p90)}`],
      ["Queue wait p50 / p90 (ms)", `${f(s.latency_ms.acquisition_queue_wait.p50)} / ${f(s.latency_ms.acquisition_queue_wait.p90)}`],
      ["Active time (s)", f(v.active_s)], ["Every frame accounted for", v.accounting ? (v.accounting.final ? "yes" : "no") : "—"],
    ];
    box.replaceChildren(el("h3", { class: "section-title", text: `Session summary · ${v.state}${v.end_reason ? " · " + humanize(v.end_reason) : ""}` }),
      el("table", null, el("tbody", null, ...rows.map(([k, x]) => el("tr", null, el("td", { text: k }), el("td", { text: x }))))),
      el("div", { class: "actions" }, el("a", { class: "btn sm", id: "s-summary-json", download: "", href: `${api.API}/sessions/${v.session_id}/summary`, text: "Summary (JSON)" }),
        el("a", { class: "btn sm", id: "s-summary-csv", download: "", href: `${api.API}/sessions/${v.session_id}/summary.csv`, text: "Summary (CSV)" }),
        el("a", { class: "btn sm", id: "s-export-zip", download: "", href: `${api.API}/exports/inspections.zip?session_id=${v.session_id}&heatmaps=true`,
          text: "Images and results (ZIP)" })));
  };

  // ---------------------------------------------------------------- current inspection
  const showDetail = async (itemId, label) => {
    st.pending = itemId;
    if (st.loading) return;                         // the newest pending id is loaded when the current load ends
    st.loading = true;
    try {
      while (st.pending && alive()) {
        const id = st.pending; st.pending = null;
        const r = await api.get(`/inspections/${id}`);
        if (!alive()) return;
        if (r.ok) renderCurrent(r.data, label);
      }
    } finally { st.loading = false; }
  };

  const renderCurrent = (d, label) => {
    const body = $("cur-body");
    if (!body) return;
    st.detailId = d.item_id;
    $("cur-title").textContent = label || "Current inspection";
    $("cur-sub").textContent = d.session_id ? `session ${d.session_id.slice(0, 8)} · frame ${d.frame_seq ?? "—"}` : d.source_type === "api_upload" ? "Image upload" : "";
    const pr = C.predictions(d);
    const late = pr.late.map((x) => el("div", { class: "note warn", text: `A late ${x.role} result (score ${Number(x.score).toFixed(4)}) arrived after the decision. It was stored but not applied.` }));
    const errs = (d.events || []).filter((e) => /unavailable|invalid|failure|error|backlog|held_for_review/.test(e.kind));
    put(body,
      C.header(d), C.images(d, { original: "last-thumb", edge: "cur-edge-hm", cloud: "cur-cloud-hm" }), C.regions(d), C.gauges(d),
      el("p", { class: "note", id: "cur-reason", text: d.routing_explanation }),
      ...late, ...errs.map((e) => el("div", { class: "note warn" }, el("b", { text: sentence(e.kind) }), " · ", fmtDetail(e.detail))),
      el("details", { class: "more" }, el("summary", { text: "Timing and processing timeline" }),
        el("div", { class: "grid g-2" },
          el("div", null, el("h3", { class: "section-title", text: "Timing" }), C.timings(d)),
          el("div", null, el("h3", { class: "section-title", text: "Processing timeline" }), C.timeline(d)))));
  };

  // ---------------------------------------------------------------- recent inspections (deduplicated by id)
  const addRow = (row, isNew) => {
    if (st.strip.has(row.item_id)) return false;
    const box = $("strip");
    if (!box) return false;
    const ph = $("strip-empty");
    if (ph) ph.remove();
    const card = C.thumbCard(row, isNew);
    st.strip.set(row.item_id, card);
    box.insertBefore(card, box.firstChild);
    while (box.children.length > STRIP) { const last = box.lastChild; st.strip.delete(last.dataset.item); last.remove(); }
    return true;
  };

  const loadRecent = async () => {
    const r = await api.get(`/inspections?limit=${STRIP}`);
    if (!r.ok || !alive()) return null;
    st.strip.clear(); $("strip").replaceChildren();
    for (const row of [...r.data.items].reverse()) addRow(row, false);
    if (!r.data.items.length) $("strip").appendChild(el("div", { class: "muted small span-all", id: "strip-empty", text: "Inspected parts appear here as soon as they are decided." }));
    return r.data.items[0] || null;
  };

  const loadSessions = throttle(async () => {
    const r = await api.get("/sessions?limit=6");
    if (!r.ok || !alive() || !$("recent-body")) return;
    if (!r.data.sessions.length) {
      $("recent-body").replaceChildren(el("tr", null, el("td", { colspan: 8, class: "muted", text: "No sessions yet." })));
      return;
    }
    $("recent-body").replaceChildren(...r.data.sessions.map((s) => {
      const c = s.counters || {}, o = c.outcomes || {};
      const done = !ACTIVE.includes(s.state);
      return el("tr", null, ...[fmtTime(s.started_utc || s.created_utc), humanize(s.source_type), catText(s.category_key), s.state, c.processed ?? 0,
        OUTCOMES.map((k) => o[k] || 0).join(" / "), humanize(s.end_reason)]
        .map((x, i) => el("td", { class: i === 4 ? "r" : null, text: x })),
      el("td", null, done ? el("a", { href: `${api.API}/sessions/${s.session_id}/summary.csv`, download: "", text: "CSV" }) : "—"));
    }));
  }, 1500);

  // ---------------------------------------------------------------- initial state (also used after reconnection)
  const resync = async () => {
    const cur = await api.get("/sessions/current");
    if (!alive()) return;
    let v = cur.ok ? cur.data.session : null;
    if (!v) {                                        // idle: show the most recent session, if any
      const l = await api.get("/sessions?limit=1");
      if (l.ok && l.data.sessions.length) { const one = await api.get(`/sessions/${l.data.sessions[0].session_id}`); v = one.ok ? one.data : null; }
      if (!alive()) return;
    }
    renderSession(v);
    const latest = await loadRecent();
    if (!alive()) return;
    if (latest && latest.item_id !== st.detailId) showDetail(latest.item_id, "Latest recorded inspection");
    if (!latest) $("cur-body").replaceChildren(empty("No inspections yet", "Start a session or upload an image: each part appears here with its heatmaps, scores and gate decision.", null, "monitor"));
    loadSessions();
  };

  const offs = [];
  const unmount = () => { st.alive = false; offs.forEach((f) => f()); unmountControls(); };
  await mountControls($("acq-card"), { onView: (v) => { renderSession(v); loadSessions(); } });
  if (!alive()) return unmount;
  await mountUpload($("upload-card"), { onResult: (id) => showDetail(id, "Uploaded image") });
  if (!alive()) return unmount;
  offs.push(
    app.on("session", (v) => {
      if (!st.session || v.session_id === st.session.session_id || ACTIVE.includes(v.state)) {
        renderSession(v);
        loadSessions();                               // throttled
      }
    }),
    app.on("inspection", (row) => { if (addRow(row, true)) showDetail(row.item_id, row.source_type === "api_upload" ? "Uploaded image" : "Current inspection"); }),
    app.on("resync", () => { resync(); }));
  await resync();
  return unmount;
}
