// Application shell: hash router, live-update connection (Server-Sent Events), top status bar.
//
// Live updates: one EventSource on /api/v1/events.
//  - `inspection` events carry the decision sequence as event id; the browser resends it as Last-Event-ID when it
//    reconnects, and the server replays exactly the decisions that were missed (no duplicates, nothing lost).
//  - If the connection is closed for good (e.g. the backend was restarted and refused the stream), a new EventSource
//    is opened with ?since=<last id> after a back-off; pages receive `resync` and reload their state from the API.
import * as api from "./api.js";
import { $, el } from "./ui.js";

const PAGES = {
  live: { title: "Live inspection", sub: "Acquire images and watch every part inspected and decided in real time", load: () => import("./live.js") },
  overview: { title: "Production overview", sub: "Throughput, outcomes, quality and latency for any time range", load: () => import("./overview.js") },
  history: { title: "Inspection history", sub: "Every stored inspection, searchable and exportable", load: () => import("./history.js") },
  inspection: { title: "Inspection detail", sub: "Complete record of one inspection decision", load: () => import("./detail.js"), nav: "history" },
  system: { title: "System health", sub: "Services, models, routing policy and measured latency", load: () => import("./system.js") },
  assistant: { title: "Assistant", sub: "Ask questions about recorded inspections and how the system works", load: () => import("./assistant.js") },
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
  // Phase 6.7: the backend re-checks the cloud every ~2 s and pushes a change at once (no 10-15 s status-bar lag)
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
  const c = $("chip-live");
  c.textContent = { live: "live: connected", connecting: "live: connecting", reconnecting: "live: reconnecting", offline: "live: offline" }[state];
  c.className = "chip " + (state === "live" ? "ok" : state === "offline" ? "bad" : "warn");
  emit("connection", { state });
}

// ------------------------------------------------------------------ status bar
let backendOk = null;
export async function refreshStatus() {
  const r = await api.get("/health/ready");
  const banner = $("conn-banner");
  const cb = $("chip-backend"), cc = $("chip-cloud");
  if (r.status === 0) {
    backendOk = false;
    cb.textContent = "backend: unreachable"; cb.className = "chip bad";
    cc.textContent = "cloud: unknown"; cc.className = "chip";
    banner.textContent = "The backend is not reachable. Showing the last data received; reconnecting automatically.";
    banner.className = "banner bad";
    return;
  }
  backendOk = true;
  const st = r.data.status;
  cb.textContent = "backend: " + st;
  cb.className = "chip " + (st === "ready" ? "ok" : st === "degraded" ? "warn" : "bad");
  const cs = r.data.checks.cloud_service;
  cc.textContent = "cloud: " + (cs.ok ? "reachable" : cs.configured ? "unreachable" : "not configured");
  cc.className = "chip " + (cs.ok ? "ok" : "bad");
  if (st === "ready") { banner.className = "banner hidden"; banner.textContent = ""; }
  else {
    banner.className = "banner" + (st === "not_ready" ? " bad" : "");
    banner.textContent = st === "degraded"
      ? "Degraded: the cloud service is unavailable. Uncertain items are held for REVIEW (not accepted or rejected automatically)."
      : "Not ready: " + Object.entries(r.data.checks).filter(([, v]) => !v.ok).map(([k]) => k).join(", ") + " failed.";
  }
  const s = await api.get("/sessions/current");
  if (s.ok) renderSessionChip(s.data.session);
}

function renderSessionChip(v) {
  const c = $("chip-session");
  if (!v || !["created", "running", "paused", "stopping"].includes(v.state)) { c.textContent = "session: none"; c.className = "chip"; return; }
  const src = { folder: "folder", browser_camera: "browser camera", device_camera: "device camera" }[v.source_type] || v.source_type;
  c.textContent = `session: ${src} · ${v.state}`;
  c.className = "chip " + (v.state === "running" ? "ok" : "warn");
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
  view.replaceChildren();
  const mod = await page.load();
  if (token !== current.token) return;                 // navigated away while loading
  current.unmount = (await mod.mount(view, { param: r.param, query: r.query, on, navigate, live, refreshStatus })) || null;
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
