// Inspection components shared by the Live and Inspection-detail pages. Input: GET /api/v1/inspections/{id}.
import { API } from "./api.js";
import { badge, el, fmtDetail, fmtMs, fmtScore, fmtTime, humanize, icon, shortId, sourceLabel } from "./ui.js";

export function predictions(detail) {
  const p = { edge: null, cloud: null, late: [] };
  for (const x of detail.predictions || []) {
    if (x.late) p.late.push(x);
    else if (x.role === "edge" && !p.edge) p.edge = x;
    else if (x.role === "cloud" && !p.cloud) p.cloud = x;
  }
  return p;
}

const GATE = { PASS: "Pass", REJECT: "Divert to reject bin", HOLD_FOR_REVIEW: "Hold for review", SAFE_HOLD: "Safe hold" };
export const gateText = (cmd) => GATE[cmd] || humanize(cmd) || "—";

export function header(detail, { linkToDetail = true } = {}) {
  const d = detail.decision || {};
  const id = linkToDetail ? el("a", { class: "id", href: `#/inspection/${detail.item_id}`, text: detail.item_id, id: "cur-id", title: "Open the full record" })
    : el("span", { class: "id", text: detail.item_id, id: "det-id" });
  const act = detail.actuation;
  return el("div", { class: "current-h" },
    el("span", { id: linkToDetail ? "cur-outcome" : "det-outcome" }, badge(d.outcome, true)),
    el("div", null, id,
      el("div", { class: "src" }, `${sourceLabel(detail)} · ${detail.filename || "—"} · ${detail.category_key} · ${fmtTime(detail.created_utc)} UTC`)),
    el("div", { class: "verdict src" },
      el("span", null, "Decided by ", el("b", { text: decidedBy(d) })),
      el("span", null, "Gate ", el("b", { text: act ? gateText(act.command) : "—" }), act && act.simulated ? " (simulated)" : "")));
}

export function decidedBy(d) {
  if (!d || !d.source) return "—";
  return { edge: "edge model", cloud: "cloud model (PatchCore)", edge_fallback: "edge fallback rule", system_failure: "system failure rule" }[d.source] || d.source;
}

function figure(caption, url, note, id, tag) {
  const box = el("div", { class: "imgbox" });
  if (url) box.appendChild(el("img", { src: url, alt: caption, decoding: "async", id }));
  else box.appendChild(el("div", { class: "ph", text: note }));
  if (tag) box.appendChild(el("span", { class: "tag", text: tag }));
  return el("figure", { class: "figure" }, box, el("figcaption", null, el("span", { text: caption }), note && url ? el("span", { class: "muted", text: note }) : null));
}

export function images(detail, ids = {}) {
  const p = predictions(detail);
  const hm = (x) => (x && x.heatmap ? x.heatmap.overlay_url : null);
  const cloudOnly = isCloudOnly(detail);
  return el("div", { class: "images" },
    figure("Original image", `${API}/inspections/${detail.item_id}/image`, null, ids.original, "Camera"),
    figure("Edge heatmap (EfficientAD-S)", hm(p.edge), p.edge ? (p.edge.heatmap ? "overlay" : "no heatmap stored")
      : cloudOnly ? "no edge model for this category" : "no edge prediction", ids.edge, "Edge"),
    figure("Cloud heatmap (PatchCore)", hm(p.cloud), p.cloud ? (p.cloud.heatmap ? "overlay" : "no heatmap stored")
      : (detail.decision && ["uncertain", "no_edge_score"].includes(detail.decision.route_state)
        ? "sent to the cloud, but no valid result in time" : "not needed: decided at the edge"), ids.cloud, "Cloud"));
}

export const isCloudOnly = (detail) => !!(detail.decision && detail.decision.thresholds && detail.decision.thresholds.cloud_only);

// Where the deciding model's heatmap responds most strongly (regions at or above half of the map's own range).
// Shown for REJECT / REVIEW only: every heatmap has a strongest area, so on an accepted part it means nothing.
export function regions(detail) {
  const d = detail.decision || {};
  if (!["REJECT", "REVIEW"].includes(d.outcome)) return null;
  const p = predictions(detail);
  const pick = d.source === "cloud" ? p.cloud : p.edge || p.cloud;
  const r = pick && pick.heatmap && pick.heatmap.regions;
  if (!r || !r.regions || !r.regions.length) return null;
  const model = pick === p.cloud ? "PatchCore" : "EfficientAD-S";
  return el("div", { class: "regions", id: "regions", title: r.definition || "" },
    ...r.regions.slice(0, 3).map((x, i) => el("span", { class: "region" }, icon(i === 0 ? "flame" : "eye"),
      el("b", { text: x.location }), `${x.area_pct.toFixed(1)} % of the image`)),
    el("span", { class: "region muted" }, `${model} heatmap · ${r.spread} response`));
}

// Score against its thresholds. The track is piecewise: each zone has a fixed width and the marker is placed
// linearly inside its zone (scores can differ by orders of magnitude); exact values are printed.
function gauge(label, score, zones, id) {
  const total = zones.reduce((a, z) => a + z.w, 0);
  let pos = null, acc = 0;
  if (score !== null && score !== undefined) {
    for (const z of zones) {
      if (score <= z.to || z.to === Infinity) {
        const span = (z.to === Infinity ? z.from * 2 || 1 : z.to) - z.from;
        pos = acc + z.w * Math.max(0, Math.min(1, (score - z.from) / span));
        break;
      }
      acc += z.w;
    }
  }
  const track = el("div", { class: "gtrack" }, ...zones.map((z) => {
    const s = el("span", { class: `z ${z.cls}`, title: z.title }); s.style.width = `${(100 * z.w) / total}%`; return s;
  }));
  if (pos !== null) { const m = el("span", { class: "gmark", title: `score ${fmtScore(score)}` }); m.style.left = `${(100 * pos) / total}%`; track.appendChild(m); }
  const ticks = el("div", { class: "gticks" });
  let a = 0;
  for (const z of zones.slice(0, -1)) { a += z.w; const t = el("span", { text: fmtScore(z.to) }); t.style.left = `${(100 * a) / total}%`; ticks.appendChild(t); }
  return el("div", { class: "gauge", id }, el("div", { class: "gl" }, el("span", { text: label }), el("b", { text: fmtScore(score) })), track, ticks);
}

const blankGauge = (label, id, note) => el("div", { class: "gauge", id }, el("div", { class: "gl" }, el("span", { text: label }), el("b", { text: "—" })),
  el("div", { class: "gnote", text: note }));

export function gauges(detail) {
  const d = detail.decision;
  if (!d || !d.thresholds) return el("div", { class: "note", text: "No decision recorded yet." });
  const t = d.thresholds;
  const cloudGauge = (w) => gauge("Cloud anomaly score", d.cloud_score, [
    { cls: "normal", from: 0, to: t.cloud_tau, w: 6, title: `accept ≤ ${fmtScore(t.cloud_tau)}` },
    { cls: "anomaly", from: t.cloud_tau, to: Infinity, w: 4, title: `reject > ${fmtScore(t.cloud_tau)}` }], "g-cloud");
  if (t.cloud_only) {
    return el("div", null,
      el("div", { class: "gauges" }, blankGauge("Edge anomaly score", "g-edge", "This category has no edge model: every part is inspected by PatchCore."), cloudGauge()),
      el("div", { class: "gnote" }, `Green: accepted (≤ ${fmtScore(t.cloud_tau)}) · red: rejected (> ${fmtScore(t.cloud_tau)}) · ` +
        `threshold from the stored PatchCore validation run · routing policy ${d.policy_id} (${d.policy_status}). Exact values shown.`));
  }
  const edge = gauge("Edge anomaly score", d.edge_score, [
    { cls: "normal", from: 0, to: t.normal_at_or_below, w: 4, title: `confident normal ≤ ${fmtScore(t.normal_at_or_below)}` },
    { cls: "uncertain", from: t.normal_at_or_below, to: t.anomaly_above, w: 2, title: "uncertain → cloud" },
    { cls: "anomaly", from: t.anomaly_above, to: Infinity, w: 4, title: `confident anomaly > ${fmtScore(t.anomaly_above)}` }], "g-edge");
  const escalated = ["uncertain", "no_edge_score"].includes(d.route_state);
  const cloud = escalated ? cloudGauge()
    : blankGauge("Cloud anomaly score", "g-cloud", `Not needed: the edge model was confident (${humanize(d.route_state)}). Cloud threshold ${fmtScore(t.cloud_tau)}.`);
  return el("div", null,
    el("div", { class: "gauges" }, edge, cloud),
    el("div", { class: "gnote" }, `Green: confident normal (≤ ${fmtScore(t.normal_at_or_below)}) · amber: uncertain, sent to PatchCore · ` +
      `red: confident anomaly (> ${fmtScore(t.anomaly_above)}) · routing policy ${d.policy_id} (${d.policy_status}). Zones are not to scale; exact values shown.`));
}

export function timings(detail) {
  const p = predictions(detail), d = detail.decision || {};
  const rows = [
    ["Edge model (decode → postprocess)", p.edge ? p.edge.timing_ms.total : null],
    ["Cloud model", p.cloud ? p.cloud.timing_ms.total : null],
    ["Cloud service handler", p.cloud && p.cloud.transport_ms ? p.cloud.transport_ms.service_handler : null],
    ["Cloud HTTP round trip", p.cloud && p.cloud.transport_ms ? p.cloud.transport_ms.round_trip : null],
    ["Acquisition queue wait", detail.queue_ms],
    ["Decision (pipeline start → final)", d.latency_ms],
    ["Capture → decision", d.deadline_ms !== null && d.deadline_ms !== undefined && d.time_left_ms !== null && d.time_left_ms !== undefined ? d.deadline_ms - d.time_left_ms : null],
  ];
  return el("table", { class: "timings", id: "timings" }, el("tbody", null,
    ...rows.map(([k, v]) => el("tr", null, el("td", { text: k }), el("td", { text: fmtMs(v) })))));
}

export function timeline(detail) {
  const steps = detail.timeline || [];
  if (!steps.length) return el("div", { class: "note", text: "No timeline." });
  const t0 = new Date(steps[0].utc).getTime();
  const sev = (s) => {
    const t = `${s.step} ${typeof s.detail === "object" && s.detail ? JSON.stringify(s.detail) : s.detail || ""}`;
    if (/\b(failed|failure|error)\b|_failure|_error/i.test(t)) return "bad";
    return /\b(unavailable|timeout|late|REVIEW|backlog)\b|_unavailable|_timeout|late_|held_for_review|backlog_full/.test(t) ? "warn" : "";
  };
  return el("ol", { class: "timeline", id: "timeline" }, ...steps.map((s) => el("li", null,
    el("span", { class: "t", text: `+${Math.max(0, new Date(s.utc).getTime() - t0)} ms` }),
    el("span", { class: `dot ${sev(s)}` }),
    el("span", { class: "s" }, s.step.replaceAll("_", " "),
      s.detail ? el("small", { text: fmtDetail(s.detail) }) : null))));
}

export function routeText(row) {
  if (row.route_state === "no_edge_score") return row.source === "cloud" ? "cloud only" : "cloud only, no verdict";
  if (row.route_state === "uncertain" || row.escalated) return row.source === "cloud" ? "edge → cloud" : "edge → cloud, no verdict";
  return "edge only";
}

export function thumbCard(row, isNew) {
  const a = el("a", { class: "thumb" + (isNew ? " new" : "") + (row.outcome ? ` o-${row.outcome}` : ""), href: `#/inspection/${row.item_id}`,
    title: `${row.filename || row.item_id}\n${row.category_key || ""}`, dataset: { item: row.item_id } },
  el("img", { src: `${API}/inspections/${row.item_id}/thumbnail`, alt: "", loading: "lazy" }),
  el("div", { class: "tb" }, badge(row.outcome), el("span", { class: "mono", text: shortId(row.item_id) }),
    el("span", { text: routeText(row) })));
  return a;
}
