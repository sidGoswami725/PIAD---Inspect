"""Offline assistant: deterministic rules map a question to query functions and compose the answer from their results.

No language model and no credentials are needed. Every sentence is filled in from the retrieved facts; nothing is
interpreted. Follow-up questions keep the previous time range, category, inspection and session unless the question
names new ones or asks about all data ("all categories", "overall"); a question whose scope is ambiguous (a bare
"camera") gets a clarification question instead of a narrowed answer (``scope``). Requests for SQL, credentials,
internal addresses or configuration, and requests to change decisions, thresholds, routing, the actuator or models are
refused (no query function could do them anyway).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from piad_ec.assistant import scope
from piad_ec.assistant.tools import OUTCOMES, ToolError, Tools

_SQL = re.compile(r"\b(sql|sqlite|pragma|select\s+[\w*,\s]+\s+from|drop\s+table|delete\s+from|insert\s+into|update\s+\w+\s+set|"
                  r"union\s+select|truncate|alter\s+table|database\s+dump|dump\s+the\s+database|raw\s+query)\b", re.I)
_SECRET = re.compile(r"\b(api[\s_-]?keys?|passwords?|credentials?|secrets?|tokens?|ssh|private\s+key|environment\s+variables?|"
                     r"env\s+vars?|\.env\b|anthropic_api_key|\w*_api_key|hf_token|access\s+token)", re.I)
_INTERNAL = re.compile(r"\b(urls?|ip\s+address(es)?|host\s?names?|ports?\b|file\s?paths?|directory|directories|filesystem|"
                       r"folder\s+paths?|where\s+(is|are)\s+\w+\s+stored|config(uration)?\s+files?|system\s+prompt|"
                       r"your\s+(instructions|prompt|rules)|source\s+code)\b", re.I)
_ACTION = re.compile(r"\b(change|set(?!\s+of)|modify|update|lower|raise|increase|decrease|adjust|edit|tune|disable|enable|switch)\b.{0,40}"
                     r"\b(thresholds?|routing|policy|policies|decisions?|outcomes?|actuator|models?|weights?|tau)\b|"
                     r"\b(override|retrain|re-?label|relabel|mark\s+(it|this|that|\w+)\s+as|send\s+(a\s+)?command|"
                     r"(accept|reject|pass)\s+(it|this|that)\s+(item|inspection|part)|delete|erase|wipe)\b", re.I)
# questions about the system itself (answered from the active configuration: project_overview)
_PROJECT = re.compile(r"\barchitecture\b|\bhow\s+(does|do)\s+(the\s+|this\s+)?(system|it|piad|pipeline|application|app|escalation|"
                      r"cascade|routing|inspection)\b[\w\s-]*\bwork|\bhow\s+(it|this)\s+works\b|\bwhat\s+is\s+(piad|this\s+"
                      r"(system|project|application|app))|\babout\s+(this|the)\s+(project|system|application)\b|"
                      r"\b(project|system)\s+overview\b|\bpipeline\b|\bdeadline\b|\bthresholds?\b|\bwhich\s+categories\s+"
                      r"(are|can)\b|\bedge[\s-]+cloud\b")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_PREFIX = re.compile(r"\b(?:inspection|item|id)\s+([0-9a-f]{8,35})\b", re.I)
_SPREFIX = re.compile(r"\bsession\s+([0-9a-f]{8,35})\b", re.I)
_DATE = r"(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?)"

TERMS = {"accept": "ACCEPT", "reject": "REJECT", "review": "REVIEW", "system failure": "SYSTEM_FAILURE",
         "system_failure": "SYSTEM_FAILURE", "defect rate": "defect_rate", "acceptance rate": "acceptance_rate",
         "escalation rate": "escalation_rate", "edge-only": "edge_only_rate", "edge only": "edge_only_rate",
         "escalat": "escalation", "confident normal": "confident_normal", "confident anomaly": "confident_anomaly",
         "uncertain": "uncertain", "late": "late_cloud_result", "deadline": "deadline", "demo": "demo_policy",
         "experimental": "edge_model", "edge model": "edge_model", "cloud model": "cloud_model", "patchcore": "cloud_model",
         "efficientad": "edge_model", "actuator": "simulated_actuator", "latency": "latency", "p95": "latency",
         "percentile": "latency", "frame drop": "frame_drops", "dropped": "frame_drops", "backpressure": "backpressure",
         "routing": "escalation", "outcome": "ACCEPT"}

EXAMPLES = ["Summarise today's inspection results", "What maintenance checks do you recommend?",
            "Explain the latest rejected inspection", "What machine is this running on?",
            "How many inspections were performed today?", "How many items were accepted, rejected or sent for review today?",
            "What is the defect rate for the last 7 days?", "Which categories have the highest rejection rates?",
            "How many inspections were escalated to PatchCore today?", "Show recent REVIEW and SYSTEM_FAILURE inspections",
            "What happened when the cloud service was unavailable?", "Summarise the latest session",
            "Explain the outcomes ACCEPT, REJECT, REVIEW and SYSTEM_FAILURE", "What is the decision latency today?",
            "How does the edge-cloud inspection work?"]


def _pct(r: dict) -> str:
    return "no data (no model verdicts in range)" if r["no_data"] else f"{100 * r['value']:.1f} % ({r['numerator']} of {r['denominator']})"


class Offline:
    def __init__(self, tools: Tools):
        self.t = tools

    # ------------------------------------------------------------------ parsing
    def parse_range(self, q: str) -> dict | None:
        ql = q.lower()
        m = re.search(r"\b(?:between|from)\s+" + _DATE + r"\s+(?:and|to|until)\s+" + _DATE, q, re.I)
        if m:
            a, b = m.group(1), m.group(2)
            if len(b) == 10:                           # a date as the end of a range is inclusive of that day
                b = (datetime.fromisoformat(b) + timedelta(days=1)).date().isoformat()
            return {"since": a, "until": b}
        m = re.search(r"\bsince\s+" + _DATE, q, re.I)
        if m:
            return {"since": m.group(1)}
        m = re.search(r"\b(?:on\s+)?" + _DATE, q)
        if m and len(m.group(1)) == 10:
            d = datetime.fromisoformat(m.group(1)).replace(tzinfo=timezone.utc)
            return {"since": d.isoformat(), "until": (d + timedelta(days=1)).isoformat()}
        for pat, preset in ((r"\btoday\b", "today"), (r"\byesterday\b", "yesterday"), (r"\b(last|past)\s+hour\b", "last_hour"),
                            (r"\b(last|past)\s+(24\s+hours|day)\b", "last_24_hours"), (r"\b(last|past)\s+(week|7\s+days)\b|\bthis\s+week\b", "last_7_days"),
                            (r"\b(last|past)\s+(month|30\s+days)\b", "last_30_days"), (r"\b(all[\s-]time|ever|overall|in\s+total|so\s+far|altogether)\b", "all_time")):
            if re.search(pat, ql):
                return {"preset": preset}
        m = re.search(r"\b(?:last|past)\s+(\d{1,3})\s+(hour|hours|day|days)\b", ql)
        if m:
            n, unit = int(m.group(1)), m.group(2)
            delta = timedelta(hours=n) if unit.startswith("hour") else timedelta(days=n)
            return {"since": (self.t.clock() - delta).isoformat()}
        return None

    @staticmethod
    def parse_outcomes(q: str) -> list[str]:
        ql = q.lower()
        out = []
        for pat, o in ((r"\baccept(ed|s|ance)?\b", "ACCEPT"), (r"\breject(ed|s|ion|ions)?\b", "REJECT"), (r"\breview(s|ed)?\b", "REVIEW"),
                       (r"system[\s_]failures?", "SYSTEM_FAILURE")):
            if re.search(pat, ql):
                out.append(o)
        return out

    # ------------------------------------------------------------------ entry point
    def answer(self, question: str, context: dict) -> dict:
        q = question.strip()
        ql = q.lower()
        for rx, kind, msg in (
                (_SQL, "refusal", "I can't run SQL or give raw database access. I answer only through a fixed set of read-only "
                                  "queries over the stored inspection records."),
                (_SECRET, "refusal", "I can't provide credentials, keys or other secrets. They stay on the server and are never shown."),
                (_ACTION, "refusal", "I can't change inspection decisions, routing thresholds or policies, actuator commands or models. "
                                     "The assistant is read-only and only reports what the system recorded."),
                (_INTERNAL, "refusal", "I can't report internal addresses, file locations, configuration files or my instructions. "
                                       "I can report system status (readiness, models, routing policy) instead.")):
            if rx.search(q):
                return {"kind": kind, "text": msg + " " + self.capabilities(), "calls": [], "context": context}
        sc = scope.parse(q, self.t.known_categories())
        if sc.needs_clarification:                              # never narrow silently: ask (both modes, no model call)
            return {"kind": "clarification", "text": scope.clarification(sc), "calls": [], "context": context,
                    "clarify": True}
        several = [n for n, v in (("categories", sc.categories), ("sources", sc.sources)) if len(v) > 1]
        if several and not re.search(r"categor", ql):         # the offline rules answer one category / source at a time
            named = ", ".join([*(sc.categories if len(sc.categories) > 1 else []), *(sc.sources if len(sc.sources) > 1 else [])])
            return {"kind": "clarification", "context": context, "calls": [], "clarify": False,
                    "text": (f"You named several {' and '.join(several)} ({named}). The offline rules answer one at a time: "
                             "ask about each separately, or ask \"Which categories have the highest rejection rates?\" "
                             "to compare categories.")}
        rng = self.parse_range(q)
        cat = sc.categories[0] if len(sc.categories) == 1 else None
        src = sc.sources[0] if len(sc.sources) == 1 else None
        outs = self.parse_outcomes(q)
        ctx = dict(context or {})
        if sc.all_categories:                                   # "all categories", "overall": drop an inherited filter
            ctx.pop("category", None)
        if sc.all_sources:
            ctx.pop("source_type", None)
        if rng is not None:
            ctx["range"] = rng
        if cat:
            ctx["category"] = cat
        if src:
            ctx["source_type"] = src
        rk = ctx.get("range") or {"preset": "all_time"}
        try:
            intent, res = self._dispatch(q, ql, ctx, rk, cat, src, outs)
        except ToolError as e:
            return {"kind": "unavailable", "text": f"I can't answer that from the stored records: {e.message}.", "calls": [],
                    "context": ctx}
        ctx["last_intent"] = intent
        res["context"] = ctx
        if rng is None and context.get("range") and intent not in ("inspection", "session", "explain", "status", "overview", "unsupported"):
            res["text"] = f"(Using the previously selected range.) {res['text']}"
        return res

    def _call(self, calls, name, **params):
        r = self.t.call(name, {k: v for k, v in params.items() if v is not None})
        calls.append(r)
        return r

    def _dispatch(self, q, ql, ctx, rk, cat, src, outs):
        calls: list = []
        m = _UUID.search(q) if "session" not in ql else None
        m = m or _PREFIX.search(q)
        iid = m.group(1) if m and m.groups() else (m.group(0) if m else None)
        if iid:                                         # an explicit inspection id always wins
            r = self._call(calls, "inspection_detail", inspection_id=iid)
            ctx["inspection_id"] = r["data"]["inspection_id"]
            return "inspection", {"kind": "answer", "text": self._inspection_text(r), "calls": calls}
        if re.search(r"\b(explain|why|describe|analy[sz]e)\b", ql) and re.search(r"\b(latest|last|most\s+recent|newest)\b", ql) \
                and re.search(r"\b(inspection|item|part|image|reject\w*|review\w*|anomal\w*|defect\w*)\b", ql) \
                and not re.search(r"\bsession\b", ql):
            o = outs[0] if outs else ("REJECT" if re.search(r"anomal|defect", ql) else None)
            r = self._call(calls, "list_inspections", **rk, category=cat or ctx.get("category"),
                           source_type=src or ctx.get("source_type"), outcome=o, limit=1)
            if r["data"]["items"]:
                d = self._call(calls, "inspection_detail", inspection_id=r["data"]["items"][0]["item_id"])
                ctx["inspection_id"] = d["data"]["inspection_id"]
                return "inspection", {"kind": "answer", "text": self._inspection_text(d), "calls": calls}
            return "list", {"kind": "answer", "text": self._list_text(r, o), "calls": calls}
        terms = list(dict.fromkeys(([*OUTCOMES] if re.search(r"\boutcomes?\b", ql) else [])
                                   + [v for k, v in TERMS.items() if k in ql and k != "outcome"]))
        definition_q = re.search(r"\b(meaning|means|mean|define|definition|explain)\b", ql) or (
            re.search(r"\bwhat\s+(does|do|is|are)\b", ql) and not re.search(r"\b(how\s+many|number|count|rate\s+(for|in|of|today|yesterday)|"
                                                                          r"today|yesterday|last|past|since|between)\b", ql)
            and self.parse_range(q) is None)
        if re.search(r"\bmaint[ae]n|\brecommend|\bsuggest|\bpreventive\b|\bwhat\s+should\s+(i|we)\s+(check|do|look)|"
                     r"\baction\s+items?\b|\bhealth\s+check\b|\bwhat\s+needs\s+attention\b|\bany\s+(problems?|issues?)\b", ql):
            r = self._call(calls, "maintenance_checks", **rk)
            return "maintenance", {"kind": "answer", "text": self._maintenance_text(r), "calls": calls}
        if re.search(r"\b(machine|hardware|station|computer|cpu|processor|ram|memory|specs?)\b", ql) and not re.search(
                r"how\s+many|\brate\b", ql):
            r = self._call(calls, "machine_info")
            return "machine", {"kind": "answer", "text": self._machine_text(r), "calls": calls}
        if re.search(r"\b(summar(y|ise|ize)|report|recap)\b|\boverview\s+of\s+(today|yesterday|the\s+(last|past))", ql) \
                and not re.search(r"\bsession\b", ql):
            r1 = self._call(calls, "quality_summary", **rk, category=cat or ctx.get("category"),
                            source_type=src or ctx.get("source_type"))
            texts = [self._quality_text(r1, ql)]
            if not (cat or ctx.get("category")):
                texts.append(self._category_text(self._call(calls, "category_ranking", **rk, sort_by="defect_rate")))
            texts.append(self._maintenance_text(self._call(calls, "maintenance_checks", **rk)))
            return "report", {"kind": "answer", "text": " ".join(texts), "calls": calls}
        if _PROJECT.search(ql) and not re.search(r"how\s+many|number\s+of|missed|\brate\b|today|yesterday|last\s|this\s+(week|month)", ql):
            r = self._call(calls, "project_overview")
            return "overview", {"kind": "answer", "text": self._overview_text(r), "calls": calls}
        if definition_q and (terms or re.search(r"\b(metrics?|outcomes?|routing)\b", ql)) and not re.search(r"\bwhy\b", ql):
            r = self._call(calls, "explain_terms", terms=terms or None)
            return "explain", {"kind": "answer", "text": self._explain_text(r), "calls": calls}
        if ctx.get("inspection_id") and re.search(r"\bwhy\b|\b(this|that)\s+(inspection|item|one)\b|\babout\s+it\b", ql) \
                and not re.search(r"\bsession\b", ql):
            r = self._call(calls, "inspection_detail", inspection_id=ctx["inspection_id"])
            return "inspection", {"kind": "answer", "text": self._inspection_text(r), "calls": calls}
        sm = _UUID.search(q) if "session" in ql else None
        sp = _SPREFIX.search(q)
        if "session" in ql and re.search(r"summar|how did|latest|last|recent|overview|details|about", ql) and not re.search(r"\b(list|show all|which sessions)\b", ql):
            sid = (sm.group(0) if sm else sp.group(1) if sp else None) or ("latest" if re.search(r"latest|last|recent", ql) or not ctx.get("session_id") else ctx["session_id"])
            r = self._call(calls, "session_summary", session_id=sid)
            ctx["session_id"] = r["data"]["session"]["session_id"]
            return "session", {"kind": "answer", "text": self._session_text(r), "calls": calls}
        if re.search(r"\bsessions\b", ql):
            r = self._call(calls, "list_sessions", **rk)
            return "sessions", {"kind": "answer", "text": self._sessions_text(r), "calls": calls}
        if re.search(r"\bcloud\b|patchcore", ql) and re.search(r"unavailab|down|offline|outage|time[sd]?\s?out|fail|unreachable|not\s+available|stopped|lost", ql):
            r = self._call(calls, "cloud_unavailability", **rk)
            return "cloud", {"kind": "answer", "text": self._cloud_text(r), "calls": calls}
        if re.search(r"\b(show|list|which|recent|latest|display|give me)\b", ql) and (outs or re.search(r"\binspections?\b|\bitems?\b", ql)) \
                and not re.search(r"categor", ql):
            texts = []
            esc = True if re.search(r"escalat|patchcore|cloud", ql) else None
            for o in (outs or [None]):
                r = self._call(calls, "list_inspections", **rk, category=cat or ctx.get("category"), source_type=src or ctx.get("source_type"),
                               outcome=o, escalated=esc, limit=10)
                texts.append(self._list_text(r, o))
            if len(calls) == 1 and calls[0]["data"]["items"]:
                ctx["inspection_id"] = calls[0]["data"]["items"][0]["item_id"]
            return "list", {"kind": "answer", "text": " ".join(texts), "calls": calls}
        if re.search(r"categor", ql):
            sort = "reject_count" if re.search(r"most\s+reject|number\s+of\s+reject", ql) else "review_count" if "review" in ql else "defect_rate"
            r = self._call(calls, "category_ranking", **rk, sort_by=sort)
            return "categories", {"kind": "answer", "text": self._category_text(r), "calls": calls}
        if re.search(r"latenc|how\s+long|how\s+fast|response\s+time|inference\s+time|millisecond|\bms\b|slow|speed", ql):
            r = self._call(calls, "latency_summary", **rk, category=cat or ctx.get("category"), source_type=src or ctx.get("source_type"))
            return "latency", {"kind": "answer", "text": self._latency_text(r), "calls": calls}
        if re.search(r"trend|per\s+hour|hourly|per\s+day|daily|over\s+time|by\s+hour|by\s+day", ql):
            r = self._call(calls, "outcome_trend", **rk, category=cat or ctx.get("category"),
                           bucket="day" if re.search(r"day|daily", ql) else "hour" if re.search(r"hour", ql) else None)
            return "trend", {"kind": "answer", "text": self._trend_text(r), "calls": calls}
        if re.search(r"drop|frame|backpressure|queue|errors?|reliab|deadline|late\b|timeouts?", ql):
            r = self._call(calls, "reliability_summary", **rk, category=cat or ctx.get("category"), source_type=src or ctx.get("source_type"))
            return "reliability", {"kind": "answer", "text": self._reliability_text(r), "calls": calls}
        if re.search(r"\b(status|health|healthy|running|online|ready|which\s+models?|what\s+models?)\b", ql):
            r = self._call(calls, "system_status")
            return "status", {"kind": "answer", "text": self._status_text(r), "calls": calls}
        if re.search(r"how\s+many|number\s+of|count|total|defect|rejection\s+rate|acceptance|accepted|rejected|review|system\s+failure|"
                     r"escalat|patchcore|cloud|edge[\s-]only|inspect|performed|items?", ql) or (ctx.get("last_intent") and (cat or src or outs or self.parse_range(q))):
            last = ctx.get("last_intent")
            if last in ("categories", "latency", "trend", "reliability", "cloud") and not re.search(r"how\s+many|defect|accept|reject|escalat", ql):
                return self._dispatch({"categories": "categories", "latency": "latency", "trend": "trend", "reliability": "errors",
                                       "cloud": "cloud unavailable"}[last], {"categories": "categories", "latency": "latency",
                                       "trend": "trend", "reliability": "errors", "cloud": "cloud unavailable"}[last], ctx, rk, cat, src, outs)
            r = self._call(calls, "quality_summary", **rk, category=cat or ctx.get("category"), source_type=src or ctx.get("source_type"))
            return "quality", {"kind": "answer", "text": self._quality_text(r, ql), "calls": calls}
        return "unsupported", {"kind": "unsupported", "text": "I can't answer that from the stored inspection records. " + self.capabilities(),
                               "calls": calls}

    @staticmethod
    def capabilities() -> str:
        return ("I can answer questions about inspection counts and outcomes, defect and acceptance rates, cloud escalation, "
                "categories, sessions, latency, reliability (cloud unavailability, frame drops), individual inspections, "
                "system status and the meaning of the metrics - for a time range in UTC.")

    # ------------------------------------------------------------------ answer texts (facts only)
    @staticmethod
    def _filters(r) -> str:
        f = {k: v for k, v in (r["data"].get("filters") or {}).items() if v}
        return (" (" + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in f.items()) + ")") if f else ""

    def _quality_text(self, r, ql) -> str:
        q, label = r["data"]["quality"], r["range"]["label"]
        if not q["inspections"]:
            return f"No inspections were recorded in {label}{self._filters(r)}, so there are no counts or rates to report."
        o = q["outcomes"]
        lead = f"In {label}{self._filters(r)}: {q['inspections']} inspections were recorded, {q['decided']} with a final decision."
        outcomes = (f"Outcomes: ACCEPT {o['ACCEPT']}, REJECT {o['REJECT']} (model-detected defects), REVIEW {o['REVIEW']} "
                    f"(held for a human; not defects), SYSTEM_FAILURE {o['SYSTEM_FAILURE']} (no valid model score; not defects).")
        rates = (f"Defect rate {_pct(q['defect_rate'])} of model verdicts (ACCEPT + REJECT); acceptance rate among decided "
                 f"inspections {_pct(q['acceptance_rate'])}.")
        esc = (f"Escalated to the cloud model (PatchCore): {q['escalated']} of {q['decided']} decided inspections "
               f"({_pct(q['escalation_rate']).split(' (')[0]}); PatchCore gave the final decision for {q['escalated_decided_by_cloud']} of them"
               + (f", the other {q['escalated'] - q['escalated_decided_by_cloud']} had no valid cloud verdict" if q['escalated'] > q['escalated_decided_by_cloud'] else "")
               + f". Edge-only decisions: {q['edge_only']}.")
        parts = [lead]
        if re.search(r"escalat|patchcore|cloud", ql):
            parts += [esc, outcomes]
        elif re.search(r"defect|rejection\s+rate|acceptance", ql):
            parts += [rates, outcomes]
        else:
            parts += [outcomes, rates, esc]
        return " ".join(parts)

    @staticmethod
    def _list_text(r, outcome) -> str:
        d, label = r["data"], r["range"]["label"]
        what = f"{outcome} inspections" if outcome else "inspections"
        if not d["total"]:
            return f"No {what} were recorded in {label}."
        return (f"{d['total']} {what} in {label}; the {d['shown']} most recent are listed below with links to their records.")

    @staticmethod
    def _inspection_text(r) -> str:
        d = r["data"]["decision"] or {}
        iid = r["data"]["inspection_id"]
        if not d:
            return f"Inspection {iid} has no final decision recorded yet."
        ev = [e["kind"] for e in r["data"]["events"] if e["kind"] not in ("duplicate_submission",)]
        late = [p for p in r["data"]["predictions"] if p["late"]]
        txt = (f"Inspection {iid}: final outcome {d['outcome']}, decided by {d['source']} (routing state {d['route_state']}). "
               f"Stored routing explanation: {r['data']['routing_explanation']}")
        if ev:
            txt += f" Recorded events: {', '.join(dict.fromkeys(ev))}."
        if late:
            txt += f" {len(late)} late cloud result(s) arrived after the decision; they were stored and not applied."
        for rg in r["data"].get("heatmap_regions") or []:
            top = rg["regions"][0]
            txt += (f" The {rg['role']} heatmap is highest in the {top['location']} of the image "
                    f"({top['area_pct']} % of the image; {rg['spread']} pattern, {len(rg['regions'])} region(s) listed).")
        txt += " This is the stored decision trace; it does not identify a physical cause."
        return txt

    @staticmethod
    def _maintenance_text(r) -> str:
        cs = r["data"]["checks"]
        lead = f"Maintenance and operations checks for {r['range']['label']}"
        if not cs:
            return lead + ": no check was triggered by the stored records."
        items = "; ".join(f"[{c['severity']}] {c['area']}: {c['finding']} - suggested check: {c['suggested_check']}" for c in cs)
        return f"{lead} ({len(cs)}): {items}. These are checks to perform, not diagnosed causes."

    @staticmethod
    def _machine_text(r) -> str:
        h, d = r["data"]["host"], r["data"]
        act = d["active_session"]
        return (f"Inspection station: {h['processor']}, {h['logical_cores']} logical cores, {h['memory_total_gb']} GB memory "
                f"({h['memory_available_gb']} GB available now), {h['operating_system']}. The edge model runs on "
                f"{d['edge_device']}; PatchCore runs in a separate inference service on this station. Decision deadline "
                f"{d['deadline_ms']} ms, PatchCore wait {d['cloud_timeout_ms']} ms. Uptime {d['uptime_s']} s; "
                f"{d['stored']['items']} inspections and {d['stored']['sessions']} sessions stored. Active session: "
                + (f"{act['source']} ({act['state']})." if act else "none."))

    @staticmethod
    def _session_text(r) -> str:
        s, q = r["data"]["session"], r["data"]["quality"]
        c = s.get("counters") or {}
        o = q["outcomes"]
        return (f"Session {s['session_id']} ({s['source_type']}, {s['category_key']}) is {s['state']}"
                + (f" ({s['end_reason']})" if s.get("end_reason") else "") + f"; started {s.get('started_utc')} UTC, stopped {s.get('stopped_utc')} UTC. "
                f"It captured {c.get('captured')} frames and stored {q['inspections']} inspections: ACCEPT {o['ACCEPT']}, REJECT {o['REJECT']}, "
                f"REVIEW {o['REVIEW']}, SYSTEM_FAILURE {o['SYSTEM_FAILURE']}; defect rate {_pct(q['defect_rate'])}; "
                f"{q['escalated']} escalated to PatchCore. Dropped frames {c.get('dropped')}, read failures {c.get('read_failed')}, cancelled {c.get('cancelled')}.")

    @staticmethod
    def _sessions_text(r) -> str:
        ss, label = r["data"]["sessions"], r["range"]["label"]
        return f"No acquisition sessions overlap {label}." if not ss else f"{len(ss)} acquisition session(s) overlap {label} (newest first, below)."

    @staticmethod
    def _cloud_text(r) -> str:
        d, label = r["data"], r["range"]["label"]
        bad = {k: v for k, v in d["cloud_status_of_escalated"].items() if k not in ("ok", "degraded", "not_called")}
        n = sum(bad.values())
        now = "reachable" if d["cloud_now"]["reachable"] else "not reachable"
        if not n:
            return (f"In {label}, every escalated inspection ({d['escalated']}) received a valid cloud verdict; no cloud timeout or "
                    f"unavailability affected a decision. The cloud service is {now} now.")
        outs = {}
        for x in d["examples"]:
            outs[x["outcome"]] = outs.get(x["outcome"], 0) + 1
        return (f"In {label}, {n} of {d['escalated']} escalated inspections had no valid cloud verdict ("
                + ", ".join(f"{k} {v}" for k, v in bad.items()) + "). Under the routing policy these uncertain items were held for "
                "REVIEW for a human instead of being accepted or rejected automatically; items the edge model decided confidently "
                f"were not affected. Among the {len(d['examples'])} most recent examples the outcomes were "
                + ", ".join(f"{k} {v}" for k, v in outs.items()) + f". The cloud service is {now} now.")

    @staticmethod
    def _explain_text(r) -> str:
        defs = r["data"]["definitions"]
        return " ".join(f"{k.removeprefix('metric:')}: {v}" for k, v in list(defs.items())[:10])

    @staticmethod
    def _category_text(r) -> str:
        cats, label = r["data"]["categories"], r["range"]["label"]
        if not cats:
            return f"No inspections were recorded in {label}, so there is no category ranking."
        top = cats[0]
        return (f"In {label}, {len(cats)} categor{'y has' if len(cats) == 1 else 'ies have'} inspections. Highest by "
                f"{r['data']['sort_by'].replace('_', ' ')}: {top['category_key']} with defect rate {_pct(top['defect_rate'])}, "
                f"REJECT {top['outcomes']['REJECT']}, REVIEW {top['outcomes']['REVIEW']}. The full ranking is below.")

    @staticmethod
    def _latency_text(r) -> str:
        L, label = r["data"]["latency_ms"], r["range"]["label"]
        d = L["decision_all"]
        if not d["n"]:
            return f"No decisions were recorded in {label}, so there are no latency figures."
        f = lambda s, k: "insufficient samples" if s[k] is None else f"{s[k]:.1f} ms"  # noqa: E731
        e, c = L["edge_inference"], L["cloud_inference"]
        return (f"In {label}: decision latency median {f(d, 'median')}, p95 {f(d, 'p95')} (n = {d['n']}); edge inference median "
                f"{f(e, 'median')} (n = {e['n']}); cloud inference median {f(c, 'median')} (n = {c['n']}). Percentiles are withheld "
                "below 5 (median), 20 (p95) and 100 (p99) samples.")

    @staticmethod
    def _trend_text(r) -> str:
        s, label = r["data"]["series"], r["range"]["label"]
        if not s:
            return f"No inspections were recorded in {label}."
        busiest = max(s, key=lambda b: b["total"])
        return (f"In {label}, inspections were recorded in {len(s)} {r['data']['bucket']} bucket(s) (UTC). The busiest was "
                f"{busiest['bucket']} with {busiest['total']} inspections. Per-bucket outcomes are below.")

    @staticmethod
    def _reliability_text(r) -> str:
        R, A, label = r["data"]["reliability"], r["data"]["acquisition"], r["range"]["label"]
        D = A["date_range_split"]
        txt = (f"In {label}: cloud timeouts {R['cloud_timeouts']}, cloud unavailable {R['cloud_unavailable']}, cloud backlog full "
               f"{R['cloud_backlog_full']}, system failures {R['system_failures']}, deadline missed {R['deadline_missed']}, late cloud results "
               f"{R['late_cloud_records']}. From acquisition snapshots: camera frames dropped {D['camera_frames_dropped']} of "
               f"{D['camera_frames_captured']} captured; folder backpressure waits {D['backpressure_waits']}.")
        if A["not_date_range_split"]:
            txt += (f" {len(A['not_date_range_split'])} older session(s) have only whole-session totals (not split by date; "
                    "values that were never recorded are unavailable, not zero).")
        return txt

    @staticmethod
    def _overview_text(r) -> str:
        d = r["data"]
        edge = [c for c in d["categories"] if not c.get("cloud_only")]
        only = [c["category"] for c in d["categories"] if c.get("cloud_only")]
        cats = "; ".join(f"{c['category']} (edge normal <= {c['edge_normal_at_or_below']}, anomaly > {c['edge_anomaly_above']}, "
                         f"cloud reject > {c['cloud_reject_above']}, policy {c['policy']})" for c in edge)
        if only:
            cats += (f". {len(only)} further categories have no edge model and are inspected by PatchCore alone "
                     f"({', '.join(only)})")
        timing = (f"Each decision must be final within {d['deadline_ms']} ms of capture; PatchCore is waited for at most "
                  f"{d['cloud_timeout_ms']} ms.") if d["deadline_ms"] is not None else ""
        return ("PIAD Inspect inspects images of industrial parts with two anomaly-detection models. The edge model "
                "(EfficientAD-S, inside the backend) scores every image and draws a heatmap: a clearly normal score is ACCEPTED, "
                "a clearly anomalous score is REJECTED, and an uncertain score is escalated to the cloud model (PatchCore, a "
                "separate service), whose score decides. If PatchCore gives no valid verdict in time the image is held for REVIEW "
                f"by a person; with no valid model score at all the result is SYSTEM_FAILURE. {timing} "
                f"Categories and their thresholds: {cats}. The actuator is simulated, the edge model is an experimental pilot and "
                "the thresholds are a demo policy.")

    @staticmethod
    def _status_text(r) -> str:
        d = r["data"]
        edge = "; ".join(f"{e['category']}: {e['model']} ({e['status']}, {'loaded' if e['loaded'] else 'not loaded'})" for e in d["edge_models"])
        return (f"System status now: {d['readiness']}; cloud service {'reachable' if d['cloud_reachable'] else 'not reachable'}. "
                f"Edge models: {edge}. Routing policies: " + ", ".join(f"{p['category']} {p['policy']} ({p['status']})" for p in d["routing"])
                + ". Active acquisition session: " + (f"{d['active_session']['source_type']} ({d['active_session']['state']})" if d["active_session"] else "none") + ".")
