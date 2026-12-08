// Inspection detail: GET /inspections/{id} (stored decision, predictions, actuation, events, timeline).
import * as api from "./api.js";
import * as C from "./components.js";
import { badge, el, empty, fmtDetail, fmtMs, fmtScore, fmtTime, humanize } from "./ui.js";

function predictionCard(p, thr, role) {
  if (!p) return el("div", { class: "card" }, el("h3", { class: "section-title", text: `${role} prediction` }),
    el("p", { class: "muted", text: role === "Cloud" ? "No cloud prediction: the item was not escalated, or no valid cloud result arrived." : "No edge prediction stored." }));
  const t = p.timing_ms || {}, tr = p.transport_ms;
  return el("div", { class: "card", id: `det-${role.toLowerCase()}` },
    el("div", { class: "card-h" }, el("h3", { text: `${role} prediction` }),
      el("span", { class: "pill " + (p.model_status === "EXPERIMENTAL" ? "warn" : "info"), text: humanize(p.model_status) || "—" })),
    el("dl", { class: "kv" },
      el("dt", { text: "Model" }), el("dd", { text: `${p.model.name} · ${p.model.version}` }),
      el("dt", { text: "Status" }), el("dd", { text: p.status + (p.late ? " (late: stored, not applied)" : "") }),
      el("dt", { text: "Score" }), el("dd", { class: "num", text: fmtScore(p.score) }),
      el("dt", { text: "Threshold(s)" }), el("dd", { text: thr }),
      el("dt", { text: "Threshold set" }), el("dd", { class: "mono", text: p.threshold_set_id || "—" }),
      el("dt", { text: "Device" }), el("dd", { text: p.device || "—" }),
      el("dt", { text: "Timing" }), el("dd", { class: "num", text: ["decode", "preprocess", "inference", "postprocess", "total"].filter((k) => t[k] != null).map((k) => `${k} ${Number(t[k]).toFixed(1)}`).join(" · ") + " ms" }),
      tr ? el("dt", { text: "Transport" }) : null,
      tr ? el("dd", { class: "num", text: `round trip ${fmtMs(tr.round_trip)} · service ${fmtMs(tr.service_handler)} · network+HTTP ${fmtMs(tr.network_and_http_overhead)}` }) : null,
      el("dt", { text: "Request ID" }), el("dd", { class: "mono", text: p.request_id }),
      el("dt", { text: "Checkpoint" }), el("dd", { class: "mono", text: (p.model.checkpoint_sha256 || "").slice(0, 16) + "…" }),
      p.error ? el("dt", { text: "Error" }) : null, p.error ? el("dd", { text: fmtDetail(p.error) }) : null));
}

export async function mount(root, app) {
  const id = app.param;
  const r = id ? await api.get(`/inspections/${id}`) : { ok: false, status: 404, data: null };
  if (!r.ok) {
    root.replaceChildren(empty(r.status === 404 || r.status === 400 ? "Inspection not found" : "Could not load the inspection", api.errText(r),
      el("div", null, el("a", { href: "#/history", text: "Back to history" }))));
    return;
  }
  const d = r.data, dec = d.decision || {}, t = dec.thresholds || {}, P = C.predictions(d);
  const errors = (d.events || []).filter((e) => !["duplicate_submission"].includes(e.kind));
  root.replaceChildren(el("div", { class: "stack" },
    el("div", null, el("a", { class: "back", href: "#/history", text: "← Back to inspection history" })),
    el("div", { class: "card" }, C.header(d, { linkToDetail: false }), C.images(d, { original: "det-image", edge: "det-edge-hm", cloud: "det-cloud-hm" }), C.gauges(d)),
    el("div", { class: "grid g-2" },
      el("div", { class: "card" }, el("h3", { class: "section-title", text: "Decision" }),
        el("dl", { class: "kv", id: "det-decision" },
          el("dt", { text: "Final outcome" }), el("dd", null, badge(dec.outcome)),
          el("dt", { text: "Decided by" }), el("dd", { text: C.decidedBy(dec) }),
          el("dt", { text: "Basis" }), el("dd", { text: humanize(dec.basis) || "—" }),
          el("dt", { text: "Routing state" }), el("dd", { text: humanize(dec.route_state) || "—" }),
          el("dt", { text: "Reason" }), el("dd", { class: "mono", text: dec.reason || "—" }),
          el("dt", { text: "Policy" }), el("dd", { text: `${dec.policy_id || "—"} (${dec.policy_status || "—"})` }),
          el("dt", { text: "Decided" }), el("dd", { text: `${fmtTime(dec.decided_utc)} UTC · ${fmtMs(dec.latency_ms)}` }),
          el("dt", { text: "Deadline" }), el("dd", { text: dec.deadline_ms == null ? "none" : `${dec.deadline_ms} ms · ${dec.deadline_met ? "met" : "missed"} (${fmtMs(dec.time_left_ms)} left)` })),
        el("p", { class: "note", id: "det-reason", text: d.routing_explanation }),
        el("h3", { class: "section-title", text: "Actuator" }),
        d.actuation ? el("dl", { class: "kv", id: "det-actuation" },
          el("dt", { text: "Command" }), el("dd", { text: d.actuation.command }),
          el("dt", { text: "Actuator" }), el("dd", { text: `${d.actuation.actuator} (${d.actuation.simulated ? "simulated" : "physical"})` }),
          el("dt", { text: "Result" }), el("dd", { text: `${d.actuation.ok ? "ok" : "failed"}${d.actuation.detail ? " · " + d.actuation.detail : ""}` }),
          el("dt", { text: "Issued" }), el("dd", { text: fmtTime(d.actuation.issued_utc) + " UTC" })) : el("p", { class: "muted", text: "No actuator command recorded." })),
      el("div", { class: "card" }, el("h3", { class: "section-title", text: "Processing timeline" }), C.timeline(d),
        el("h3", { class: "section-title", text: "Timing" }), C.timings(d))),
    el("div", { class: "grid g-2" },
      predictionCard(P.edge, `confident normal ≤ ${fmtScore(t.normal_at_or_below)} · confident anomaly > ${fmtScore(t.anomaly_above)}`, "Edge"),
      predictionCard(P.cloud, `reject > ${fmtScore(t.cloud_tau)}`, "Cloud")),
    el("div", { class: "card", id: "det-events" }, el("h3", { class: "section-title", text: "Events, errors and late results" }),
      errors.length || P.late.length ? el("ul", { class: "errlist" },
        ...P.late.map((x) => el("li", null, el("span", { class: "k", text: `late ${x.role} result` }), el("span", { text: `score ${fmtScore(x.score)}, status ${x.status}; stored after the decision, never applied` }))),
        ...errors.map((e) => el("li", null, el("span", { class: "k", text: humanize(e.kind) }), el("span", null, el("span", { class: "muted", text: `${fmtTime(e.utc, false)} UTC · ` }), fmtDetail(e.detail)))))
        : el("p", { class: "muted", text: "No errors, warnings or late results recorded for this inspection." })),
    el("div", { class: "card" }, el("h3", { class: "section-title", text: "Record" }),
      el("dl", { class: "kv" },
        el("dt", { text: "Inspection ID" }), el("dd", { class: "mono", text: d.item_id }),
        el("dt", { text: "Item ref" }), el("dd", { class: "mono", text: d.item_ref || "—" }),
        el("dt", { text: "Session" }), el("dd", { class: "mono", text: d.session_id || "— (API upload)" }),
        el("dt", { text: "Frame" }), el("dd", { text: d.frame_seq ?? "—" }),
        el("dt", { text: "Image SHA-256" }), el("dd", { class: "mono", text: d.image_sha256 || "—" }),
        el("dt", { text: "Captured / submitted" }), el("dd", { text: `${fmtTime(d.capture_utc)} / ${fmtTime(d.submitted_utc)} UTC` })))));
}
