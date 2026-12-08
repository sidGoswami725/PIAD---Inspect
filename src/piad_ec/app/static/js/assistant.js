// Inspection assistant. Questions go to POST /api/v1/assistant/query; the backend answers from stored records and the
// active configuration through read-only query functions, with a language model when one is configured. Every answer shows how it was produced (offline rules, or a language model
// whose numbers were checked against the retrieved facts), the time range, the query functions used and the stored
// facts as tables. Nothing here is pre-filled: the example questions are only suggestions to ask.
// Server text is inserted with textContent only.
import * as api from "./api.js";
import { el, empty } from "./ui.js";

const STORE = "piad.assistant.v1";

function load() {
  try { return JSON.parse(sessionStorage.getItem(STORE)) || { conversationId: null, turns: [] }; }
  catch (_) { return { conversationId: null, turns: [] }; }
}
function save(s) { try { sessionStorage.setItem(STORE, JSON.stringify({ conversationId: s.conversationId, turns: s.turns.slice(-30) })); } catch (_) { /* optional */ } }

function prose(text) {
  const box = el("div", { class: "a-text" });
  let list = null;
  for (const line of String(text || "").split("\n")) {
    const t = line.trim();
    if (!t) { list = null; continue; }
    if (/^[-•*]\s+/.test(t)) {
      if (!list) { list = el("ul"); box.appendChild(list); }
      list.appendChild(el("li", { text: t.replace(/^[-•*]\s+/, "") }));
    } else { list = null; box.appendChild(el("p", { text: t })); }
  }
  return box;
}

function factTable(f) {
  const isId = (v) => typeof v === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(v);
  const cell = (v) => {
    if (isId(v)) return el("td", null, el("a", { href: `#/inspection/${v}`, class: "mono", text: v.slice(0, 8), title: v }));
    if (v === null || v === undefined || v === "") return el("td", { class: "muted", text: "—" });
    return el("td", { class: typeof v === "number" ? "r" : null, text: typeof v === "number" ? String(v) : String(v) });
  };
  return el("div", { class: "fact" }, el("div", { class: "fact-h", text: f.title }),
    el("div", { class: "table-wrap" }, el("table", { class: "tbl" },
      el("thead", null, el("tr", null, ...f.columns.map((c) => el("th", { text: c })))),
      el("tbody", null, ...(f.rows.length ? f.rows.map((r) => el("tr", null, ...r.map(cell)))
        : [el("tr", null, el("td", { colspan: f.columns.length, class: "muted", text: "no rows" }))])))));
}

function answerCard(t) {
  const r = t.response;
  if (!r) return el("div", { class: "a-card error" }, el("div", { class: "a-meta" }, el("span", { class: "pill bad", text: "error" })),
    el("p", { text: t.error || "The assistant could not answer." }));
  const a = r.answer;
  const kindPill = { answer: ["ok", "answer"], refusal: ["warn", "not possible"], unsupported: ["warn", "not answerable"],
    unavailable: ["warn", "data unavailable"], clarification: ["warn", "needs clarification"], withheld: ["bad", "language-model answer withheld"] }[a.kind] || ["", a.kind];
  const card = el("div", { class: "a-card" },
    el("div", { class: "a-meta" }, el("span", { class: `pill ${kindPill[0]}`, text: kindPill[1] }),
      el("span", { class: "pill info", text: a.mode === "llm" ? "AI model · numbers verified against stored data" : "offline rules · stored data" }),
      r.ranges && r.ranges.length ? el("span", { class: "muted small", text: `range: ${r.ranges[0].label}` }) : null),
    r.notice ? el("p", { class: "note warn small", text: r.notice }) : null,
    prose(a.text));
  if (r.facts && r.facts.length) {
    card.appendChild(el("details", { class: "facts", open: true }, el("summary", { text: `Stored facts (${r.facts.length})` }), ...r.facts.map(factTable)));
  }
  const links = (r.links || []).filter((l) => !/^\/app\/#\/inspection\//.test(l.href) || (r.facts || []).length === 0);
  if (links.length) card.appendChild(el("div", { class: "a-links small" }, "Links: ",
    ...links.slice(0, 12).flatMap((l, i) => [i ? " · " : "", el("a", { href: l.href.replace(/^\/app\//, ""), text: l.label, download: l.href.startsWith("/api/") ? "" : null })])));
  const notes = r.notes || [];
  card.appendChild(el("div", { class: "a-foot small" },
    `Source: ${r.basis}. Queries: ${(r.sources || []).map((s) => s.function.replaceAll("_", " ")).join(", ") || "none"}. ` +
    (notes.length ? notes.join(" ") : "")));
  return card;
}

export async function mount(root) {
  const st = load();
  const status = await api.get("/assistant/status");
  if (!status.ok) {
    root.replaceChildren(empty("Assistant unavailable", `GET /api/v1/assistant/status → ${api.errText(status)}`));
    return;
  }
  const S = status.data;
  const thread = el("div", { class: "thread", id: "assistant-thread", "aria-live": "polite" });
  const input = el("textarea", { id: "assistant-input", rows: 2, maxlength: S.limits.max_question_chars,
    placeholder: "Ask about inspections, defect rates, escalations, latency, or how the system works…" });
  const send = el("button", { class: "btn primary", id: "assistant-send", text: "Send" });
  const ctxLine = el("div", { class: "small muted", id: "assistant-context" });
  const provider = { anthropic: "Anthropic Claude", openai_compatible: "OpenAI-compatible endpoint" }[S.provider] || S.provider;
  const modeText = S.mode === "llm"
    ? `Powered by ${S.model} (${provider}). Answers are built from the stored inspection records and the active configuration; every number is verified against that data before it is shown.`
    : `Offline mode: answers come from built-in rules over the stored inspection records. Add an API key to .env to enable the AI model (see README). ${S.reason ? "Not active: " + S.reason + "." : ""}`;
  const examples = el("div", { class: "examples", id: "assistant-examples" }, el("span", { class: "small muted", text: "Try asking:" }),
    ...S.examples.map((q) => el("button", { class: "chip-btn", text: q, onclick: () => ask(q) })));
  root.replaceChildren(el("div", { class: "stack", id: "assistant" },
    el("div", { class: "card" },
      el("div", { class: "assistant-hero" }, el("div", { class: "avatar" }, el("i", { class: "ico ico-spark", "aria-hidden": "true" })),
        el("div", { class: "grow" },
          el("div", { class: "card-h" }, el("h2", { text: "Inspection assistant" }),
            el("span", { class: "pill " + (S.mode === "llm" ? "ok" : "info"), id: "assistant-state", text: S.mode === "llm" ? "language model" : "offline mode" })),
          el("p", { class: "small muted", id: "assistant-mode", text: modeText }),
          el("p", { class: "small muted", text: "Read-only: it cannot change decisions, thresholds, routing or models, and never reveals credentials or file locations. Times are UTC." }))),
      examples),
    el("div", { class: "card chat" }, thread,
      el("div", { class: "composer" }, input, el("div", { class: "composer-actions" },
        el("button", { class: "btn", id: "assistant-new", text: "New conversation", onclick: reset }), send)),
      ctxLine)));

  function renderThread() {
    thread.replaceChildren();
    if (!st.turns.length) thread.appendChild(el("p", { class: "muted small", id: "assistant-empty", text: "Ask a question, or pick one of the suggestions above." }));
    for (const t of st.turns) {
      thread.appendChild(el("div", { class: "q-bubble" }, el("span", { text: t.question })));
      thread.appendChild(t.pending ? el("div", { class: "a-card loading-card" }, S.mode === "llm" ? "Thinking and checking the stored records" : "Looking up the stored records",
        el("span", { class: "dots", "aria-hidden": "true" }, el("i"), el("i"), el("i"))) : answerCard(t));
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
    const r = await api.post("/assistant/query", { question: q, ...(st.conversationId ? { conversation_id: st.conversationId } : {}) });
    turn.pending = false;
    if (r.ok) { turn.response = r.data; st.conversationId = r.data.conversation_id; }
    else turn.error = r.status === 0 ? "The backend is not reachable. Try again in a moment." : `The assistant could not answer: ${api.errText(r)}`;
    send.disabled = false; input.disabled = false; input.focus();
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
