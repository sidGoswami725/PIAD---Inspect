// Inspection assistant (rule-based). Questions go to POST /api/v1/assistant/query: the backend answers with built-in
// rules over the stored inspection records and the active configuration (read-only query functions; no language model,
// no internet). Every answer shows the time range, the query functions used and the stored facts as tables. Nothing is
// pre-filled: the example questions are only suggestions. textContent only.
import * as api from "./api.js";
import { el, empty, icon } from "./ui.js";

const STORE = "piad.assistant.v1";

function load() {
  try { return JSON.parse(sessionStorage.getItem(STORE)) || { conversationId: null, turns: [] }; }
  catch (_) { return { conversationId: null, turns: [] }; }
}
function save(s) {
  try {
    sessionStorage.setItem(STORE, JSON.stringify({ conversationId: s.conversationId,
      turns: s.turns.filter((t) => !t.pending).slice(-30).map(({ question, response, error }) => ({ question, response, error })) }));
  } catch (_) { /* optional */ }
}

function prose(text, cls = "") {
  const box = el("div", { class: "a-text " + cls });
  let list = null;
  for (const line of String(text || "").split("\n")) {
    const t = line.trim();
    if (!t) { list = null; continue; }
    if (/^[-•*]\s+/.test(t)) {
      if (!list) { list = el("ul"); box.appendChild(list); }
      list.appendChild(el("li", { text: t.replace(/^[-•*]\s+/, "").replace(/\*\*/g, "") }));
    } else { list = null; box.appendChild(el("p", { text: t.replace(/\*\*/g, "") })); }
  }
  return box;
}

function factTable(f) {
  const isId = (v) => typeof v === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(v);
  const cell = (v) => {
    if (isId(v)) return el("td", null, el("a", { href: `#/inspection/${v}`, class: "mono", text: v.slice(0, 8), title: v }));
    if (v === null || v === undefined || v === "") return el("td", { class: "muted", text: "—" });
    return el("td", { class: typeof v === "number" ? "r" : null, text: String(v) });
  };
  return el("div", { class: "fact" }, el("div", { class: "fact-h", text: f.title }),
    el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
      el("thead", null, el("tr", null, ...f.columns.map((c) => el("th", { text: c })))),
      el("tbody", null, ...(f.rows.length ? f.rows.map((r) => el("tr", null, ...r.map(cell)))
        : [el("tr", null, el("td", { colspan: f.columns.length, class: "muted", text: "no rows" }))])))));
}

const factsBlock = (r, open) => (r.facts && r.facts.length
  ? el("details", { class: "facts", open: open || null }, el("summary", { text: `Stored facts (${r.facts.length} table${r.facts.length > 1 ? "s" : ""})` }), ...r.facts.map(factTable))
  : null);

function answerCard(t) {
  const r = t.response;
  if (!r) return el("div", { class: "a-card error" }, el("div", { class: "a-meta" }, el("span", { class: "pill bad", text: "error" })),
    el("p", { text: t.error || "The assistant could not answer." }));
  const a = r.answer;
  const kindPill = { answer: ["ok", "answer"], refusal: ["warn", "not possible"], unsupported: ["warn", "not answerable"],
    unavailable: ["warn", "data unavailable"], clarification: ["warn", "needs clarification"] }[a.kind] || ["", a.kind];
  const tm = r.timing || {};
  const card = el("div", { class: "a-card" },
    el("div", { class: "a-meta" }, el("span", { class: `pill ${kindPill[0]}`, text: kindPill[1] }),
      el("span", { class: "pill info", text: "built-in rules · stored data" }),
      r.ranges && r.ranges.length ? el("span", { class: "muted small", text: `range: ${r.ranges[0].label}` }) : null,
      tm.total_s != null ? el("span", { class: "muted small", text: `${tm.total_s.toFixed(2)} s` }) : null),
    prose(a.text));
  const fb = factsBlock(r, true);
  if (fb) card.appendChild(fb);
  const links = (r.links || []).filter((l) => !/^\/app\/#\/inspection\//.test(l.href) || (r.facts || []).length === 0);
  if (links.length) card.appendChild(el("div", { class: "a-links small" }, "Links: ",
    ...links.slice(0, 12).flatMap((l, i) => [i ? " · " : "", el("a", { href: l.href.replace(/^\/app\//, ""), text: l.label, download: l.href.startsWith("/api/") ? "" : null })])));
  const notes = r.notes || [];
  card.appendChild(el("div", { class: "a-foot small" },
    `Based on: ${(r.sources || []).map((s) => s.function.replaceAll("_", " ")).join(", ") || "no stored data"}. ` + (notes.length ? notes.join(" ") : "")));
  return card;
}

const pendingCard = () => el("div", { class: "a-card loading-card" }, "Looking up the stored records",
  el("span", { class: "dots", "aria-hidden": "true" }, el("i"), el("i"), el("i")));

export async function mount(root, app) {
  const st = load();
  const status = await api.get("/assistant/status");
  if (app && app.alive && !app.alive()) return;
  if (!status.ok) {
    root.replaceChildren(empty("Assistant unavailable", status.status === 0 ? "The station is not reachable. Try again in a moment." : api.errText(status), null, "alert"));
    return;
  }
  const S = status.data;
  const thread = el("div", { class: "thread", id: "assistant-thread", "aria-live": "polite" });
  const input = el("textarea", { id: "assistant-input", rows: 2, maxlength: S.limits.max_question_chars,
    placeholder: "Ask about inspections, defects, escalations, latency, maintenance, or how the system works…" });
  const send = el("button", { class: "btn primary", id: "assistant-send", type: "button" }, icon("send"), "Send");
  const ctxLine = el("div", { class: "small muted", id: "assistant-context" });
  const examples = el("div", { class: "examples", id: "assistant-examples" }, el("span", { class: "small muted", text: "Try asking:" }),
    ...S.examples.map((q) => el("button", { class: "chip-btn", type: "button", text: q, onclick: () => ask(q) })));
  root.replaceChildren(el("div", { class: "stack", id: "assistant" },
    el("div", { class: "card" },
      el("div", { class: "assistant-hero" }, el("div", { class: "avatar" }, icon("assistant")),
        el("div", { class: "grow" },
          el("div", { class: "card-h" }, el("h2", { text: "Inspection assistant" }),
            el("span", { class: "pill info", id: "assistant-state", text: "rule-based · offline" })),
          el("p", { class: "small muted", id: "assistant-mode", text: S.description }),
          el("p", { class: "small muted", text: "Read-only: it cannot change decisions, thresholds, routing or models, and never reveals credentials or file locations. Times are UTC." }))),
      examples),
    el("div", { class: "card chat" }, thread,
      el("div", { class: "composer" }, input, el("div", { class: "composer-actions" },
        el("button", { class: "btn", id: "assistant-new", type: "button", onclick: reset }, "New conversation"), send)),
      ctxLine)));

  function renderThread() {
    thread.replaceChildren();
    if (!st.turns.length) thread.appendChild(el("p", { class: "muted small", id: "assistant-empty", text: "Ask a question, or pick one of the suggestions above." }));
    for (const t of st.turns) {
      thread.appendChild(el("div", { class: "q-bubble" }, el("span", { text: t.question })));
      thread.appendChild(t.pending ? pendingCard() : answerCard(t));
    }
    const last = [...st.turns].reverse().find((t) => t.response);
    const c = last && last.response.context;
    ctxLine.textContent = c && Object.keys(c).length ? "Follow-up context: " + Object.entries(c).map(([k, v]) =>
      `${k.replace("_", " ")} ${typeof v === "object" ? (v.preset || [v.since, v.until].filter(Boolean).join(" → ") || "all") : String(v).slice(0, 36)}`).join(" · ") : "";
    thread.scrollTop = thread.scrollHeight;
  }

  async function ask(question) {
    const q = (question ?? input.value).trim();
    if (!q || send.disabled) return;
    input.value = "";
    const turn = { question: q, pending: true };
    st.turns.push(turn); renderThread();
    send.disabled = true; input.disabled = true;
    examples.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    const body = { question: q, ...(st.conversationId ? { conversation_id: st.conversationId } : {}) };
    const r = await api.post("/assistant/query", body);
    if (r.ok) { turn.response = r.data; st.conversationId = r.data.conversation_id; }
    else turn.error = r.status === 0 ? "The station is not reachable. Try again in a moment." : `The assistant could not answer: ${api.errText(r)}`;
    turn.pending = false;
    if (!root.isConnected) return;
    send.disabled = false; input.disabled = false; input.focus();
    examples.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    save(st); renderThread();
  }

  async function reset() {
    if (st.conversationId) await api.request("DELETE", `/assistant/conversations/${st.conversationId}`);
    st.conversationId = null; st.turns = []; save(st); renderThread();
  }

  send.addEventListener("click", () => ask());
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); } });
  renderThread();
}
