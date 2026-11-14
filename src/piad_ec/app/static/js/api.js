// HTTP client for /api/v1. Every value shown by the dashboard comes through here (or the live-update stream).
export const API = "/api/v1";

export async function request(method, path, { body, raw, signal } = {}) {
  const opts = { method, headers: {}, signal };
  if (raw !== undefined) { opts.body = raw; opts.headers["Content-Type"] = raw.type || "application/octet-stream"; }
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  let res;
  try { res = await fetch(API + path, opts); }
  catch (e) {
    if (e.name === "AbortError") throw e;
    return { ok: false, status: 0, data: { error: { code: "network_error", message: "backend not reachable" } } };
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  return { ok: res.ok, status: res.status, data };
}

export const get = (path, opts) => request("GET", path, opts);
export const post = (path, body, opts) => request("POST", path, { ...opts, body });

export function errText(r) {
  return r && r.data && r.data.error ? `${r.data.error.message} (${r.data.error.code})` : `HTTP ${r ? r.status : "?"}`;
}

export function qs(params) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") p.set(k, v);
  const s = p.toString();
  return s ? "?" + s : "";
}
