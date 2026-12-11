// System health: /health/ready, /system/status (pipeline, models, acquisition, GPU, errors), /models, /stats/latency.
// GPU figures are shown only as reported (nvidia-smi on the backend machine, torch allocators); otherwise "unavailable".
import * as api from "./api.js";
import { el, empty, fmtDetail, fmtMs, fmtNum, fmtTime, humanize, icon, poll, throttle } from "./ui.js";

const card = (title, sub, ...body) => el("div", { class: "card" }, el("div", { class: "card-h" }, el("h2", { text: title }), sub ? el("span", { class: "sub", text: sub }) : null), ...body);
const kv = (id, pairs) => el("dl", { class: "kv", id }, ...pairs.flatMap(([k, v]) => [el("dt", { text: k }), v instanceof Node ? el("dd", null, v) : el("dd", { text: v ?? "—" })]));
const pill = (ok, yes, no, warn) => el("span", { class: "pill " + (ok ? "ok" : warn ? "warn" : "bad"), text: ok ? yes : no });
const unavailable = (why) => el("span", { class: "muted", text: `unavailable${why ? " (" + why + ")" : ""}` });

function meter(frac, cls) { const m = el("div", { class: "meter " + (cls || "") }); const s = el("span"); s.style.width = `${Math.min(100, 100 * frac).toFixed(1)}%`; m.appendChild(s); return m; }

export async function mount(root, app) {
  const st = { alive: true };
  const body = el("div", { class: "stack", id: "sys-body" });
  root.replaceChildren(body);

  async function load() {
    const [ready, sys, models, lat, sess, asst] = await Promise.all([api.get("/health/ready"), api.get("/system/status"), api.get("/models"),
      api.get("/stats/latency"), api.get("/sessions/current"), api.get("/assistant/status")]);
    if (!st.alive || (app.alive && !app.alive())) return;
    if (ready.status === 0 || !sys.ok) {
      body.replaceChildren(empty("Station unreachable", "The system status cannot be read. The page retries automatically; values reappear when the station answers.", null, "alert"));
      return;
    }
    render(ready.data, sys.data, models.ok ? models.data : null, lat.ok ? lat.data : null, sess.ok ? sess.data.session : null, asst.ok ? asst.data : null);
  }

  function render(rd, s, m, l, sess, asst) {
    const ch = rd.checks;
    const health = card("Inspection service", `status at ${fmtTime(rd.utc, false)} UTC`,
      kv("sys-backend", [
        ["Readiness", el("span", { class: "pill " + (rd.status === "ready" ? "ok" : rd.status === "degraded" ? "warn" : "bad"), text: rd.status })],
        ["Database", ch.database.ok ? `ok · schema v${ch.database.schema_version} · ${fmtNum(s.database.inspections)} inspections` : ch.database.error],
        ["Storage", ch.storage.ok ? "writable" : ch.storage.error],
        ["Uptime", `${(s.uptime_s / 3600).toFixed(2)} h (since ${fmtTime(s.started_utc)} UTC)`],
        ["Version", `${s.version.api} · commit ${(s.version.git_commit || "unknown").slice(0, 10)}${s.version.git_dirty ? " (dirty)" : ""}`],
        ["Live updates", `${s.live_updates.subscribers} connected screen(s) · ${fmtNum(s.live_updates.published)} events published`],
      ]));
    const edgeRows = Object.entries(ch.edge_models.categories).map(([k, v]) => {
      const info = m ? m.edge.find((x) => x.category_key === k) : null;
      return el("tr", null, el("td", { text: k }), el("td", { text: info ? info.registry_id : "—" }),
        el("td", null, el("span", { class: "pill warn", text: info ? info.status : "—" })),
        el("td", null, pill(v.loaded, "loaded", "not loaded")), el("td", { text: info ? info.device || "—" : "—" }), el("td", { text: v.error || "" }));
    });
    const edge = el("div", { class: "card flush" }, el("div", { class: "card-h pad-h" }, el("h2", null, icon("cpu"), "Edge models"),
      el("span", { class: "sub", text: "EfficientAD-S pilot: not validated for production; known lighting sensitivity" })),
    el("div", { class: "table-wrap" }, el("table", { class: "tbl", id: "sys-edge" }, el("thead", null, el("tr", null,
      ...["Category", "Model", "Status", "Loaded", "Device", "Error"].map((h) => el("th", { text: h })))), el("tbody", null, ...edgeRows))));
    const c = s.cloud, cs = c.service_status || {};
    const cloud = card("Cloud model service", "PatchCore, separate inference service",
      kv("sys-cloud", [
        ["Reachable", pill(c.reachable, "reachable", "unreachable")],
        ["Health status", c.status || (c.error ? c.error : "—")],
        ["Probe latency", fmtMs(c.probe_latency_ms)],
        ["Categories served", c.reachable ? fmtNum(c.models_ready) : "—"],
        ["Requests (service counters)", cs.available && cs.requests ? Object.entries(cs.requests).map(([k, v]) => `${k} ${v}`).join(" · ") : unavailable(cs.error)],
        ["Service uptime", cs.available && cs.uptime_s != null ? `${(cs.uptime_s / 3600).toFixed(2)} h` : unavailable(cs.error)],
        ["Pipeline backlog", `${s.pipeline.cloud_backlog} / ${s.pipeline.max_cloud_backlog} escalations in flight`],
        ["Cloud wait limit / deadline", `${s.pipeline.cloud_timeout_ms ?? "—"} ms / ${s.pipeline.deadline_ms ?? "—"} ms`],
        ["If unavailable", "parts that need the cloud model are held for REVIEW"],
      ]));
    // acquisition
    const a = s.acquisition || {}, act = a.active_session;
    const cnt = sess ? sess.counters : null;
    const q = act ? act.queue : null;
    const acq = card("Image acquisition", "active image source",
      act ? kv("sys-acq", [
        ["Source", `${humanize(act.source_type)} · ${act.category_key}`], ["Session", el("span", null, el("span", { class: `state ${act.state}`, text: act.state }), ` ${act.session_id.slice(0, 8)}`)],
        ["Queue", q ? el("div", null, `${q.depth} / ${q.capacity} (${humanize(q.policy)}) · high-water ${q.high_water}`, meter(q.depth / q.capacity, q.depth >= q.capacity ? "bad" : "")) : "not started"],
        ["Frames", cnt ? `captured ${fmtNum(cnt.captured)} · submitted ${fmtNum(cnt.submitted)} · processed ${fmtNum(cnt.processed)} · dropped ${fmtNum(cnt.dropped)} · failed ${fmtNum(sess.failed)}` : "—"],
        ["Workers busy", `${act.busy_workers} / ${a.inspection_workers}`],
      ]) : el("div", { id: "sys-acq" }, el("p", { class: "muted", text: "No active source." }),
        a.last_session ? kv("sys-acq-last", [["Last session", `${humanize(a.last_session.source_type)} · ${a.last_session.state} (${humanize(a.last_session.end_reason) || "—"})`]]) : null),
      a.interrupted_at_startup && a.interrupted_at_startup.length ? el("p", { class: "note warn small", text: `${a.interrupted_at_startup.length} session(s) were left active by a previous backend process and marked interrupted.` }) : null);
    // GPU
    const g = s.gpu || {}, dev = g.backend_process && g.backend_process.devices, proc = g.backend_process && g.backend_process.process,
      tb = g.backend_process && g.backend_process.torch, tc = g.cloud_service;
    const gpuRows = [];
    if (dev && dev.available) {
      for (const x of dev.gpus) {
        gpuRows.push([`GPU ${x.index}`, `${x.name}`]);
        gpuRows.push(["Memory (whole device)", x.memory_total_mib ? el("div", null, `${fmtNum(x.memory_used_mib)} / ${fmtNum(x.memory_total_mib)} MiB`, meter(x.memory_used_mib / x.memory_total_mib)) : unavailable()]);
        gpuRows.push(["Utilisation / temperature", `${x.utilization_pct ?? "—"} % / ${x.temperature_c ?? "—"} °C`]);
      }
    } else gpuRows.push(["Inference device", "CPU (GPU metrics unavailable: no NVIDIA GPU in use)"]);
    if (dev && dev.available) {
      gpuRows.push(["Backend process", proc && proc.available ? `${fmtNum(proc.memory_used_mib)} MiB (nvidia-smi)` : unavailable(proc && proc.error)]);
      gpuRows.push(["Backend torch allocator", tb && tb.available ? `allocated ${fmtNum(tb.allocated_mib)} MiB · reserved ${fmtNum(tb.reserved_mib)} MiB` : unavailable(tb && tb.error)]);
      gpuRows.push(["Cloud service torch allocator", tc && tc.available ? `allocated ${fmtNum(tc.allocated_mb)} MiB · reserved ${fmtNum(tc.reserved_mb)} MiB` : unavailable(tc && tc.error)]);
    }
    const gpu = card("Compute", dev && dev.available ? "GPU, as reported by nvidia-smi and torch" : "models run on the CPU", kv("sys-gpu", gpuRows),
      dev && dev.available ? el("p", { class: "note small", text: "Device figures come from nvidia-smi; per-process figures from each process's torch allocator. The cloud service shares the same GPU." }) : null);
    // latency
    const p = (d) => (d && d.n ? `${fmtMs(d.p50)} / ${fmtMs(d.p90)}` : "—");
    const latency = l ? card("Latency (measured, median / p90)", "all recorded inspections", kv("sys-latency", [
      ["Edge inference", p(l.inference_ms.edge)], ["Cloud inference", p(l.inference_ms.cloud)],
      ["Cloud HTTP round trip", p(l.cloud_call_ms.round_trip)], ["Decision, edge-only", p(l.decision_latency_ms.edge_only)],
      ["Decision, escalated", p(l.decision_latency_ms.escalated)], ["Decision, all", p(l.decision_latency_ms.all)],
    ])) : card("Latency", null, unavailable());
    // errors
    const errs = s.recent_errors || [];
    const errors = el("div", { class: "card", id: "sys-errors" }, el("div", { class: "card-h" }, el("h2", null, icon("alert"), "Recent operational errors"),
      el("span", { class: "sub", text: "model failures, invalid outputs, cloud backlog, gate" })),
    errs.length ? el("ul", { class: "errlist" }, ...errs.map((e) => el("li", null,
      el("span", null, el("span", { class: "k", text: humanize(e.kind) }), el("div", { class: "muted small", text: `${fmtTime(e.utc)} UTC` })),
      el("span", null, e.item_id ? el("a", { href: `#/inspection/${e.item_id}`, class: "mono", text: e.item_id.slice(0, 8) }) : null, " ",
        el("span", { class: "muted", text: fmtDetail(e.detail).slice(0, 260) })))))
      : el("p", { class: "muted", text: "No operational errors recorded." }));
    const f4 = (x) => (x === null || x === undefined ? "—" : Number(x).toFixed(4));
    const policy = m ? el("div", { class: "card flush", id: "sys-policy" }, el("div", { class: "card-h pad-h" }, el("h2", null, icon("gate"), "Routing policy"),
      el("span", { class: "sub", text: `${m.routing.length} product categories · ${m.routing.filter((r) => r.thresholds.cloud_only).length} inspected by PatchCore only` })),
    el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
      el("thead", null, el("tr", null, ...["Category", "Models", "Edge: normal ≤", "Edge: anomaly >", "Cloud: reject >", "Policy"].map((h, i) => el("th", { class: i >= 2 && i <= 4 ? "r" : null, text: h })))),
      el("tbody", null, ...m.routing.map((r) => el("tr", { id: `sys-policy-${r.category_key.replaceAll("/", "-")}` },
        el("td", { text: r.category_key }), el("td", { text: r.thresholds.cloud_only ? "PatchCore only" : "EfficientAD-S → PatchCore" }),
        el("td", { class: "r", text: f4(r.thresholds.normal_at_or_below) }), el("td", { class: "r", text: f4(r.thresholds.anomaly_above) }),
        el("td", { class: "r", text: f4(r.thresholds.cloud_tau) }),
        el("td", null, el("span", { class: "pill " + (r.status === "demo" ? "warn" : "ok"), text: r.status === "demo" ? "demo" : r.status, title: r.label }))))))),
    el("p", { class: "note small pad-h", text: "Demo routing: thresholds derived from validation images, not a calibrated production policy. PatchCore-only categories use the stored PatchCore validation threshold (5 % false-rejection rate)." })) : null;
    // station hardware
    const h = s.host || {};
    const station = card("Station computer", "the machine running the inspection service", kv("sys-host", [
      ["Processor", h.processor || "—"], ["Logical cores", h.logical_cores ?? "—"],
      ["Memory", h.memory_total_gb ? `${h.memory_total_gb} GB total · ${h.memory_available_gb ?? "—"} GB available` : "—"],
      ["Operating system", h.operating_system || "—"], ["Architecture / Python", `${h.architecture || "—"} · Python ${h.python || "—"}`],
      ["Edge model device", (m && m.edge && m.edge[0] && m.edge[0].device) || "—"],
    ]));
    // assistant (rule-based, offline)
    const L = asst;
    const assistantCard = card("Inspection assistant", "rule-based · offline",
      L ? kv("sys-assistant", [
        ["Method", "built-in rules over the stored records (no language model, no internet)"],
        ["Query functions", String((L.query_functions || []).length)],
        ["Data", L.data_basis || "—"],
        ["Access", "read-only"],
      ]) : unavailable());
    body.replaceChildren(el("div", { class: "grid g-3" }, health, cloud, acq), el("div", { class: "grid g-3" }, station, gpu, assistantCard),
      edge, el("div", { class: "grid g-2" }, latency, errors), policy || el("div"));
  }

  const stop = poll(load, 5000);                              // every 5 s while the tab is visible
  const refresh = throttle(load, 2000);
  const offs = [app.on("session", refresh), app.on("resync", load)];
  return () => { st.alive = false; stop(); offs.forEach((f) => f()); };
}
