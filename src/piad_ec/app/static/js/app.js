// Application shell: hash router, live-update connection (Server-Sent Events), top status bar.
//
// Live updates: one EventSource on /api/v1/events.
//  - `inspection` events carry the decision sequence as event id; the browser resends it as Last-Event-ID when it
//    reconnects, and the server replays exactly the decisions that were missed (no duplicates, nothing lost).
//  - If the connection is closed for good (e.g. the backend was restarted and refused the stream), a new EventSource
//    is opened with ?since=<last id> after a back-off; pages receive `resync` and reload their state from the API.
// Status chips keep a machine-readable state in data-state (ready / degraded / not_ready / unreachable; live /
// connecting / reconnecting / offline) next to the text shown to the operator.
import * as api from "./api.js";
import { $, el, setChip, sentence } from "./ui.js";

const PAGES = {
  live: { title: "Live inspection", sub: "Run the line: choose an image source, watch every part inspected and decided", load: () => import("./live.js") },
  history: { title: "Inspection history", sub: "Every recorded inspection: search, review, export or remove", load: () => import("./history.js") },
  inspection: { title: "Inspection detail", sub: "Complete record of one inspection decision", load: () => import("./detail.js"), nav: "history" },
  overview: { title: "Production overview", sub: "Throughput, outcomes, quality and latency for any time range", load: () => import("./overview.js") },
  assistant: { title: "Assistant", sub: "Ask about results, defects and maintenance (rule-based answers from the stored records)", load: () => import("./assistant.js") },
  system: { title: "System health", sub: "Services, models, routing policy, station hardware and measured latency", load: () => import("./system.js") },
  data: { title: "Data management", sub: "Storage use, exports and safe removal of recorded inspections", load: () => import("./data.js") },
};

// ------------------------------------------------------------------ tiny event hub
const handlers = new Map();
export function on(type, fn) {
  if (!handlers.has(type)) handlers.set(type, new Set());
  handlers.get(type).add(fn);
  return () => handlers.get(type).delete(fn);
}
function emit(type, data) { for (const fn of handlers.get(type) || []) { try { fn(data); } catch (e) { console.error(e); } } }

// ------------------------------------------------------------------ live-update connection
export const live = { state: "connecting", lastId: null, es: null, everConnected: false, downSince: null, retryMs: 1000 };

function connect() {
  const url = "/api/v1/events" + (live.lastId !== null ? `?since=${live.lastId}` : "");
  const es = new EventSource(url);
  live.es = es;
  setLive("connecting");
  es.addEventListener("open", () => {
    const wasDown = live.downSince !== null;
    live.retryMs = 1000;
    setLive("live");
    if (wasDown || live.everConnected) { live.downSince = null; emit("resync", { reason: "reconnected" }); refreshStatus(); }
    live.everConnected = true;
  });
  es.addEventListener("hello", (e) => {
    const d = JSON.parse(e.data);
    if (live.lastId === null) live.lastId = d.latest_decision_seq;   // first connection: start from "now"
  });
  es.addEventListener("inspection", (e) => {
    const row = JSON.parse(e.data);
    if (e.lastEventId) live.lastId = Number(e.lastEventId);
    emit("inspection", row);
  });
  es.addEventListener("session", (e) => { const v = JSON.parse(e.data); emit("session", v); renderSessionChip(v); });
  es.addEventListener("resync", (e) => emit("resync", JSON.parse(e.data)));
  // the backend re-checks the cloud every ~2 s and pushes a change at once
  es.addEventListener("system", (e) => { const d = JSON.parse(e.data); refreshStatus(); emit("system", d); });
  es.addEventListener("error", () => {
    if (live.downSince === null) live.downSince = Date.now();
    if (es.readyState === EventSource.CLOSED) {          // the browser gave up: reconnect ourselves with a back-off
      setLive("offline");
      setTimeout(() => { if (live.es === es) connect(); }, live.retryMs);
      live.retryMs = Math.min(live.retryMs * 2, 15000);
    } else {
      setLive("reconnecting");                            // the browser retries by itself (server asked: 3 s)
    }
    refreshStatus();
  });
}

function setLive(state) {
  live.state = state;
  setChip("chip-live", state, { live: "Connected", connecting: "Connecting", reconnecting: "Reconnecting", offline: "Offline" }[state],
    state === "live" ? "ok" : state === "offline" ? "bad" : "warn");
  emit("connection", { state });
}

// ------------------------------------------------------------------ status bar
const CHECK_LABEL = { database: "the database", storage: "image storage", edge_models: "the edge models", cloud_service: "the cloud service" };
export async function refreshStatus() {
  const r = await api.get("/health/ready");
  const banner = $("conn-banner");
  if (r.status === 0) {
    setChip("chip-backend", "unreachable", "Unreachable", "bad");
    setChip("chip-cloud", "unknown", "Unknown", "");
    banner.textContent = "The inspection service is not reachable. Showing the last data received; reconnecting automatically.";
    banner.className = "banner bad";
    return;
  }
  const st = r.data.status;
  setChip("chip-backend", st, { ready: "Ready", degraded: "Degraded", not_ready: "Not ready" }[st] || sentence(st),
    st === "ready" ? "ok" : st === "degraded" ? "warn" : "bad");
  const cs = r.data.checks.cloud_service;
  setChip("chip-cloud", cs.ok ? "reachable" : cs.configured ? "unreachable" : "not_configured",
    cs.ok ? "Reachable" : cs.configured ? "Unreachable" : "Not configured", cs.ok ? "ok" : "bad");
  if (st === "ready") { banner.className = "banner hidden"; banner.textContent = ""; }
  else {
    banner.className = "banner" + (st === "not_ready" ? " bad" : "");
    const failed = Object.entries(r.data.checks).filter(([, v]) => !v.ok).map(([k]) => CHECK_LABEL[k] || sentence(k));
    banner.textContent = st === "degraded"
      ? "Degraded: the cloud model is unavailable. Parts that need it are held for REVIEW; nothing is accepted or rejected on a guess."
      : `Not ready: a problem with ${failed.join(", ")}. Inspections are paused until it is resolved.`;
  }
  const s = await api.get("/sessions/current");
  if (s.ok) renderSessionChip(s.data.session);
}

function renderSessionChip(v) {
  if (!v || !["created", "running", "paused", "stopping"].includes(v.state)) { setChip("chip-session", "none", "None", ""); return; }
  const src = { folder: "Folder", browser_camera: "Browser camera", device_camera: "Device camera" }[v.source_type] || v.source_type;
  setChip("chip-session", v.state, `${src} · ${v.state}`, v.state === "running" ? "ok" : "warn");
}

// ------------------------------------------------------------------ router
let current = { unmount: null, token: 0 };
export function navigate(hash) { location.hash = hash; }

export function parseHash() {
  const h = location.hash.replace(/^#\/?/, "") || "live";
  const [path, query] = h.split("?");
  const [name, ...rest] = path.split("/");
  return { name: PAGES[name] ? name : "live", param: rest.join("/") || null, query: new URLSearchParams(query || "") };
}

async function route() {
  const r = parseHash();
  const page = PAGES[r.name];
  const token = ++current.token;
  if (current.unmount) { try { current.unmount(); } catch (e) { console.error(e); } current.unmount = null; }
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === (page.nav || r.name)));
  $("page-title").textContent = page.title;
  $("page-sub").textContent = page.sub || "";
  document.title = `${page.title} · PIAD Inspect`;
  const view = $("view");
  view.replaceChildren(el("div", { class: "card" }, el("span", { class: "skel" }), el("span", { class: "skel" }), el("span", { class: "skel" })));
  const mod = await page.load();
  if (token !== current.token) return;                 // navigated away while loading
  view.replaceChildren();
  // `alive()` lets a page stop async work that finishes after the user has navigated away
  const alive = () => token === current.token;
  let unmount = null;
  try {
    unmount = (await mod.mount(view, { param: r.param, query: r.query, on, navigate, live, refreshStatus, alive })) || null;
  } catch (e) {
    if (!alive()) return;                               // the page was left while it was still loading: not an error
    console.error(e);
    view.replaceChildren(el("div", { class: "empty" }, el("strong", { text: "This page could not be displayed" }),
      el("div", { text: "Reload the page. If the problem continues, check System health." })));
  }
  if (!alive()) { if (unmount) { try { unmount(); } catch (e) { console.error(e); } } return; }
  current.unmount = unmount;
}

async function init() {
  const root = await api.get("/system/status");
  if (root.ok) {
    const v = root.data.version || {};
    $("build").textContent = v.git_commit ? v.git_commit.slice(0, 7) : (v.package ? `v${v.package}` : "local");
    $("build").title = [v.api, v.git_commit, v.git_dirty ? "with local changes" : ""].filter(Boolean).join(" · ");
  }
  window.addEventListener("hashchange", route);
  connect();
  refreshStatus();
  setInterval(() => { if (document.visibilityState === "visible") refreshStatus(); }, 10000);
  route();
}

init();
export { el };
