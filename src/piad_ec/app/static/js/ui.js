// DOM and formatting helpers. Server text is always inserted with textContent (never innerHTML).
import { icon } from "./icons.js";

export const OUTCOMES = ["ACCEPT", "REVIEW", "REJECT", "SYSTEM_FAILURE"];   // validated stack order
export const OUTCOME_LABEL = { ACCEPT: "ACCEPT", REJECT: "REJECT", REVIEW: "REVIEW", SYSTEM_FAILURE: "SYSTEM FAILURE" };
export const ACTIVE = ["created", "running", "paused", "stopping"];

export const $ = (id) => document.getElementById(id);

// replaceChildren that skips null / undefined / false (the native one would insert the text "null")
export function put(node, ...children) {
  node.replaceChildren(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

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
export { icon };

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
export function fmtBytes(n) {
  if (n === null || n === undefined) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = Number(n);
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${v.toFixed(i === 0 ? 0 : v < 10 ? 2 : 1)} ${u[i]}`;
}
export function fmtDuration(ms) {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  return s < 60 ? `${s.toFixed(s < 10 ? 2 : 1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

export function fmtTime(utc, withDate = true) {
  if (!utc) return "—";
  const d = new Date(utc);
  if (Number.isNaN(d.getTime())) return utc;
  const p = (n) => String(n).padStart(2, "0");
  const t = `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`;
  return withDate ? `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${t}` : t;
}
export const UTC_NOTE = "times in UTC";

export const SOURCE_LABEL = { folder: "Folder", browser_camera: "Browser camera", device_camera: "Device camera", api_upload: "Image upload" };
export function sourceLabel(row) {
  return SOURCE_LABEL[row.source_type] || row.source_type || "—";
}

export function empty(title, text, action, iconName = "info") {
  return el("div", { class: "empty" }, icon(iconName), el("strong", { text: title }), el("div", { text }), action || null);
}

// Event / error details as readable text ("why: cloud timeout · edge score: 0.1900") instead of raw JSON.
export function fmtDetail(d) {
  if (d === null || d === undefined || d === "") return "";
  if (typeof d !== "object") return String(d);
  const v = (x) => (x === null || x === undefined ? "—" : typeof x === "number" ? (Number.isInteger(x) ? String(x) : x.toFixed(4))
    : typeof x === "object" ? (Array.isArray(x) ? x.map(v).join(", ") : Object.entries(x).map(([k, y]) => `${k.replaceAll("_", " ")} ${v(y)}`).join(", ")) : String(x));
  return Object.entries(d).map(([k, x]) => `${k.replaceAll("_", " ")}: ${v(x)}`).join(" · ");
}
export const humanize = (s) => (s ? String(s).replaceAll("_", " ") : "");
export const sentence = (s) => { const t = humanize(s); return t ? t[0].toUpperCase() + t.slice(1) : ""; };

export function setText(id, v) { const e = $(id); if (e) e.textContent = v === null || v === undefined ? "—" : String(v); }

// Status chip in the top bar: dot colour (kind), machine-readable state (data-state) and a readable value.
export function setChip(id, state, value, kind) {
  const c = $(id);
  if (!c) return;
  c.dataset.state = state;
  c.className = "chip" + (kind ? " " + kind : "");
  const v = c.querySelector(".chip-v");
  if (v) v.textContent = value;
}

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
// Run fn once the calls have stopped for `ms`.
export function debounce(fn, ms) {
  let timer = null;
  const d = (...a) => { clearTimeout(timer); timer = setTimeout(() => fn(...a), ms); };
  d.cancel = () => clearTimeout(timer);
  return d;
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

// ------------------------------------------------------------------ feedback: toasts and confirmation dialogs
export function toast(text, kind = "", ms = 4500) {
  const box = $("toasts");
  if (!box) return;
  const t = el("div", { class: "toast " + kind, role: kind === "error" ? "alert" : "status" },
    icon(kind === "ok" ? "check" : kind === "error" ? "alert" : "info"), el("div", { text }));
  box.appendChild(t);
  setTimeout(() => { t.classList.add("leaving"); setTimeout(() => t.remove(), 220); }, ms);
}

// Modal confirmation. Resolves true only when the user confirms (Escape, Cancel and the backdrop resolve false).
// `type`: a word the user must type before the confirm button is enabled (for irreversible actions).
export function confirmDialog({ title, body, confirmText = "Confirm", danger = false, type = null }) {
  return new Promise((resolve) => {
    const input = type ? el("input", { type: "text", id: "confirm-type", autocomplete: "off", spellcheck: "false" }) : null;
    const ok = el("button", { class: "btn " + (danger ? "danger solid" : "primary"), id: "confirm-ok", text: confirmText, disabled: !!type });
    const cancel = el("button", { class: "btn", id: "confirm-cancel", text: "Cancel" });
    const d = el("dialog", { class: "modal", id: "confirm-dialog", "aria-labelledby": "confirm-title" },
      el("div", { class: "modal-h" + (danger ? " danger" : "") }, icon(danger ? "alert" : "info"), el("h3", { id: "confirm-title", text: title })),
      el("div", { class: "modal-b" }, ...(Array.isArray(body) ? body : [body]).map((b) => (b instanceof Node ? b : el("p", { text: b }))),
        input ? el("label", { class: "field" }, `Type "${type}" to confirm`, input) : null),
      el("div", { class: "modal-f" }, cancel, ok));
    let done = false;
    const finish = (v) => { if (done) return; done = true; d.close(); d.remove(); resolve(v); };
    if (input) input.addEventListener("input", () => { ok.disabled = input.value.trim().toLowerCase() !== type; });
    if (input) input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !ok.disabled) finish(true); });
    ok.addEventListener("click", () => finish(true));
    cancel.addEventListener("click", () => finish(false));
    d.addEventListener("cancel", (e) => { e.preventDefault(); finish(false); });
    d.addEventListener("click", (e) => { if (e.target === d) finish(false); });
    document.body.appendChild(d);
    d.showModal();
    (input || cancel).focus();
  });
}

// Mark a button busy while an async action runs.
export async function busy(btn, fn) {
  if (!btn) return fn();
  btn.classList.add("busy"); btn.disabled = true;
  try { return await fn(); } finally { btn.classList.remove("busy"); btn.disabled = false; }
}
