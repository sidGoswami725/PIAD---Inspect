// Single-image upload (Live page). The selected file is sent unchanged to the EXISTING endpoint
// POST /api/v1/inspections?category=…&filename=… - the same server function (services.process_image) that folder replay
// and the cameras use: validation, storage, edge model, routing, cloud escalation, one decision, one simulated actuator
// record, database and live update. Nothing is decided in the browser. Source type of the record: "api_upload".
import * as api from "./api.js";
import { $, el } from "./ui.js";

const EXT = /\.(png|jpe?g)$/i;
const MIME = ["image/png", "image/jpeg", ""];        // "" = browser could not tell; the server decides (it decodes the file)

function build() {                                  // DOM built with el(): no HTML strings
  return [
    el("div", { class: "card-h" }, el("h2", { text: "Upload image" }), el("span", { class: "sub", text: "one image · same pipeline as folder replay" })),
    el("p", { class: "hint", text: "A PNG or JPEG file from this computer (for example a phone photo copied to the PC). It is inspected by the "
      + "real models and stored in the inspection history (source \"API upload\"). Photos of objects other than the trained PIAD "
      + "categories are out of distribution: the result shows the pipeline working, not a trustworthy quality verdict." }),
    el("div", { class: "row" },
      el("label", { class: "field" }, "Image file", el("input", { id: "up-file", type: "file", accept: ".png,.jpg,.jpeg,image/png,image/jpeg" })),
      el("label", { class: "field" }, "Category", el("select", { id: "up-category" }))),
    el("div", { class: "actions" }, el("button", { class: "btn primary", id: "up-submit", text: "Upload image" })),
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
  if (!types.ok) { say("cannot load the categories: " + api.errText(types), "error"); $("up-submit").disabled = true; return; }
  for (const c of types.data.inspectable_categories) sel.appendChild(el("option", { value: c, text: c }));
  if (types.data.inspectable_categories.includes("Sim/CL/Parts")) sel.value = "Sim/CL/Parts";

  $("up-submit").addEventListener("click", async () => {
    const file = $("up-file").files[0];
    const problem = precheck(file, sel.value);
    if (problem) { say(problem, "error"); return; }
    const btn = $("up-submit");
    btn.disabled = true;
    say(`inspecting ${file.name} (${(file.size / 1024 / 1024).toFixed(2)} MB) …`);
    try {
      const r = await api.request("POST", "/inspections" + api.qs({ category: sel.value, filename: file.name }), { raw: file });
      if (!r.ok) { say(`not inspected: ${api.errText(r)}`, "error"); return; }
      const v = r.data.inspection, d = v.decision || {};
      say(`${file.name}: ${d.outcome || "—"} · inspection ${v.item_id.slice(0, 8)} (stored in the history)`, d.outcome === "SYSTEM_FAILURE" ? "error" : "ok");
      $("up-file").value = "";
      if (onResult) onResult(v.item_id);
    } finally { btn.disabled = false; }
  });
}
