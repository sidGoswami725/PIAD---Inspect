// Single-image upload (Live page). The selected file is sent unchanged to the EXISTING endpoint
// POST /api/v1/inspections?category=…&filename=… - the same server function (services.process_image) that folder replay
// and the cameras use: validation, storage, edge model, routing, cloud escalation, one decision, one simulated gate
// record, database and live update. Nothing is decided in the browser. Source type of the record: "api_upload".
import * as api from "./api.js";
import { $, el, icon } from "./ui.js";

const EXT = /\.(png|jpe?g)$/i;
const MIME = ["image/png", "image/jpeg", ""];        // "" = browser could not tell; the server decides (it decodes the file)

function build() {                                  // DOM built with el(): no HTML strings
  return [
    el("div", { class: "card-h" }, el("h2", null, icon("upload"), "Inspect one image"), el("span", { class: "sub", text: "PNG or JPEG" })),
    el("p", { class: "hint", text: "Inspect a single photo, for example one taken with a phone. It goes through the same models and "
      + "routing as the line and is saved to the history. Objects other than the trained PIAD parts are out of distribution: "
      + "the result shows the process, not a reliable quality verdict." }),
    el("div", { class: "row" },
      el("label", { class: "field wide" }, "Image file", el("input", { id: "up-file", type: "file", accept: ".png,.jpg,.jpeg,image/png,image/jpeg" })),
      el("label", { class: "field" }, "Product category", el("select", { id: "up-category" }))),
    el("div", { class: "actions" }, el("button", { class: "btn primary", id: "up-submit", type: "button" }, icon("upload"), "Inspect image")),
    el("div", { class: "message", id: "up-message", role: "status" }),
  ];
}

function say(text, kind) {
  const m = $("up-message");
  if (!m) return;
  m.textContent = text || "";
  m.className = "message" + (kind ? " " + kind : "");
}

// Client-side pre-check (the server validates again and is the authority). Returns an error text or null.
export function precheck(file, category) {
  if (!file) return "choose an image file first";
  if (!EXT.test(file.name) || !MIME.includes(file.type || "")) return `${file.name}: only PNG or JPEG (.png, .jpg, .jpeg) files can be uploaded`;
  if (file.size === 0) return `${file.name} is empty`;
  if (!category) return "choose a category";
  return null;
}

// onResult(itemId): called with the new (or existing) inspection id after a successful upload.
export async function mountUpload(card, { onResult }) {
  card.replaceChildren(...build());
  const types = await api.get("/sources/types");
  const sel = $("up-category");
  if (!sel || !card.isConnected) return;
  if (!types.ok) { say("The categories could not be loaded: " + api.errText(types), "error"); $("up-submit").disabled = true; return; }
  for (const c of types.data.inspectable_categories) sel.appendChild(el("option", { value: c, text: c }));
  if (types.data.inspectable_categories.includes("Sim/CL/Parts")) sel.value = "Sim/CL/Parts";

  $("up-submit").addEventListener("click", async () => {
    const file = $("up-file").files[0];
    const problem = precheck(file, sel.value);
    if (problem) { say(problem, "error"); return; }
    const btn = $("up-submit");
    btn.disabled = true;
    say(`Inspecting ${file.name} (${(file.size / 1024 / 1024).toFixed(2)} MB)…`);
    try {
      const r = await api.request("POST", "/inspections" + api.qs({ category: sel.value, filename: file.name }), { raw: file });
      if (!r.ok) { say(`not inspected: ${api.errText(r)}`, "error"); return; }
      const v = r.data.inspection, d = v.decision || {};
      say(`${file.name}: ${d.outcome || "—"} · inspection ${v.item_id.slice(0, 8)} (stored in the history)`, d.outcome === "SYSTEM_FAILURE" ? "error" : "ok");
      if ($("up-file")) $("up-file").value = "";
      if (onResult) onResult(v.item_id);
    } finally { btn.disabled = false; }
  });
}
