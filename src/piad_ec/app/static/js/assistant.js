// Inspection assistant (Phase 6.6). Questions go to POST /api/v1/assistant/query; the backend answers from stored
// records through read-only query functions. Every answer shows how it was produced (offline rules, or a language model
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
      el("span", { class: "pill info", text: a.mode === "llm" ? "language model · numbers checked against stored data" : "offline rules · stored data" }),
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
  card.appendChild(el("div", { class: "a-foot small muted" },
    `Based on ${r.basis}. Query functions: ${(r.sources || []).map((s) => s.function).join(", ") || "none"}. ` +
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
    placeholder: "Ask about inspections, outcomes, defect rates, sessions, latency or system status…" });
  const send = el("button", { class: "btn primary", id: "assistant-send", text: "Ask" });
  const ctxLine = el("div", { class: "small muted", id: "assistant-context" });
  const modeText = S.mode === "llm" ? `Language-model mode (${S.provider}, model ${S.model}). Numbers in answers are checked against the retrieved stored data.`
    : `Offline mode: answers are produced by fixed rules from the stored data. ${S.reason ? "Language-model mode is not active: " + S.reason + "." : ""}`;
  const examples = el("div", { class: "examples", id: "assistant-examples" }, el("span", { class: "small muted", text: "Example questions (click to ask):" }),
    ...S.examples.map((q) => el("button", { class: "chip-btn", text: q, onclick: () => ask(q) })));
  root.replaceChildren(el("div", { class: "stack", id: "assistant" },
    el("div", { class: "card" },
      el("div", { class: "card-h" }, el("h2", { text: "Inspection assistant" }),
        el("span", { class: "pill " + (S.mode === "llm" ? "ok" : "info"), id: "assistant-state", text: S.mode === "llm" ? "language model" : "offline mode" })),
      el("p", { class: "small", id: "assistant-mode", text: modeText }),
      el("p", { class: "note small", text: `Answers are based on ${S.data_basis}. The assistant is read-only: it cannot change decisions, thresholds, routing, ` +
        "the actuator or models, and it does not report credentials, internal addresses or file locations. Times are UTC." }),
      examples),
    el("div", { class: "card chat" }, thread,
      el("div", { class: "composer" }, input, el("div", { class: "composer-actions" }, send,
        el("button", { class: "btn", id: "assistant-new", text: "New conversation", onclick: reset }))),
      ctxLine)));

  function renderThread() {
    thread.replaceChildren();
    if (!st.turns.length) thread.appendChild(el("p", { class: "muted small", id: "assistant-empty", text: "No questions asked in this conversation yet." }));
    for (const t of st.turns) {
      thread.appendChild(el("div", { class: "q-bubble" }, el("span", { text: t.question })));
      thread.appendChild(t.pending ? el("div", { class: "a-card loading-card", text: "Looking up the stored records…" }) : answerCard(t));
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
    else turn.error = r.status === 0 ? "The backend is not reachable. Try again when it is back." : api.errText(r);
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
