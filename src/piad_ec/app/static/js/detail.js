// Inspection detail: GET /inspections/{id} (stored decision, predictions, gate record, events, timeline), with
// download, export and (confirmed) deletion of this record.
import * as api from "./api.js";
import * as C from "./components.js";
import { deleteInspections, download } from "./history.js";
import { badge, el, empty, fmtDetail, fmtMs, fmtScore, fmtTime, humanize, icon, sentence } from "./ui.js";

function predictionCard(p, thr, role, why) {
  if (!p) return el("div", { class: "card" }, el("h3", { class: "section-title", text: `${role} model` }),
    el("p", { class: "muted", text: why }));
  const t = p.timing_ms || {}, tr = p.transport_ms;
  return el("div", { class: "card", id: `det-${role.toLowerCase()}` },
    el("div", { class: "card-h" }, el("h3", null, icon(role === "Cloud" ? "cloud" : "cpu"), `${role} model`),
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
      el("dt", { text: "Model checksum" }), el("dd", { class: "mono", text: (p.model.checkpoint_sha256 || "").slice(0, 16) + "…" }),
      p.heatmap && p.heatmap.regions && p.heatmap.regions.regions && p.heatmap.regions.regions.length ? el("dt", { text: "Strongest response" }) : null,
      p.heatmap && p.heatmap.regions && p.heatmap.regions.regions && p.heatmap.regions.regions.length
        ? el("dd", { text: `${p.heatmap.regions.regions[0].location} · ${p.heatmap.regions.regions[0].area_pct.toFixed(1)} % of the image · ${p.heatmap.regions.spread} (${p.heatmap.regions.region_count} region${p.heatmap.regions.region_count === 1 ? "" : "s"})` }) : null,
      p.error ? el("dt", { text: "Error" }) : null, p.error ? el("dd", { text: fmtDetail(p.error) }) : null));
}

export async function mount(root, app) {
  const id = app.param;
  const r = id ? await api.get(`/inspections/${id}`) : { ok: false, status: 404, data: null };
  if (app.alive && !app.alive()) return;
  if (!r.ok) {
    root.replaceChildren(empty(r.status === 404 || r.status === 400 ? "Inspection not found" : "The inspection could not be loaded",
      r.status === 404 ? "It may have been deleted. Search the history for other inspections." : api.errText(r),
      el("div", null, el("a", { href: "#/history", text: "Back to inspection history" })), "search"));
    return;
  }
  const d = r.data, dec = d.decision || {}, t = dec.thresholds || {}, P = C.predictions(d);
  const cloudOnly = !!t.cloud_only;
  const errors = (d.events || []).filter((e) => !["duplicate_submission"].includes(e.kind));
  const del = el("button", { class: "btn danger", id: "det-delete", type: "button" }, icon("trash"), "Delete…");
  del.addEventListener("click", async () => {
    const res = await deleteInspections([d.item_id], { what: `Inspection ${d.item_id.slice(0, 8)} (${d.filename || "no file name"})` });
    if (res) app.navigate("#/history");
  });
  root.replaceChildren(el("div", { class: "stack" },
    el("div", { class: "actions", id: "det-actions" }, el("a", { class: "back", href: "#/history" }, icon("back"), "Inspection history"), el("span", { class: "spacer" }),
      el("a", { class: "btn", id: "det-download", href: `${api.API}/inspections/${d.item_id}/image?download=true`, download: "" }, icon("image"), "Download image"),
      el("button", { class: "btn", id: "det-export", type: "button", onclick: () => download(`${api.API}/exports/inspections.zip?heatmaps=true&ids=${d.item_id}`) }, icon("archive"), "Export ZIP"),
      del),
    el("div", { class: "card stage" }, C.header(d, { linkToDetail: false }), C.images(d, { original: "det-image", edge: "det-edge-hm", cloud: "det-cloud-hm" }), C.regions(d), C.gauges(d)),
    el("div", { class: "grid g-2" },
      el("div", { class: "card" }, el("h3", { class: "section-title", text: "Decision" }),
        el("dl", { class: "kv", id: "det-decision" },
          el("dt", { text: "Final outcome" }), el("dd", null, badge(dec.outcome)),
          el("dt", { text: "Decided by" }), el("dd", { text: C.decidedBy(dec) }),
          el("dt", { text: "Basis" }), el("dd", { text: sentence(dec.basis) || "—" }),
          el("dt", { text: "Routing state" }), el("dd", { text: sentence(dec.route_state) || "—" }),
          el("dt", { text: "Reason" }), el("dd", { class: "mono", text: dec.reason || "—" }),
          el("dt", { text: "Policy" }), el("dd", { text: `${dec.policy_id || "—"} (${dec.policy_status || "—"})` }),
          el("dt", { text: "Decided" }), el("dd", { text: `${fmtTime(dec.decided_utc)} UTC · ${fmtMs(dec.latency_ms)}` }),
          el("dt", { text: "Deadline" }), el("dd", { text: dec.deadline_ms == null ? "none" : `${dec.deadline_ms} ms · ${dec.deadline_met ? "met" : "missed"} (${fmtMs(dec.time_left_ms)} left)` })),
        el("p", { class: "note", id: "det-reason", text: d.routing_explanation }),
        el("h3", { class: "section-title", text: "Reject gate" }),
        d.actuation ? el("dl", { class: "kv", id: "det-actuation" },
          el("dt", { text: "Command" }), el("dd", null, el("b", { text: C.gateText(d.actuation.command) }), el("span", { class: "muted mono", text: ` ${d.actuation.command}` })),
          el("dt", { text: "Device" }), el("dd", { text: `${d.actuation.actuator} (${d.actuation.simulated ? "simulated" : "physical"})` }),
          el("dt", { text: "Result" }), el("dd", { text: `${d.actuation.ok ? "ok" : "failed"}${d.actuation.detail ? " · " + d.actuation.detail : ""}` }),
          el("dt", { text: "Issued" }), el("dd", { text: fmtTime(d.actuation.issued_utc) + " UTC" })) : el("p", { class: "muted", text: "No gate command recorded." })),
      el("div", { class: "card" }, el("h3", { class: "section-title", text: "Processing timeline" }), C.timeline(d),
        el("h3", { class: "section-title", text: "Timing" }), C.timings(d))),
    el("div", { class: "grid g-2" },
      predictionCard(P.edge, cloudOnly ? "—" : `confident normal ≤ ${fmtScore(t.normal_at_or_below)} · confident anomaly > ${fmtScore(t.anomaly_above)}`, "Edge",
        cloudOnly ? "This product category has no edge model; PatchCore inspects every part." : "No edge prediction stored."),
      predictionCard(P.cloud, `reject > ${fmtScore(t.cloud_tau)}`, "Cloud", "No cloud prediction: the item was decided at the edge, or no valid cloud result arrived in time.")),
    el("div", { class: "card", id: "det-events" }, el("h3", { class: "section-title", text: "Events, errors and late results" }),
      errors.length || P.late.length ? el("ul", { class: "errlist" },
        ...P.late.map((x) => el("li", null, el("span", { class: "k", text: `late ${x.role} result` }), el("span", { text: `score ${fmtScore(x.score)}, status ${x.status}; stored after the decision, never applied` }))),
        ...errors.map((e) => el("li", null, el("span", { class: "k", text: humanize(e.kind) }), el("span", null, el("span", { class: "muted", text: `${fmtTime(e.utc, false)} UTC · ` }), fmtDetail(e.detail)))))
        : el("p", { class: "muted", text: "No errors, warnings or late results recorded for this inspection." })),
    el("div", { class: "card" }, el("h3", { class: "section-title", text: "Record" }),
      el("dl", { class: "kv" },
        el("dt", { text: "Inspection ID" }), el("dd", { class: "mono", text: d.item_id }),
        el("dt", { text: "Item reference" }), el("dd", { class: "mono", text: d.item_ref || "—" }),
        el("dt", { text: "Session" }), el("dd", { class: "mono", text: d.session_id || "— (single image upload)" }),
        el("dt", { text: "Frame" }), el("dd", { text: d.frame_seq ?? "—" }),
        el("dt", { text: "Image SHA-256" }), el("dd", { class: "mono", text: d.image_sha256 || "—" }),
        el("dt", { text: "Captured / submitted" }), el("dd", { text: `${fmtTime(d.capture_utc)} / ${fmtTime(d.submitted_utc)} UTC` })))));
}
