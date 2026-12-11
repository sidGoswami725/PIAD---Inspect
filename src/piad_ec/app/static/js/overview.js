// Production overview (Phase 6.5): GET /api/v1/analytics for one time range, category and source.
// Every figure is computed by the backend from stored records; definitions and denominators come with the data.
// Only a final model-based REJECT is a defect; REVIEW and SYSTEM FAILURE are shown apart and never counted as defects.
import * as api from "./api.js";
import { legend, segbar, stackedColumns, tableView } from "./charts.js";
import { OUTCOME_LABEL, OUTCOMES, el, empty, fmtNum, fmtPct, fmtTime, humanize, icon, throttle } from "./ui.js";

const PRESETS = { "1h": ["Last hour", 3600e3], "24h": ["Last 24 hours", 86400e3], "7d": ["Last 7 days", 7 * 86400e3],
  "30d": ["Last 30 days", 30 * 86400e3], all: ["All time", null], custom: ["Custom range (UTC)", null] };
const LAT = [["edge_inference", "Edge inference"], ["cloud_inference", "Cloud inference"], ["cloud_round_trip", "Cloud HTTP round trip"],
  ["cloud_service_handler", "Cloud service handling"], ["network_and_http_overhead", "Network + HTTP overhead"],
  ["decision_all", "Decision, all"], ["decision_edge_only", "Decision, edge-only"], ["decision_escalated", "Decision, escalated"],
  ["acquisition_queue_wait", "Acquisition queue wait"], ["capture_to_decision", "Capture → decision"]];
const SOURCES = [["", "All sources"], ["folder", "Folder"], ["browser_camera", "Browser camera"], ["device_camera", "Device camera"], ["api_upload", "Image upload"]];

const toIso = (local) => (local ? new Date(local + "Z").toISOString() : undefined);
const toLocal = (iso) => (iso ? iso.slice(0, 16) : "");
const ms = (v) => (v === null || v === undefined ? null : `${Number(v).toFixed(1)}`);
const rateText = (r) => (r.no_data ? "—" : fmtPct(r.value));
const denomText = (r, what) => (r.no_data ? `no ${what} in range` : `${fmtNum(r.numerator)} / ${fmtNum(r.denominator)}`);

function tile(label, value, foot, opts = {}) {
  return el("div", { class: "tile", id: opts.id, title: opts.title },
    el("div", { class: "label" }, opts.swatch ? el("span", { class: `swatch ${opts.swatch}` }) : null, label),
    el("div", { class: "value" + (opts.hero ? " hero" : ""), text: value }), foot ? el("div", { class: "foot", text: foot }) : null);
}
const group = (title, ...tiles) => el("div", { class: "tile-group" }, el("h3", { class: "section-title", text: title }), el("div", { class: "tiles" }, ...tiles));
const cardH = (title, sub) => el("div", { class: "card-h" }, el("h2", { text: title }), sub ? el("span", { class: "sub", text: sub }) : null);
const flushH = (title, sub) => el("div", { class: "card-h pad-h" }, el("h2", { text: title }), sub ? el("span", { class: "sub", text: sub }) : null);

function breakdownTable(id, keyLabel, rows, keyOf) {
  if (!rows.length) return el("p", { class: "muted small pad-h", text: "No inspections in this selection." });
  const rate = (r) => el("td", { class: "r", title: `${r.numerator} / ${r.denominator}`, text: r.no_data ? "—" : `${fmtPct(r.value)} (${r.numerator}/${r.denominator})` });
  return el("div", { class: "table-wrap" }, el("table", { class: "tbl", id },
    el("thead", null, el("tr", null, el("th", { text: keyLabel }), el("th", { class: "r", text: "Inspections" }), el("th", { text: "Split" }),
      ...OUTCOMES.map((k) => el("th", { class: "r", text: OUTCOME_LABEL[k] })),
      el("th", { class: "r", text: "Defect rate" }), el("th", { class: "r", text: "Acceptance" }), el("th", { class: "r", text: "Escalation" }))),
    el("tbody", null, ...rows.map((x) => el("tr", null, el("td", { text: keyOf(x) }), el("td", { class: "r", text: fmtNum(x.inspections) }),
      el("td", null, segbar(x.outcomes)), ...OUTCOMES.map((k) => el("td", { class: "r", text: fmtNum(x.outcomes[k]) })),
      rate(x.defect_rate), rate(x.acceptance_rate), rate(x.escalation_rate))))));
}

function latencyTable(L, min) {
  const cell = (s, k) => (s[k] !== null && s[k] !== undefined ? el("td", { class: "r", text: ms(s[k]) })
    : el("td", { class: "r muted", text: s.n ? "Insufficient samples" : "no data", title: `needs n ≥ ${min[k]}` }));
  return el("div", { class: "table-wrap" }, el("table", { class: "tbl", id: "ov-latency" },
    el("thead", null, el("tr", null, el("th", { text: "Latency (ms)" }), el("th", { class: "r", text: "n" }),
      el("th", { class: "r", text: `Median (n ≥ ${min.median})` }), el("th", { class: "r", text: `p95 (n ≥ ${min.p95})` }),
      el("th", { class: "r", text: `p99 (n ≥ ${min.p99})` }), el("th", { class: "r", text: "Max" }))),
    el("tbody", null, ...LAT.map(([k, label]) => {
      const s = L[k];
      return el("tr", { dataset: { metric: k } }, el("td", { text: label }), el("td", { class: "r", text: fmtNum(s.n) }),
        cell(s, "median"), cell(s, "p95"), cell(s, "p99"), el("td", { class: "r", text: s.n ? ms(s.max) : "no data" }));
    }))));
}

export async function mount(root, app) {
  const qv = (k) => app.query.get(k) || "";
  const st = { preset: qv("range") || "24h", since: qv("since"), until: qv("until"), category: qv("category"), source: qv("source_type"),
    bucket: qv("bucket"), alive: true, charts: [] };
  const cats = await api.get("/categories");
  const sel = (id, opts, v) => { const s = el("select", { id }, ...opts.map(([a, b]) => el("option", { value: a, text: b }))); s.value = v; return s; };
  const rangeSel = sel("ov-range", Object.entries(PRESETS).map(([k, v]) => [k, v[0]]), PRESETS[st.preset] ? st.preset : "24h");
  const catSel = sel("ov-category", [["", "All categories"], ...(cats.ok ? cats.data.categories.map((c) => [c.category_key, c.category_key]) : [])], st.category);
  const srcSel = sel("ov-source", SOURCES, st.source);
  const bucketSel = sel("ov-bucket", [["", "Auto"], ["hour", "Hourly"], ["day", "Daily"]], st.bucket);
  const sinceIn = el("input", { id: "ov-since", type: "datetime-local", value: toLocal(st.since) });
  const untilIn = el("input", { id: "ov-until", type: "datetime-local", value: toLocal(st.until) });
  const custom = el("div", { class: "filters" + (rangeSel.value === "custom" ? "" : " hidden"), id: "ov-custom" },
    el("label", { class: "field" }, "From (UTC, inclusive)", sinceIn), el("label", { class: "field" }, "To (UTC, exclusive)", untilIn),
    el("div", { class: "field narrow" }, " ", el("button", { class: "btn primary", id: "ov-apply", text: "Apply", onclick: () => apply() })));
  const expA = el("a", { class: "btn", id: "ov-export-analytics", download: "", title: "Counts and rates per time bucket and category" }, icon("download"), "Analytics CSV");
  const expI = el("a", { class: "btn", id: "ov-export-inspections", download: "", title: "One row per inspection in the selected range" }, icon("download"), "Inspections CSV");
  const rangeLine = el("div", { class: "small muted", id: "ov-rangeline" });
  const body = el("div", { class: "stack", id: "ov-body" });
  root.replaceChildren(el("div", { class: "stack" },
    el("div", { class: "card" },
      el("div", { class: "filters" }, el("label", { class: "field" }, "Time range", rangeSel), el("label", { class: "field" }, "Category", catSel),
        el("label", { class: "field" }, "Source", srcSel), el("label", { class: "field narrow" }, "Trend", bucketSel),
        el("div", { class: "filter-actions" }, expA, expI)),
      custom, rangeLine),
    body));

  function params() {
    let since, until;
    if (st.preset === "custom") { since = st.since || undefined; until = st.until || undefined; }
    else if (PRESETS[st.preset][1]) since = new Date(Date.now() - PRESETS[st.preset][1]).toISOString();
    return { since, until, category: st.category || undefined, source_type: st.source || undefined, bucket: st.bucket || undefined };
  }
  function apply() {
    st.preset = rangeSel.value; st.category = catSel.value; st.source = srcSel.value; st.bucket = bucketSel.value;
    st.since = toIso(sinceIn.value) || ""; st.until = toIso(untilIn.value) || "";
    custom.classList.toggle("hidden", st.preset !== "custom");
    const custom_ = st.preset === "custom";
    history.replaceState(null, "", "#/overview" + api.qs({ range: st.preset, since: custom_ ? st.since : undefined,
      until: custom_ ? st.until : undefined, category: st.category, source_type: st.source, bucket: st.bucket }));
    load();
  }
  for (const s of [rangeSel, catSel, srcSel, bucketSel]) {
    s.addEventListener("change", () => { if (s === rangeSel && rangeSel.value === "custom") custom.classList.remove("hidden"); else apply(); });
  }

  async function load() {
    body.classList.add("loading");                              // keep the previous render, dimmed
    const p = params();
    expA.href = `${api.API}/exports/analytics.csv` + api.qs(p);
    expI.href = `${api.API}/exports/inspections.csv` + api.qs({ since: p.since, until: p.until, category: p.category, source_type: p.source_type });
    const r = await api.get("/analytics" + api.qs(p));
    if (!st.alive) return;
    body.classList.remove("loading");
    if (!r.ok) { body.replaceChildren(empty("Analytics unavailable", api.errText(r))); return; }
    render(r.data);
  }

  function render(a) {
    st.charts.forEach((c) => c.dispose && c.dispose()); st.charts = [];
    const R = a.range;
    rangeLine.textContent = `Showing ${R.since ? fmtTime(R.since) : "the beginning"} → ${R.until ? fmtTime(R.until) : "now"} (UTC) · ` +
      `updated ${fmtTime(a.generated_utc, false)} UTC`;
    rangeLine.title = `basis: ${R.basis}`;
    const q = a.quality;
    if (!q.inspections) {
      body.replaceChildren(empty("No inspections in this selection",
        "Nothing has been recorded for this time range and filter, so there are no statistics to show. Start a session on the Live page, or widen the time range.",
        el("div", null, el("a", { href: "#/live", text: "Go to Live inspection" })), "chart"), acquisitionCard(a), sessionsCard(a));
      return;
    }
    const o = q.outcomes;
    const kpis = el("div", { class: "grid g-4" },
      el("div", { class: "tile total-tile" }, el("div", { class: "label", text: "Total inspections" }),
        el("div", { class: "value hero", id: "ov-total", text: fmtNum(q.inspections) }),
        el("div", { class: "foot", text: `${fmtNum(q.decided)} decided · ${fmtNum(q.model_verdicts)} model verdicts (ACCEPT + REJECT)` }),
        el("div", { class: "total-split" }, segbar(o),
          el("ul", { class: "total-legend" }, ...OUTCOMES.map((k) => el("li", null, el("span", { class: `swatch ${k}` }), OUTCOME_LABEL[k],
            el("b", { text: `${fmtNum(o[k])} · ${q.inspections ? fmtPct(o[k] / q.inspections) : "—"}` })))))),
      group("Model verdicts",
        tile("ACCEPT", fmtNum(o.ACCEPT), "edge or cloud model", { swatch: "ACCEPT", id: "ov-ACCEPT" }),
        tile("REJECT", fmtNum(o.REJECT), "model-detected defects", { swatch: "REJECT", id: "ov-REJECT" }),
        tile("Defect rate", rateText(q.defect_rate), `REJECT / (ACCEPT + REJECT) = ${denomText(q.defect_rate, "model verdicts")}`,
          { id: "ov-defect-rate", title: q.defect_rate.definition }),
        tile("Acceptance rate among decided inspections", rateText(q.acceptance_rate), `ACCEPT / (ACCEPT + REJECT) = ${denomText(q.acceptance_rate, "model verdicts")}`,
          { id: "ov-acceptance-rate", title: q.acceptance_rate.definition })),
      group("Not counted as defects",
        tile("REVIEW", fmtNum(o.REVIEW), `${rateText(q.review_share)} of total inspections (${denomText(q.review_share, "inspections")}) · held for a human`,
          { swatch: "REVIEW", id: "ov-REVIEW", title: q.review_share.definition }),
        tile("SYSTEM FAILURE", fmtNum(o.SYSTEM_FAILURE), `${rateText(q.system_failure_share)} of total inspections (${denomText(q.system_failure_share, "inspections")}) · no valid model score`,
          { swatch: "SYSTEM_FAILURE", id: "ov-SYSTEM_FAILURE", title: q.system_failure_share.definition })),
      group("Routing",
        tile("Edge-only", fmtNum(q.edge_only), `${rateText(q.edge_only_rate)} of decided (${denomText(q.edge_only_rate, "decisions")})`,
          { id: "ov-edge-only", title: q.edge_only_rate.definition }),
        tile("Escalated to cloud", fmtNum(q.escalated), `${rateText(q.escalation_rate)} of decided (${denomText(q.escalation_rate, "decisions")}) · ${q.escalated_decided_by_cloud} decided by PatchCore`,
          { id: "ov-escalated", title: q.escalation_rate.definition })));
    const T = a.trend;
    const buckets = T.series.map((b) => ({ label: T.bucket === "hour" ? b.bucket.slice(11) + ":00" : b.bucket.slice(5),
      title: `${b.bucket.replace("T", " ")}${T.bucket === "hour" ? ":00" : ""} UTC`, ...Object.fromEntries(OUTCOMES.map((k) => [k, b[k]])) }));
    const chart = stackedColumns(buckets, { id: "ov-trend" });
    st.charts.push(chart);
    const trend = el("div", { class: "card" }, cardH("Inspection volume and outcomes", `per ${T.bucket} (UTC) · by final outcome`), legend(), chart,
      tableView(buckets, "Inspections per bucket"));
    const byCat = el("div", { class: "card flush" }, flushH("By category", "rates with numerator / denominator"),
      breakdownTable("ov-categories", "Category", a.by_category, (x) => x.category_key));
    const bySrc = el("div", { class: "card flush" }, flushH("By source", "rates with numerator / denominator"),
      breakdownTable("ov-sources", "Source", a.by_source, (x) => x.source_type));
    const lat = el("div", { class: "card flush" }, flushH("Latency (measured)", "selected range; late cloud results excluded"),
      latencyTable(a.latency_ms, a.min_samples),
      el("p", { class: "note small pad-h", text: `Percentiles are withheld below ${a.min_samples.median} (median), ${a.min_samples.p95} (p95) and ` +
        `${a.min_samples.p99} (p99) samples. The cloud service runs on this computer, so no network latency is included.` }));
    body.replaceChildren(kpis, trend, byCat, bySrc, lat,
      el("div", { class: "grid g-2" }, reliabilityCard(a), acquisitionCard(a)), sessionsCard(a), configCard(a), definitionsCard(a));
  }

  function reliabilityCard(a) {
    const R = a.reliability;
    const pairs = [["Cloud timeouts", R.cloud_timeouts], ["Cloud unavailable", R.cloud_unavailable], ["Cloud backlog full (not sent)", R.cloud_backlog_full],
      ["No time left for the cloud", R.cloud_no_time_left], ["Invalid cloud output", R.cloud_invalid_output], ["System failures", R.system_failures],
      ["Deadline missed", R.deadline_missed], ["Late cloud results (stored, never applied)", R.late_cloud_records]];
    const errs = Object.entries(R.error_events);
    return el("div", { class: "card", id: "ov-reliability" }, cardH("Operational reliability", `selected inspections · ${fmtNum(R.escalated)} escalated`),
      el("dl", { class: "kv" }, ...pairs.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { class: "num", text: fmtNum(v) })])),
      el("h3", { class: "section-title", text: "Error events of these inspections" }),
      errs.length ? el("dl", { class: "kv" }, ...errs.flatMap(([k, v]) => [el("dt", { text: humanize(k) }), el("dd", { class: "num", text: fmtNum(v) })]))
        : el("p", { class: "muted small", text: "None recorded." }));
  }

  function acquisitionCard(a) {
    const A = a.acquisition, D = A.date_range_split, un = A.not_date_range_split;
    const v = (x) => (x === null || x === undefined ? "unavailable" : fmtNum(x));
    return el("div", { class: "card", id: "ov-acquisition" }, cardH("Acquisition pressure", `cumulative snapshots · resolution ~${A.resolution_s} s`),
      el("dl", { class: "kv" },
        el("dt", { text: "Sessions with snapshots in range" }), el("dd", { text: fmtNum(D.sessions) }),
        el("dt", { text: "Camera frames captured / dropped" }), el("dd", { id: "ov-camera-drops", text: `${fmtNum(D.camera_frames_captured)} / ${fmtNum(D.camera_frames_dropped)}` }),
        el("dt", { text: "Folder backpressure waits" }), el("dd", { id: "ov-backpressure", text: `${fmtNum(D.backpressure_waits)} (${D.backpressure_s.toFixed(1)} s waiting)` }),
        el("dt", { text: "Cancelled / read failures / frozen frames" }), el("dd", { text: `${fmtNum(D.frames_cancelled)} / ${fmtNum(D.read_failures)} / ${fmtNum(D.frozen_frames)}` })),
      el("p", { class: "note small", text: A.definition_drops }),
      un.length ? el("div", { id: "ov-unsplit" }, el("h3", { class: "section-title", text: "Not date-range split (recorded before snapshots)" }),
        el("ul", { class: "errlist" }, ...un.map((s) => el("li", null, el("span", { class: "k", text: `${s.source_type} ${s.session_id.slice(0, 8)}` }),
          el("span", { text: `whole session: dropped ${v(s.dropped)} · backpressure waits ${v(s.backpressure_waits)} (${s.state})` })))))
        : null);
  }

  function sessionsCard(a) {
    const rows = a.sessions;
    return el("div", { class: "card flush", id: "ov-sessions-card" }, flushH("Sessions in this selection", "inspections of each session inside the range"),
      rows.length ? el("div", { class: "table-wrap" }, el("table", { class: "tbl", id: "ov-sessions" },
        el("thead", null, el("tr", null, ...["Started (UTC)", "Source", "Category", "State", "Inspections", "Accept / Review / Reject / Fail", "Defect rate", "Median decision", "Summary"]
          .map((h, i) => el("th", { class: [4, 6, 7].includes(i) ? "r" : null, text: h })))),
        el("tbody", null, ...rows.map((s) => el("tr", null, el("td", { text: fmtTime(s.started_utc || s.created_utc) }), el("td", { text: humanize(s.source_type) || "—" }),
          el("td", { text: s.category_key || "—" }), el("td", { text: `${s.state || "—"}${s.end_reason ? " (" + humanize(s.end_reason) + ")" : ""}` }),
          el("td", { class: "r", text: fmtNum(s.inspections) }), el("td", { text: OUTCOMES.map((k) => s.outcomes[k]).join(" / ") }),
          el("td", { class: "r", text: s.defect_rate.no_data ? "—" : `${fmtPct(s.defect_rate.value)} (${s.defect_rate.numerator}/${s.defect_rate.denominator})` }),
          el("td", { class: "r", text: s.decision_latency_ms.median !== null ? `${ms(s.decision_latency_ms.median)} ms (n=${s.decision_latency_ms.n})`
            : `Insufficient samples (n=${s.decision_latency_ms.n})` }),
          el("td", null, el("a", { href: s.links.summary_json, download: "", text: "JSON" }), " · ", el("a", { href: s.links.summary_csv, download: "", text: "CSV" })))))))
        : el("p", { class: "muted small pad-h", text: "No acquisition session has inspections in this selection (single-image uploads have no session)." }));
  }

  function configCard(a) {
    const C = a.configuration;
    return el("div", { class: "card", id: "ov-config" }, cardH("Models and routing behind these figures", "as recorded with each decision"),
      el("dl", { class: "kv" },
        ...C.model_versions.flatMap((m) => [el("dt", { text: `${m.role} model` }), el("dd", { class: "mono", text: `${m.model_version} · ${fmtNum(m.n)} predictions` })]),
        ...C.routing_recorded.flatMap((r) => [el("dt", { text: `routing ${r.category_key}` }),
          el("dd", { text: `${r.policy_id} (${r.policy_status}) · ` + (r.thresholds.normal_at_or_below === null || r.thresholds.normal_at_or_below === undefined
            ? "PatchCore only (no edge model) · " : `normal ≤ ${r.thresholds.normal_at_or_below.toFixed(4)} · anomaly > ${r.thresholds.anomaly_above.toFixed(4)} · `) +
            `cloud reject > ${r.thresholds.cloud_tau.toFixed(4)} · ${fmtNum(r.decisions)} decisions` })])),
      el("p", { class: "note warn small", text: "Demo routing thresholds and a pilot edge model: these figures describe this installation's recorded runs, " +
        "not a validated production line. The edge model is known to be sensitive to lighting." }));
  }

  function definitionsCard(a) {
    return el("details", { class: "card", id: "ov-definitions" }, el("summary", { class: "section-title", text: "Metric definitions and denominators" }),
      el("dl", { class: "kv small" }, ...Object.entries(a.definitions).flatMap(([k, v]) => [el("dt", { class: "mono", text: k }), el("dd", { text: v })]),
        el("dt", { class: "mono", text: "not reported" }), el("dd", { text: a.not_reported })));
  }

  await load();
  const refresh = throttle(() => { if (st.preset !== "custom" || !st.until) load(); }, 4000);
  const offs = [app.on("inspection", refresh), app.on("resync", () => load())];
  return () => { st.alive = false; offs.forEach((f) => f()); st.charts.forEach((c) => c.dispose && c.dispose()); };
}
