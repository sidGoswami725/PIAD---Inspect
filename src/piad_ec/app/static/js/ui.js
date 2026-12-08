// DOM and formatting helpers. Server text is always inserted with textContent (never innerHTML).
export const OUTCOMES = ["ACCEPT", "REVIEW", "REJECT", "SYSTEM_FAILURE"];   // validated stack order
export const OUTCOME_LABEL = { ACCEPT: "ACCEPT", REJECT: "REJECT", REVIEW: "REVIEW", SYSTEM_FAILURE: "SYSTEM FAILURE" };
export const ACTIVE = ["created", "running", "paused", "stopping"];

export const $ = (id) => document.getElementById(id);

export function el(tag, attrs, ...children) {
  const e = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = String(v);
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(e.dataset, v);
    else e.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat()) {
    if (c === undefined || c === null || c === false) continue;
    e.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return e;
}

export function badge(outcome, big) {
  if (!outcome) return el("span", { class: "badge none" + (big ? " lg" : ""), text: "PENDING" });
  return el("span", { class: `badge ${outcome}${big ? " lg" : ""}`, text: OUTCOME_LABEL[outcome] || outcome });
}

export function fmtNum(x, d = 0) {
  if (x === null || x === undefined || Number.isNaN(x)) return "—";
  return Number(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}
export const fmtScore = (x) => (x === null || x === undefined ? "—" : Number(x).toFixed(4));
export const fmtMs = (x, d = 1) => (x === null || x === undefined ? "—" : `${Number(x).toFixed(d)} ms`);
export const fmtPct = (x, d = 1) => (x === null || x === undefined ? "—" : `${(100 * x).toFixed(d)} %`);
export const shortId = (id) => (id ? id.slice(0, 8) : "—");

export function fmtTime(utc, withDate = true) {
  if (!utc) return "—";
  const d = new Date(utc);
  if (Number.isNaN(d.getTime())) return utc;
  const p = (n) => String(n).padStart(2, "0");
  const t = `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`;
  return withDate ? `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${t}` : t;
}
export const UTC_NOTE = "times in UTC";

export function sourceLabel(row) {
  const t = { folder: "Folder", browser_camera: "Browser camera", device_camera: "Device camera", api_upload: "API upload" }[row.source_type] || row.source_type || "—";
  return t;
}

export function empty(title, text, action) {
  return el("div", { class: "empty" }, el("strong", { text: title }), el("div", { text }), action || null);
}

// Event / error details as readable text ("why: cloud_timeout · edge score: 0.19") instead of raw JSON.
export function fmtDetail(d) {
  if (d === null || d === undefined || d === "") return "";
  if (typeof d !== "object") return String(d);
  const v = (x) => (x === null || x === undefined ? "—" : typeof x === "number" ? (Number.isInteger(x) ? String(x) : x.toFixed(4))
    : typeof x === "object" ? (Array.isArray(x) ? x.map(v).join(", ") : Object.entries(x).map(([k, y]) => `${k} ${v(y)}`).join(", ")) : String(x));
  return Object.entries(d).map(([k, x]) => `${k.replaceAll("_", " ")}: ${v(x)}`).join(" · ");
}
export const humanize = (s) => (s ? String(s).replaceAll("_", " ") : "");

export function setText(id, v) { const e = $(id); if (e) e.textContent = v === null || v === undefined ? "—" : String(v); }

// Run fn at most once per `ms`, always delivering the latest call (trailing edge).
export function throttle(fn, ms) {
  let last = 0, timer = null, args = null;
  return (...a) => {
    args = a;
    const wait = ms - (Date.now() - last);
    if (wait <= 0 && !timer) { last = Date.now(); fn(...args); return; }
    if (!timer) timer = setTimeout(() => { timer = null; last = Date.now(); fn(...args); }, Math.max(wait, 0));
  };
}

// Poll fn every ms while the page is visible; returns a stop function.
export function poll(fn, ms) {
  let timer = null, stopped = false;
  const tick = async () => {
    if (stopped) return;
    if (document.visibilityState === "visible") { try { await fn(); } catch (_) { /* shown by the page */ } }
    if (!stopped) timer = setTimeout(tick, ms);
  };
  tick();
  return () => { stopped = true; clearTimeout(timer); };
}
