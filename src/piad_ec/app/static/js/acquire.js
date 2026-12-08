// Acquisition controls (source selection, configuration, session lifecycle, browser-camera capture).
// Ported from the Phase 6.3 /acquisition page; element ids are unchanged. The Live page mounts this panel and feeds it
// the session views it receives (live updates); every value shown comes from the backend.
import * as api from "./api.js";
import { $, ACTIVE, el } from "./ui.js";

const ui = { source: "folder", root: null, path: "", types: null, view: null, onView: null, lastSessionId: null };
const cam = { stream: null, timer: null, uploading: false, skipped: 0, sent: 0, errors: 0, seq: 0, sessionId: null };

const TEMPLATE = `
<div class="card-h"><h2>Image source</h2><span class="sub">one active source at a time</span></div>
<div class="tabs" role="tablist">
  <button role="tab" class="tab active" data-source="folder" id="tab-folder">Folder replay</button>
  <button role="tab" class="tab" data-source="device_camera" id="tab-device_camera">Device camera</button>
  <button role="tab" class="tab" data-source="browser_camera" id="tab-browser_camera">Browser camera</button>
</div>
<label class="field">Category<select id="category"></select></label>
<div class="pane" data-pane="folder" id="pane-folder">
  <p class="hint">Replays the images of a folder in a fixed order. When the queue is full, reading pauses, so no image is skipped.</p>
  <div class="row"><label class="field">Root<select id="folder-root"></select></label></div>
  <div class="folder"><div class="crumbs" id="folder-crumbs"></div><ul class="dirs" id="folder-dirs"></ul><div class="dirinfo" id="folder-info"></div></div>
  <div class="row">
    <label class="field">Order<select id="folder-order">
      <option value="natural">natural (default)</option><option value="name">name</option>
      <option value="mtime">modification time</option><option value="shuffle">shuffle (seeded)</option></select></label>
    <label class="field narrow">Seed<input id="folder-seed" type="number" min="0" value="0"></label>
  </div>
  <div class="row">
    <label class="field narrow">Interval ms<input id="folder-interval" type="number" min="0" step="50" value="500"></label>
    <label class="field narrow">Speed ×<input id="folder-speed" type="number" min="0.1" step="0.1" value="1"></label>
    <label class="field narrow">Queue<input id="folder-queue" type="number" min="1" value="8"></label>
  </div>
</div>
<div class="pane hidden" data-pane="device_camera" id="pane-device_camera">
  <p class="hint">A camera connected to the computer that runs the backend, chosen by index. If inspection falls behind, the oldest waiting frame is dropped and counted. Not yet validated with physical cameras.</p>
  <div class="devlist" id="device-list">…</div>
  <div class="row">
    <label class="field">Device<input id="device-id" type="text" value="0" placeholder="camera index, e.g. 0"></label>
    <label class="field narrow">Interval ms<input id="device-interval" type="number" min="50" step="50" value="1000"></label>
    <label class="field narrow">Queue<input id="device-queue" type="number" min="1" value="4"></label>
  </div>
</div>
<div class="pane hidden" data-pane="browser_camera" id="pane-browser_camera">
  <p class="hint">Uses <b>this computer's webcam</b> through the browser; frames are sent to the backend for inspection. Not yet validated with physical cameras.</p>
  <div class="notice hidden" id="secure-notice"></div>
  <div class="row"><button class="btn" id="cam-enable">Enable camera</button><label class="field">Camera<select id="cam-device" disabled></select></label></div>
  <div class="row">
    <label class="field narrow">Interval ms<input id="cam-interval" type="number" min="100" step="100" value="1000"></label>
    <label class="field narrow">Max width<input id="cam-width" type="number" min="64" step="64" value="1280"></label>
    <label class="field narrow">Queue<input id="cam-queue" type="number" min="1" value="4"></label>
  </div>
  <div class="preview-wrap"><video id="cam-video" autoplay muted playsinline></video><div class="preview-label" id="cam-status">camera off</div></div>
  <p class="hint ood">The models were trained on PIAD parts only. Other scenes are out of distribution: camera mode demonstrates the acquisition path, not inspection quality.</p>
</div>
<div class="actions">
  <button class="btn primary" id="btn-start">Start session</button>
  <button class="btn" id="btn-pause" disabled>Pause</button>
  <button class="btn" id="btn-resume" disabled>Resume</button>
  <button class="btn" id="btn-stop" disabled title="Stop acquiring; frames already acquired are still inspected">Stop</button>
  <button class="btn danger" id="btn-cancel" disabled title="Stop and do not inspect queued frames (they are counted as cancelled)">Stop &amp; cancel queue</button>
  <button class="btn" id="btn-replay" disabled title="New session with the same folder, order and settings">Replay</button>
</div>
<div class="message" id="message" role="status"></div>`;

export function message(text, kind) {
  const m = $("message");
  if (!m) return;
  m.textContent = text || "";
  m.className = "message" + (kind ? " " + kind : "");
}

// ------------------------------------------------------------------ mount
export async function mountControls(card, { onView }) {
  card.innerHTML = TEMPLATE;                    // static markup only (no server data)
  ui.onView = onView;
  ui.view = null;
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => selectSource(t.dataset.source)));
  $("folder-root").addEventListener("change", () => { ui.root = $("folder-root").value; ui.path = ""; browse(); });
  $("btn-start").addEventListener("click", startSession);
  $("btn-pause").addEventListener("click", () => control("pause"));
  $("btn-resume").addEventListener("click", () => control("resume"));
  $("btn-stop").addEventListener("click", () => control("stop?mode=drain"));
  $("btn-cancel").addEventListener("click", () => control("stop?mode=cancel"));
  $("btn-replay").addEventListener("click", replay);
  $("cam-enable").addEventListener("click", () => enableCamera());
  $("cam-device").addEventListener("change", () => enableCamera($("cam-device").value));
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) navigator.mediaDevices.addEventListener("devicechange", listCameras);

  const types = await api.get("/sources/types");
  if (!types.ok) { message("cannot load source types: " + api.errText(types), "error"); return; }
  ui.types = types.data;
  const cat = $("category");
  for (const c of types.data.inspectable_categories) cat.appendChild(el("option", { value: c, text: c }));
  if (types.data.inspectable_categories.includes("Sim/CL/Parts")) cat.value = "Sim/CL/Parts";   // main demo category
  const byType = Object.fromEntries(types.data.source_types.map((t) => [t.source_type, t]));
  const f = byType.folder.defaults;
  $("folder-order").value = f.order; $("folder-interval").value = f.interval_ms; $("folder-speed").value = f.speed;
  $("folder-queue").value = f.queue_capacity;
  const d = byType.device_camera.defaults;
  $("device-id").value = d.device; $("device-interval").value = d.interval_ms; $("device-queue").value = d.queue_capacity;
  const b = byType.browser_camera.defaults;
  $("cam-interval").value = b.interval_ms; $("cam-width").value = b.max_width; $("cam-queue").value = b.queue_capacity;
  // A deployment whose decision deadline is longer than 1 s (the Windows CPU timing) needs seconds per image: pre-fill a
  // matching interval so images do not queue up behind each other. Only the form default; it can be changed.
  const sys = await api.get("/system/status");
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
    rootSel.appendChild(el("option", { value: r.root, text: r.root + (r.available ? "" : " (unavailable)"), disabled: !r.available }));
  }
  const first = byType.folder.roots.find((r) => r.available);
  if (first) { ui.root = first.root; rootSel.value = first.root; await browse(); }
  await loadDevices();
  secureContextCheck();
  if (ui.view) setView(ui.view);
}

export function unmountControls() { stopCapture(); stopStream(); ui.onView = null; }

function selectSource(s) {
  ui.source = s;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.source === s));
  document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== s));
  message("");
}

// ------------------------------------------------------------------ folder browser
async function browse() {
  const r = await api.get(`/sources/folders?root=${encodeURIComponent(ui.root)}&path=${encodeURIComponent(ui.path)}`);
  const crumbs = $("folder-crumbs"), dirs = $("folder-dirs"), info = $("folder-info");
  if (!crumbs) return;
  crumbs.replaceChildren(); dirs.replaceChildren();
  if (!r.ok) { info.textContent = api.errText(r); return; }
  const parts = r.data.path ? r.data.path.split("/") : [];
  crumbs.appendChild(el("a", { text: r.data.root, onclick: () => { ui.path = ""; browse(); } }));
  parts.forEach((p, i) => {
    const target = parts.slice(0, i + 1).join("/");
    crumbs.append(el("span", { text: "/" }), el("a", { text: p, onclick: () => { ui.path = target; browse(); } }));
  });
  for (const name of r.data.folders) {
    dirs.appendChild(el("li", null, el("a", { title: name,
      onclick: () => { ui.path = (ui.path ? ui.path + "/" : "") + name; browse(); } }, el("i", { class: "ico ico-folder", "aria-hidden": "true" }), name)));
  }
  info.textContent = `${r.data.images} image(s) in this folder` + (r.data.other_files ? `, ${r.data.other_files} other file(s) ignored` : "") +
    (r.data.images ? " · selected for replay" : " · open a folder that contains images");
}

// ------------------------------------------------------------------ device camera (backend machine)
async function loadDevices() {
  const r = await api.get("/sources/devices");
  const box = $("device-list");
  if (!box) return;
  box.replaceChildren();
  if (!r.ok) { box.textContent = api.errText(r); return; }
  const m = r.data.backend_machine;
  if (!m.devices.length) { box.textContent = m.note || "no camera devices on the backend machine"; return; }
  for (const d of m.devices) {
    box.appendChild(el("div", { text: `${d.device} · ${d.name || "unknown"} · ${d.accessible ? "accessible" : "no permission"}`,
      onclick: () => { $("device-id").value = d.device; } }));
  }
}

// ------------------------------------------------------------------ browser camera (this computer)
function secureContextCheck() {
  const n = $("secure-notice");
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    n.textContent = "This page is not a secure context, so the browser blocks camera access. On this computer open " +
      "http://127.0.0.1:8000/app/ (or http://localhost:8000/app/); from another computer use an SSH tunnel " +
      "(ssh -N -L 8000:127.0.0.1:8000 user@host) and open http://localhost:8000/app/.";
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
    case "SecurityError": return "Camera access is blocked by the browser's security policy (secure context required).";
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
    $("cam-enable").dataset.error = e.name || "error";
    return;
  }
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
  Object.assign(cam, { sessionId, uploading: false, skipped: 0, sent: 0, errors: 0, seq: 0 });
  const canvas = document.createElement("canvas");
  const q = ui.types.source_types.find((t) => t.source_type === "browser_camera").defaults.jpeg_quality;
  cam.timer = setInterval(async () => {
    const v = $("cam-video");
    if (!cam.stream || !v || !v.videoWidth) return;
    if (ui.view && ui.view.session_id === sessionId && ui.view.state === "paused") return;   // paused: send nothing
    if (cam.uploading) { cam.skipped += 1; return; }            // previous frame still uploading: skip (counted)
    cam.uploading = true;
    try {
      const scale = Math.min(1, maxWidth / v.videoWidth);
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
        } else message("frame upload failed: " + api.errText(r), "error");
      }
      setCamStatus(`capturing · sent ${cam.sent} · skipped ${cam.skipped} · errors ${cam.errors}`);
    } finally { cam.uploading = false; }
  }, intervalMs);
}

function stopCapture() {
  if (cam.timer) clearInterval(cam.timer);
  cam.timer = null; cam.sessionId = null;
  if (cam.stream) setCamStatus(`preview · sent ${cam.sent} · skipped ${cam.skipped}`);
}

// ------------------------------------------------------------------ session lifecycle
const num = (id) => { const v = $(id).value; return v === "" ? undefined : Number(v); };

async function startSession() {
  const category = $("category").value;
  let config;
  if (ui.source === "folder") {
    if (!ui.root) { message("No folder root is available.", "error"); return; }
    config = { root: ui.root, path: ui.path, order: $("folder-order").value, interval_ms: num("folder-interval"),
               speed: num("folder-speed"), queue_capacity: num("folder-queue") };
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
  const r = await api.post("/sessions", { source_type: ui.source, category, config, start: true });
  if (!r.ok) {
    message("Could not start: " + api.errText(r), "error");
    const sid = r.data && r.data.error && r.data.error.detail && r.data.error.detail.session_id;
    if (sid) { ui.lastSessionId = sid; const s = await api.get(`/sessions/${sid}`); if (s.ok) deliver(s.data); }
    return;
  }
  ui.lastSessionId = r.data.session_id;
  deliver(r.data);
  message(`Session ${r.data.session_id.slice(0, 8)} started.`, "ok");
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

// Called with every session view (actions, live updates, page load). Updates the controls only.
export function setView(v) {
  // announce the end of a session observed live (unless an error message is being shown)
  if (v && ui.view && ui.view.session_id === v.session_id && ACTIVE.includes(ui.view.state) && !ACTIVE.includes(v.state)
      && !($("message") && $("message").classList.contains("error"))) {
    message(`Session ${v.state}${v.end_reason ? " (" + v.end_reason + ")" : ""}.`, v.state === "failed" ? "error" : "ok");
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
}
