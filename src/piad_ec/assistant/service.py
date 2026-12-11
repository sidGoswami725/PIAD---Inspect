"""Assistant service: conversations, the rule-based answer, logging.

The assistant is rule-based. Each question is mapped by fixed rules (``offline.py``) to the read-only query functions
(``tools.py``) over the stored inspection records, analytics, the system status and the active configuration; the
answer text is filled in from the retrieved facts by templates. No language model, API key, network service or
internet connection is involved. Every response carries the retrieved facts (tables), the query functions used, the
time range and links, separately from the prose. Conversations keep their context (time range, category,
inspection, session) for follow-up questions; they live in memory (bounded, expiring) and are not stored in the DB.
"""
from __future__ import annotations

import collections
import logging
import threading
import time
import uuid

from piad_ec.assistant.offline import EXAMPLES, Offline
from piad_ec.assistant.tools import ToolError, Tools, sanitize
from piad_ec.inference.record import utc_now

log = logging.getLogger("piad_ec.assistant")
DATA_BASIS = "stored inspection records, analytics, the current system status and the active configuration"
DESCRIPTION = ("Rule-based assistant: answers are produced by built-in rules from the stored inspection records and the "
               "active configuration (no language model, no internet). It lists the facts and the query functions it "
               "used with every answer; questions it has no rule for are reported as not answerable.")


class Assistant:
    def __init__(self, ctx, cfg, *, clock=None):
        self.ctx, self.cfg = ctx, cfg
        self.tools = Tools(ctx, clock=clock)
        self.offline = Offline(self.tools)
        self._conv: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        return {"available": True, "mode": "rules", "method": "rule-based", "description": DESCRIPTION,
                "data_basis": DATA_BASIS, "read_only": True, "examples": EXAMPLES, "timezone": "UTC",
                "limits": {"max_question_chars": self.cfg.max_question_chars},
                "query_functions": [t["name"] for t in self.tools.specs()]}

    # ------------------------------------------------------------------ conversations
    def _conversation(self, cid: str | None) -> dict:
        now = time.monotonic()
        with self._lock:
            for k in [k for k, v in self._conv.items() if now - v["t"] > self.cfg.conversation_ttl_s]:
                self._conv.pop(k)
            c = self._conv.get(cid) if cid else None
            if c is None:
                c = {"id": str(uuid.uuid4()), "turns": [], "context": {}, "t": now, "created_utc": utc_now()}
                self._conv[c["id"]] = c
            c["t"] = now
            self._conv.move_to_end(c["id"])
            while len(self._conv) > self.cfg.max_conversations:
                self._conv.popitem(last=False)
            return c

    def forget(self, cid: str) -> bool:
        with self._lock:
            return self._conv.pop(cid, None) is not None

    # ------------------------------------------------------------------ ask
    def ask(self, question: str, conversation_id: str | None = None) -> dict:
        t0 = time.monotonic()
        q = (question or "").strip()
        if not q:
            raise ToolError("empty_question", "the question is empty")
        if len(q) > self.cfg.max_question_chars:
            raise ToolError("question_too_long", f"questions are limited to {self.cfg.max_question_chars} characters")
        conv = self._conversation(conversation_id)
        new_conv = conversation_id is not None and conv["id"] != conversation_id
        off = self.offline.answer(q, conv["context"])           # rules -> query functions -> templated answer
        conv["context"] = off["context"]
        conv["turns"].append({"q": q, "a": off["text"]})
        conv["turns"] = conv["turns"][-self.cfg.history_turns:]
        resp = self._response(conv, q, off, new_conv)
        resp["timing"] = {"total_s": round(time.monotonic() - t0, 3)}
        log.info("assistant query", extra={"conversation_id": conv["id"], "kind": off["kind"],
                                           "functions": [c["tool"] for c in off["calls"]], "question_chars": len(q),
                                           "ms": round((time.monotonic() - t0) * 1e3, 1)})
        return resp

    def _response(self, conv, q, off, new_conv) -> dict:
        facts, links, notes, ranges = [], [], [], []
        calls = off["calls"]
        for c in calls:
            facts += c.get("facts") or []
            links += c.get("links") or []
            notes += c.get("notes") or []
            if c.get("range"):
                ranges.append(c["range"])
        return sanitize({
            "conversation_id": conv["id"], "new_conversation": new_conv, "question": q,
            "answer": {"text": off["text"], "kind": off["kind"], "mode": "rules",
                       "produced_by": "built-in rules from the stored data"},
            "basis": DATA_BASIS, "ranges": ranges[:5], "facts": facts[:12], "links": links[:40], "notes": list(dict.fromkeys(notes))[:8],
            "sources": [{"function": c["tool"], "params": c["params"]} for c in calls],
            "context": {k: v for k, v in conv["context"].items() if k in ("range", "category", "source_type", "inspection_id", "session_id")},
            "generated_utc": utc_now()})
