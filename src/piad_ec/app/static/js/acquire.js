// Acquisition controls (source selection, configuration, session lifecycle, live pacing, browser-camera capture).
// The Live page mounts this panel and feeds it the session views it receives (live updates); every value shown comes
// from the backend. Each mount gets a generation number: async work that finishes after the panel was unmounted (the
// user navigated away) stops instead of touching elements that no longer exist.
import * as api from "./api.js";
import { PATHS } from "./icons.js";
import { $, ACTIVE, debounce, el, humanize, put } from "./ui.js";

const ui = { source: "folder", root: null, path: "", types: null, view: null, onView: null, lastSessionId: null, gen: 0,
  recursiveDefault: false, demo: null };
const cam = { stream: null, timer: null, tick: null, interval: 1000, maxWidth: 1280, uploading: false, skipped: 0, sent: 0, errors: 0, seq: 0, sessionId: null };
const pace = { sid: null, source: null, version: null, pending: false, apply: null };

// live pacing limits, the same as the backend's (it validates again and is the authority)
const LIMITS = { folder: { interval_ms: [0, 60000], speed: [0.1, 20] }, device_camera: { interval_ms: [50, 60000] },
  browser_camera: { interval_ms: [100, 60000] } };
const SPEEDS = [0.5, 1, 2, 4, 8];
const AUTO = "auto";

const svg = (name) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="${PATHS[name]}"/></svg>`;   // static markup

const TEMPLATE = `
<div class="card-h"><h2>${svg("sliders")}Image source</h2><span class="sub">one active source at a time</span></div>
<div class="tabs" role="tablist">
  <button role="tab" class="tab active" data-source="folder" id="tab-folder">${svg("folder")}Folder</button>
  <button role="tab" class="tab" data-source="device_camera" id="tab-device_camera">${svg("camera")}Device camera</button>
  <button role="tab" class="tab" data-source="browser_camera" id="tab-browser_camera">${svg("webcam")}Browser camera</button>
</div>
<div class="quick hidden" id="quick-demo">${svg("layers")}<div class="grow"><b>Mixed demo line</b><span id="quick-demo-text">Good and defective parts from every product category</span></div>
  <button class="btn sm" id="quick-demo-btn" type="button">Use</button></div>
<label class="field">Product category<select id="category"></select></label>
<div class="pane" data-pane="folder" id="pane-folder">
  <p class="hint">Replays the images of a folder in a fixed order. When the queue is full, reading pauses, so no image is skipped.</p>
  <div class="row"><label class="field">Location<select id="folder-root"></select></label></div>
  <div class="folder"><div class="crumbs" id="folder-crumbs"></div><ul class="dirs" id="folder-dirs"></ul><div class="dirinfo" id="folder-info"></div></div>
  <div class="opts"><label class="check"><input type="checkbox" id="folder-recursive"> Include sub-folders</label></div>
  <div class="row">
    <label class="field">Order<select id="folder-order">
      <option value="natural">Natural (default)</option><option value="name">Name</option>
      <option value="mtime">Modification time</option><option value="shuffle">Shuffle (seeded)</option></select></label>
    <label class="field narrow">Seed<input id="folder-seed" type="number" min="0" value="0"></label>
  </div>
  <div class="row">
    <label class="field narrow">Interval ms<input id="folder-interval" type="number" min="0" max="60000" step="50" value="500"></label>
    <label class="field narrow">Speed ×<input id="folder-speed" type="number" min="0.1" max="20" step="0.1" value="1"></label>
    <label class="field narrow">Queue<input id="folder-queue" type="number" min="1" value="8"></label>
  </div>
</div>
<div class="pane hidden" data-pane="device_camera" id="pane-device_camera">
  <p class="hint">A camera connected to the station computer, chosen by index. If inspection falls behind, the oldest waiting frame is dropped and counted. Camera input has not been validated on production cameras.</p>
  <div class="devlist" id="device-list">…</div>
  <div class="row">
    <label class="field">Device<input id="device-id" type="text" value="0" placeholder="camera index, e.g. 0"></label>
    <label class="field narrow">Interval ms<input id="device-interval" type="number" min="50" step="50" value="1000"></label>
    <label class="field narrow">Queue<input id="device-queue" type="number" min="1" value="4"></label>
  </div>
</div>
<div class="pane hidden" data-pane="browser_camera" id="pane-browser_camera">
  <p class="hint">Uses <b>this computer's webcam</b> through the browser; frames are sent to the station for inspection. Camera input has not been validated on production cameras.</p>
  <div class="notice hidden" id="secure-notice"></div>
  <div class="row"><button class="btn" id="cam-enable" type="button">${svg("webcam")}Enable camera</button><label class="field">Camera<select id="cam-device" disabled></select></label></div>
  <div class="row">
    <label class="field narrow">Interval ms<input id="cam-interval" type="number" min="100" step="100" value="1000"></label>
    <label class="field narrow">Max width<input id="cam-width" type="number" min="64" step="64" value="1280"></label>
    <label class="field narrow">Queue<input id="cam-queue" type="number" min="1" value="4"></label>
  </div>
  <div class="preview-wrap"><video id="cam-video" autoplay muted playsinline></video><div class="preview-label" id="cam-status">camera off</div></div>
  <p class="hint ood">The models were trained on PIAD parts only. Other scenes are out of distribution: camera mode demonstrates the acquisition path, not inspection quality.</p>
</div>
<div class="actions">
  <button class="btn primary" id="btn-start" type="button">${svg("play")}Start session</button>
  <button class="btn" id="btn-pause" type="button" disabled>${svg("pause")}Pause</button>
  <button class="btn" id="btn-resume" type="button" disabled>${svg("play")}Resume</button>
  <button class="btn" id="btn-stop" type="button" disabled title="Stop acquiring; frames already acquired are still inspected">${svg("stop")}Stop</button>
  <button class="btn danger" id="btn-cancel" type="button" disabled title="Stop and do not inspect queued frames (they are counted as cancelled)">${svg("cancel")}Stop &amp; cancel queue</button>
  <button class="btn" id="btn-replay" type="button" disabled title="New session with the same folder, order and settings">${svg("replay")}Replay</button>
</div>
<div class="message" id="message" role="status"></div>
<div class="panel-sec" id="pacing">
  <span class="section-title">Live pacing</span>
  <div id="pacing-body"><p class="pacing-off">Start a session to change its pace while it runs; no restart needed.</p></div>
</div>`;

export function message(text, kind) {
  const m = $("message");
  if (!m) return;
  m.textContent = text || "";
  m.className = "message" + (kind ? " " + kind : "");
}

// ------------------------------------------------------------------ mount
export async function mountControls(card, { onView }) {
  const gen = ++ui.gen;
  const alive = () => gen === ui.gen && card.isConnected;
  card.innerHTML = TEMPLATE;                    // static markup only (no server data)
  ui.onView = onView;
  ui.view = null;
  Object.assign(pace, { sid: null, source: null, version: null, pending: false, apply: null });
  card.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => selectSource(t.dataset.source)));
  $("folder-root").addEventListener("change", () => { ui.root = $("folder-root").value; ui.path = ""; browse(); });
  $("folder-recursive").addEventListener("change", () => browse());
  $("btn-start").addEventListener("click", startSession);
  $("btn-pause").addEventListener("click", () => control("pause"));
  $("btn-resume").addEventListener("click", () => control("resume"));
  $("btn-stop").addEventListener("click", () => control("stop?mode=drain"));
  $("btn-cancel").addEventListener("click", () => control("stop?mode=cancel"));
  $("btn-replay").addEventListener("click", replay);
  $("cam-enable").addEventListener("click", () => enableCamera());
  $("cam-device").addEventListener("change", () => enableCamera($("cam-device").value));
  $("quick-demo-btn").addEventListener("click", useDemoLine);
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) navigator.mediaDevices.addEventListener("devicechange", listCameras);

  const types = await api.get("/sources/types");
  if (!alive()) return;
  if (!types.ok) { message("The image sources could not be loaded: " + api.errText(types), "error"); return; }
  ui.types = types.data;
  const cat = $("category");
  for (const c of types.data.inspectable_categories) cat.appendChild(el("option", { value: c, text: c }));
  cat.appendChild(el("option", { value: AUTO, id: "category-auto", text: "Automatic: detect each image's category" }));
  if (types.data.inspectable_categories.includes("Sim/CL/Parts")) cat.value = "Sim/CL/Parts";   // main demo category
  const byType = Object.fromEntries(types.data.source_types.map((t) => [t.source_type, t]));
  const f = byType.folder.defaults;
  $("folder-order").value = f.order; $("folder-interval").value = f.interval_ms; $("folder-speed").value = f.speed;
  $("folder-queue").value = f.queue_capacity;
  ui.recursiveDefault = !!f.recursive;
  $("folder-recursive").checked = ui.recursiveDefault;
  const d = byType.device_camera.defaults;
  $("device-id").value = d.device; $("device-interval").value = d.interval_ms; $("device-queue").value = d.queue_capacity;
  const b = byType.browser_camera.defaults;
  $("cam-interval").value = b.interval_ms; $("cam-width").value = b.max_width; $("cam-queue").value = b.queue_capacity;
  // A deployment whose decision deadline is longer than 1 s (the Windows CPU timing) needs seconds per image: pre-fill a
  // matching interval so images do not queue up behind each other. Only the form default; it can be changed.
  const sys = await api.get("/system/status");
  if (!alive()) return;
  const deadline = sys.ok && sys.data.pipeline ? sys.data.pipeline.deadline_ms : null;
  if (deadline && deadline > 1000) {
    $("folder-interval").value = Math.max(Number(f.interval_ms) || 0, 3000);
    $("cam-interval").value = Math.max(Number(b.interval_ms) || 0, 3000);
  }
  for (const [k, t] of [["device_camera", byType.device_camera], ["browser_camera", byType.browser_camera]]) {
    if (!t.enabled) { $("tab-" + k).disabled = true; $("tab-" + k).dataset.locked = "1"; }
  }
  const rootSel = $("folder-root");
  for (const r of byType.folder.roots) {
    rootSel.appendChild(el("option", { value: r.root, text: rootLabel(r.root) + (r.available ? "" : " (unavailable)"), disabled: !r.available }));
  }
  const first = byType.folder.roots.find((r) => r.available);
  if (first) { ui.root = first.root; rootSel.value = first.root; await browse(); if (!alive()) return; }
  await findDemoLine(byType.folder.roots);
  if (!alive()) return;
  await loadDevices();
  if (!alive()) return;
  secureContextCheck();
  if (ui.view) setView(ui.view);
}

export function unmountControls() {
  ui.gen += 1;                                   // invalidates the async work of the unmounted panel
  stopCapture(); stopStream(); ui.onView = null;
  if (pace.apply) pace.apply.cancel();
}

const rootLabel = (r) => ({ demo: "Demo folders", piad: "PIAD dataset", images: "My images" }[r] || r);

function selectSource(s) {
  ui.source = s;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.source === s));
  document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== s));
  const auto = $("category-auto"), cat = $("category");
  if (auto) {
    auto.disabled = s !== "folder";
    if (s !== "folder" && cat.value === AUTO) cat.value = ui.types.inspectable_categories.includes("Sim/CL/Parts") ? "Sim/CL/Parts" : ui.types.inspectable_categories[0];
  }
  $("quick-demo").classList.toggle("hidden", !(s === "folder" && ui.demo));
  message("");
}

// ------------------------------------------------------------------ demo line quick start
async function findDemoLine(roots) {
  const demo = roots.find((r) => r.root === "demo" && r.available);
  if (!demo) return;
  const r = await api.get("/sources/folders?root=demo&path=");
  if (!r.ok || !(r.data.folders || []).includes("mixed-line-v1")) return;
  const info = await api.get("/sources/folders?root=demo&path=mixed-line-v1");
  ui.demo = { root: "demo", path: "mixed-line-v1", images: info.ok ? info.data.images : null };
  const t = $("quick-demo-text");
  if (t && ui.demo.images) t.textContent = `${ui.demo.images} images · good and defective parts from every product category, detected per image`;
  const q = $("quick-demo");
  if (q) q.classList.toggle("hidden", ui.source !== "folder");
}

async function useDemoLine() {
  if (!ui.demo) return;
  selectSource("folder");
  ui.root = ui.demo.root; ui.path = ui.demo.path;
  $("folder-root").value = ui.root;
  $("category").value = AUTO;
  await browse();
  message("Mixed demo line selected. Each image is inspected with the model of its own product category. Press Start session.", "ok");
}

// ------------------------------------------------------------------ folder browser
async function browse() {
  if (!ui.root) return;
  const r = await api.get(`/sources/folders?root=${encodeURIComponent(ui.root)}&path=${encodeURIComponent(ui.path)}`);
  const crumbs = $("folder-crumbs"), dirs = $("folder-dirs"), info = $("folder-info");
  if (!crumbs) return;
  crumbs.replaceChildren(); dirs.replaceChildren();
  info.className = "dirinfo";
  if (!r.ok) { info.textContent = api.errText(r); return; }
  const parts = r.data.path ? r.data.path.split("/") : [];
  crumbs.appendChild(el("a", { text: rootLabel(r.data.root), onclick: () => { ui.path = ""; browse(); } }));
  parts.forEach((p, i) => {
    const target = parts.slice(0, i + 1).join("/");
    crumbs.append(el("span", { text: "/" }), el("a", { text: p, onclick: () => { ui.path = target; browse(); } }));
  });
  const folderIcon = () => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"); s.setAttribute("class", "i"); s.setAttribute("viewBox", "0 0 24 24");
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path"); p.setAttribute("d", PATHS.folder); s.appendChild(p); return s; };
  for (const name of r.data.folders) {
    dirs.appendChild(el("li", null, el("a", { title: name,
      onclick: () => { ui.path = (ui.path ? ui.path + "/" : "") + name; browse(); } }, folderIcon(), name)));
  }
  const rec = $("folder-recursive") && $("folder-recursive").checked;
  const all = r.data.images_with_subfolders ?? r.data.images, capped = r.data.images_count_capped ? "+" : "";
  const ign = r.data.other_files ? `, ${r.data.other_files} other file(s) ignored` : "";
  const nSkip = r.data.skipped_folder_count || 0;
  const skip = nSkip ? ` (annotation folder${nSkip > 1 ? "s" : ""} such as ${r.data.skipped_folders[0].split("/").pop()} skipped)` : "";
  if (rec) {
    info.textContent = `${all}${capped} image(s) in this folder and its sub-folders` + skip + ign + (all ? " · selected for replay" : " · open a folder that contains images");
    if (all) info.classList.add("ok");
  } else if (r.data.images) {
    info.textContent = `${r.data.images} image(s) in this folder${ign} · selected for replay` + (all > r.data.images ? ` (${all}${capped} with sub-folders)` : "");
    info.classList.add("ok");
  } else {
    info.textContent = all ? `0 images directly in this folder, ${all}${capped} in its sub-folders: turn on "Include sub-folders" or open a sub-folder`
      : `0 image(s) in this folder${ign} · open a folder that contains images`;
  }
}

// ------------------------------------------------------------------ device camera (station computer)
async function loadDevices() {
  const r = await api.get("/sources/devices");
  const box = $("device-list");
  if (!box) return;
  box.replaceChildren();
  if (!r.ok) { box.textContent = api.errText(r); return; }
  const m = r.data.backend_machine;
  if (!m.devices.length) { box.textContent = m.note || "No camera devices were found on the station computer."; return; }
  for (const d of m.devices) {
    box.appendChild(el("div", { text: `${d.device} · ${d.name || "unknown"} · ${d.accessible ? "accessible" : "no permission"}`,
      onclick: () => { $("device-id").value = d.device; } }));
  }
}

// ------------------------------------------------------------------ browser camera (this computer)
function secureContextCheck() {
  const n = $("secure-notice");
  if (!n) return false;
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    n.textContent = "This page is not a secure context, so the browser blocks camera access. On the station computer open " +
      "http://127.0.0.1:8000/app/ (or http://localhost:8000/app/). From another computer, connect through an SSH tunnel " +
      "(ssh -N -L 8000:127.0.0.1:8000 user@station) and open http://localhost:8000/app/.";
    n.classList.remove("hidden");
    $("cam-enable").disabled = true;
    return false;
  }
  return true;
}

function cameraErrorText(e) {
  switch (e && e.name) {
    case "NotAllowedError": return "Camera permission denied. Allow camera access for this site in the browser settings and try again.";
    case "NotFoundError": case "OverconstrainedError": return "No camera found on this computer (or the selected camera is not available).";
    case "NotReadableError": return "The camera is in use by another application or could not be started.";
    case "SecurityError": return "Camera access is blocked by the browser's security policy (secure page required).";
    default: return "Camera error: " + (e && (e.name + ": " + e.message));
  }
}

async function enableCamera(deviceId) {
  if (!secureContextCheck()) return;
  stopStream();
  setCamStatus("requesting camera…");
  try {
    cam.stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: deviceId ? { deviceId: { exact: deviceId } } : true });
  } catch (e) {
    cam.stream = null;
    setCamStatus("camera unavailable");
    message(cameraErrorText(e), "error");
    if ($("cam-enable")) $("cam-enable").dataset.error = e.name || "error";
    return;
  }
  if (!$("cam-video")) { stopStream(); return; }          // the page was left while the browser asked for permission
  $("cam-enable").dataset.error = "";
  $("cam-video").srcObject = cam.stream;
  const track = cam.stream.getVideoTracks()[0];
  track.addEventListener("ended", onTrackEnded);
  await listCameras(track.getSettings().deviceId);
  const s = track.getSettings();
  setCamStatus(`preview · ${track.label || "camera"} · ${s.width || "?"}×${s.height || "?"}`);
  message("Camera enabled. Choose the category and start a session.", "ok");
}

async function listCameras(selectedId) {
  const sel = $("cam-device");
  if (!sel || !navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
  if (!sel.isConnected) return;
  const keep = selectedId || sel.value;
  sel.replaceChildren(...devs.map((d, i) => el("option", { value: d.deviceId, text: d.label || `camera ${i + 1}` })));
  if (keep) sel.value = keep;
  sel.disabled = devs.length === 0;
}

function stopStream() {
  if (cam.stream) cam.stream.getTracks().forEach((t) => { t.removeEventListener("ended", onTrackEnded); t.stop(); });
  cam.stream = null;
  const v = $("cam-video");
  if (v) v.srcObject = null;
}

function setCamStatus(t) { const e = $("cam-status"); if (e) e.textContent = t; }

async function onTrackEnded() {
  const sid = cam.sessionId;
  stopCapture();
  setCamStatus("camera disconnected");
  message("Camera disconnected: it stopped delivering video (unplugged, or permission revoked). " +
          (sid ? "The session is ended; frames already sent are still inspected." : ""), "error");
  if (sid) {
    const r = await api.post(`/sessions/${sid}/source-error`, { code: "disconnected", message: "browser camera track ended (device unplugged or permission revoked)" });
    if (r.ok) deliver(r.data);
  }
}

function startCapture(sessionId, intervalMs, maxWidth) {
  stopCapture();
  Object.assign(cam, { sessionId, interval: intervalMs, maxWidth, uploading: false, skipped: 0, sent: 0, errors: 0, seq: 0 });
  const canvas = document.createElement("canvas");
  const q = ui.types.source_types.find((t) => t.source_type === "browser_camera").defaults.jpeg_quality;
  cam.tick = async () => {
    const v = $("cam-video");
    if (!cam.stream || !v || !v.videoWidth) return;
    if (ui.view && ui.view.session_id === sessionId && ui.view.state === "paused") return;   // paused: send nothing
    if (cam.uploading) { cam.skipped += 1; return; }            // previous frame still uploading: skip (counted)
    cam.uploading = true;
    try {
      const scale = Math.min(1, cam.maxWidth / v.videoWidth);
      canvas.width = Math.round(v.videoWidth * scale); canvas.height = Math.round(v.videoHeight * scale);
      canvas.getContext("2d").drawImage(v, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((res) => canvas.toBlob(res, "image/jpeg", q));
      cam.seq += 1;
      const qs = api.qs({ session_id: sessionId, client_seq: cam.seq, client_capture_utc: new Date().toISOString(), client_skipped: cam.skipped });
      const r = await api.request("POST", `/ingest/frames${qs}`, { raw: blob });
      if (r.ok) cam.sent += 1;
      else {
        cam.errors += 1;
        const code = r.data && r.data.error ? r.data.error.code : "";
        if (["session_not_running", "session_ended", "session_not_found", "wrong_source"].includes(code)) {
          const state = r.data.error.detail && r.data.error.detail.state;
          if (state !== "paused") stopCapture();
        } else message("Frame upload failed: " + api.errText(r), "error");
      }
      setCamStatus(`capturing · sent ${cam.sent} · skipped ${cam.skipped} · errors ${cam.errors}`);
    } finally { cam.uploading = false; }
  };
  cam.timer = setInterval(cam.tick, intervalMs);
}

function retimeCapture(intervalMs) {                  // live pacing for the browser camera: the browser sets the pace
  if (!cam.timer || !cam.tick) return;
  clearInterval(cam.timer);
  cam.interval = intervalMs;
  cam.timer = setInterval(cam.tick, intervalMs);
}

function stopCapture() {
  if (cam.timer) clearInterval(cam.timer);
  cam.timer = null; cam.sessionId = null; cam.tick = null;
  if (cam.stream) setCamStatus(`preview · sent ${cam.sent} · skipped ${cam.skipped}`);
}

// ------------------------------------------------------------------ session lifecycle
const num = (id) => { const v = $(id).value; return v === "" ? undefined : Number(v); };

async function startSession() {
  const category = $("category").value;
  let config;
  if (ui.source === "folder") {
    if (!ui.root) { message("No folder location is available.", "error"); return; }
    config = { root: ui.root, path: ui.path, order: $("folder-order").value, interval_ms: num("folder-interval"),
               speed: num("folder-speed"), queue_capacity: num("folder-queue"), recursive: $("folder-recursive").checked };
    if (config.order === "shuffle") config.seed = num("folder-seed") || 0;
  } else if (ui.source === "device_camera") {
    config = { device: $("device-id").value.trim(), interval_ms: num("device-interval"), queue_capacity: num("device-queue") };
  } else {
    if (!cam.stream) { message("Enable the camera first.", "error"); return; }
    const t = cam.stream.getVideoTracks()[0], s = t.getSettings();
    config = { interval_ms: num("cam-interval"), queue_capacity: num("cam-queue"), device_label: t.label || null,
               width: s.width || null, height: s.height || null };
  }
  message("Starting…");
  $("btn-start").disabled = true;
  const r = await api.post("/sessions", { source_type: ui.source, category, config, start: true });
  if (!$("btn-start")) return;
  if (!r.ok) {
    $("btn-start").disabled = false;
    message("Could not start: " + api.errText(r), "error");
    const sid = r.data && r.data.error && r.data.error.detail && r.data.error.detail.session_id;
    if (sid) { ui.lastSessionId = sid; const s = await api.get(`/sessions/${sid}`); if (s.ok) deliver(s.data); }
    return;
  }
  ui.lastSessionId = r.data.session_id;
  deliver(r.data);
  const n = r.data.config && r.data.config.files;
  message(`Session ${r.data.session_id.slice(0, 8)} started${n ? ` · ${n} image(s) queued for inspection` : ""}.`, "ok");
  if (ui.source === "browser_camera") startCapture(r.data.session_id, num("cam-interval"), num("cam-width") || 1280);
}

async function control(action) {
  const v = ui.view;
  if (!v) return;
  const r = await api.post(`/sessions/${v.session_id}/${action}`);
  if (!r.ok) { message(api.errText(r), "error"); return; }
  if (action.startsWith("stop") && cam.sessionId === v.session_id) stopCapture();
  deliver(r.data);
  message(`Session ${r.data.state}.`, "ok");
}

async function replay() {
  const sid = ui.view && ui.view.session_id;
  if (!sid) return;
  const r = await api.post(`/sessions/${sid}/replay`);
  if (!r.ok) { message("Replay failed: " + api.errText(r), "error"); return; }
  deliver(r.data);
  message(`Replay session ${r.data.session_id.slice(0, 8)} started.`, "ok");
}

function deliver(view) { setView(view); if (ui.onView) ui.onView(view); }

// ------------------------------------------------------------------ live pacing
// The pace of a created / running / paused session changes without a restart: POST /sessions/{id}/config. The
// backend validates, applies it on the next cycle, stores it and pushes the new session view to every browser.
const fmtEvery = (ms) => (ms <= 0 ? "as fast as inspection allows" : ms < 1000 ? `one image every ${Math.round(ms)} ms` : `one image every ${(ms / 1000).toFixed(2)} s`);

function renderPacing(v) {
  const body = $("pacing-body");
  if (!body) return;
  const live = v && ["created", "running", "paused"].includes(v.state) && LIMITS[v.source_type];
  if (!live) {
    if (pace.sid !== null || !body.querySelector(".pacing-off")) {
      body.replaceChildren(el("p", { class: "pacing-off", text: "Start a session to change its pace while it runs; no restart needed." }));
    }
    Object.assign(pace, { sid: null, source: null, version: null, pending: false });
    if (pace.apply) pace.apply.cancel();
    return;
  }
  if (pace.sid !== v.session_id) buildPacing(v);
  const c = v.config || {};
  const ver = c.config_version || 0;
  if (!pace.pending && pace.version !== ver) {          // a newer setting (from here or another browser): show it
    const iv = $("pace-interval"), ir = $("pace-interval-range");
    if (iv && document.activeElement !== iv) iv.value = c.interval_ms;
    if (ir && document.activeElement !== ir) ir.value = Math.min(Number(ir.max), c.interval_ms);
    markSpeed(c.speed);
    const si = $("pace-speed-input");
    if (si && document.activeElement !== si) si.value = c.speed ?? 1;
  }
  pace.version = ver;
  if (!pace.pending) showActive(v);
}

function showActive(v, note, kind) {
  const box = $("pace-active");
  if (!box) return;
  const c = v.config || {};
  const eff = v.source_type === "folder" ? c.effective_interval_ms ?? c.interval_ms / (c.speed || 1) : c.interval_ms;
  box.className = "pacing-active" + (kind ? " " + kind : "");
  put(box, el("b", { text: "Active: " }), fmtEvery(eff),
    v.source_type === "folder" ? ` (interval ${fmtN(c.interval_ms)} ms ÷ speed ${fmtN(c.speed)}×)` : "",
    c.config_version ? ` · change ${c.config_version}` : "", note ? el("div", { text: note }) : null);
}
const fmtN = (x) => (x === null || x === undefined ? "—" : Number(x).toLocaleString("en-US", { maximumFractionDigits: 2 }));

function markSpeed(s) {
  document.querySelectorAll("#pace-speed button").forEach((b) => b.classList.toggle("on", Number(b.dataset.speed) === Number(s)));
}

function buildPacing(v) {
  const L = LIMITS[v.source_type], c = v.config || {};
  Object.assign(pace, { sid: v.session_id, source: v.source_type, version: null, pending: false });
  if (pace.apply) pace.apply.cancel();
  const [lo, hi] = L.interval_ms;
  const interval = el("input", { type: "number", id: "pace-interval", min: lo, max: hi, step: 50, value: c.interval_ms, "aria-label": "Interval in milliseconds" });
  const range = el("input", { type: "range", id: "pace-interval-range", min: lo, max: Math.min(hi, 10000), step: 50,
    value: Math.min(10000, c.interval_ms), "aria-label": "Interval" });
  const parts = [el("div", { class: "pacing-grid" }, el("label", { for: "pace-interval-range" }, el("span", { text: "Interval between images (ms)" }),
    el("span", { class: "muted", text: `${lo}–${hi}` })), range, interval)];
  let speedInput = null;
  if (L.speed) {
    const [slo, shi] = L.speed;
    speedInput = el("input", { type: "number", id: "pace-speed-input", min: slo, max: shi, step: 0.1, value: c.speed ?? 1, "aria-label": "Speed multiplier" });
    const seg = el("div", { class: "seg", id: "pace-speed", role: "group", "aria-label": "Speed" },
      ...SPEEDS.map((s) => el("button", { type: "button", dataset: { speed: s }, text: `${s}×`,
        onclick: () => { speedInput.value = s; markSpeed(s); queue(); } })));
    parts.push(el("div", { class: "pacing-grid" }, el("label", null, el("span", { text: "Speed" }), el("span", { class: "muted", text: `${slo}–${shi}×` })),
      seg, speedInput));
  }
  parts.push(el("div", { class: "pacing-active", id: "pace-active" }));
  $("pacing-body").replaceChildren(...parts);
  markSpeed(c.speed);

  const queue = () => {
    pace.pending = true;
    const box = $("pace-active");
    if (box) { box.className = "pacing-active pending"; box.textContent = "Applying the new pace…"; }
    pace.apply();
  };
  pace.apply = debounce(async () => {
    const sid = pace.sid;
    const body = { interval_ms: Number(interval.value) };
    if (speedInput) body.speed = Number(speedInput.value);
    const r = await api.post(`/sessions/${sid}/config`, body);
    if (pace.sid !== sid) return;                       // another session (or the panel) took over meanwhile
    pace.pending = false;
    if (!r.ok) {
      const v0 = ui.view;
      if (v0 && v0.session_id === sid) {
        interval.value = v0.config.interval_ms; range.value = Math.min(Number(range.max), v0.config.interval_ms);
        if (speedInput) { speedInput.value = v0.config.speed; markSpeed(v0.config.speed); }
        showActive(v0, `Not changed: ${api.errText(r)}`, "error");
      }
      return;
    }
    if (r.data.source_type === "browser_camera" && cam.sessionId === sid) retimeCapture(r.data.config.interval_ms);
    pace.version = null;
    deliver(r.data);
  }, 450);
  interval.addEventListener("input", () => { range.value = Math.min(Number(range.max), Number(interval.value) || 0); queue(); });
  range.addEventListener("input", () => { interval.value = range.value; queue(); });
  if (speedInput) speedInput.addEventListener("input", () => { markSpeed(Number(speedInput.value)); queue(); });
}

// Called with every session view (actions, live updates, page load). Updates the controls only.
export function setView(v) {
  // announce the end of a session observed live (unless an error message is being shown)
  if (v && ui.view && ui.view.session_id === v.session_id && ACTIVE.includes(ui.view.state) && !ACTIVE.includes(v.state)
      && !($("message") && $("message").classList.contains("error"))) {
    message(`Session ${v.state}${v.end_reason ? " (" + humanize(v.end_reason) + ")" : ""}.`, v.state === "failed" ? "error" : "ok");
    if (cam.sessionId === v.session_id) stopCapture();
  }
  ui.view = v;
  if (!$("btn-start")) return;
  const active = v && ACTIVE.includes(v.state);
  $("btn-start").disabled = !!active;
  $("btn-pause").disabled = !(v && v.state === "running");
  $("btn-resume").disabled = !(v && v.state === "paused");
  $("btn-stop").disabled = !(v && ["created", "running", "paused"].includes(v.state));
  $("btn-cancel").disabled = $("btn-stop").disabled;
  $("btn-replay").disabled = !(v && !active && v.source_type === "folder");
  document.querySelectorAll(".tab").forEach((t) => { t.disabled = !!active || t.dataset.locked === "1"; });
  renderPacing(v);
}
