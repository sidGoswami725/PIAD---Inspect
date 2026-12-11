"""Restricted, read-only query functions of the assistant.

These functions are the ONLY way the assistant reads data. Each one validates its
parameters (time ranges, categories, outcomes, source types, inspection / session ids, limits), calls the existing
services (Phase 6.5 analytics, inspection views, system status) and returns:

  {"tool", "params", "range", "data", "facts": [{"title", "columns", "rows"}], "links", "notes"}

Every string that leaves a function passes ``sanitize``: URLs and absolute filesystem paths are removed (stored event
text, error messages and file names are data and could contain them). No function writes anything, decides anything,
or accepts SQL. Times are UTC; ranges are [since, until) on the inspection creation time, as in the analytics.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from piad_ec.app.analytics import DEFINITIONS, MIN_SAMPLES, compute
from piad_ec.service.db import normalize_utc

OUTCOMES = ("ACCEPT", "REVIEW", "REJECT", "SYSTEM_FAILURE")
SOURCE_TYPES = ("api_upload", "folder", "device_camera", "browser_camera")
PRESETS = ("today", "yesterday", "last_hour", "last_24_hours", "last_7_days", "last_30_days", "all_time")
MAX_ROWS = 20
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
_ABS_PATH = re.compile(r"(?<![\w.:/#])/(?!api/v1/|app/)(?:[^\s/\"']+/)+[^\s/\"']*")
_APP_LINK = re.compile(r"^/(?:app/|api/v1/)\S*$")
_WIN_PATH = re.compile(r"\b[A-Za-z]:\\[^\s\"']+")

GLOSSARY = {
    "ACCEPT": "Final outcome: the item passes. Decided by the edge model (confident normal) or by the cloud model "
              "(PatchCore) for an escalated item. Actuator command PASS (simulated).",
    "REJECT": "Final outcome: a model detected a defect - edge model confident anomaly, or cloud score above the cloud "
              "threshold. The only outcome counted as a detected defect. Actuator command REJECT (simulated).",
    "REVIEW": "Final outcome: an uncertain item without a valid cloud verdict (cloud timeout, unavailable, invalid "
              "output, backlog full or no time left) is held for a human. Not a model verdict and never a defect. "
              "Actuator command HOLD_FOR_REVIEW.",
    "SYSTEM_FAILURE": "Final outcome: no valid score from any model (operational fault). Not a model verdict and never a "
                      "defect. Actuator command SAFE_HOLD.",
    "confident_normal": "Routing state: edge score at or below the confident-normal threshold -> ACCEPT at the edge.",
    "confident_anomaly": "Routing state: edge score above the confident-anomaly threshold -> REJECT at the edge.",
    "uncertain": "Routing state: edge score between the two edge thresholds -> escalated to the cloud model (PatchCore).",
    "no_edge_score": "Routing state: the edge model gave no valid score -> sent to the cloud model.",
    "escalation": "An item whose edge score is uncertain (or missing) is sent to the cloud PatchCore service, which "
                  "decides against its own threshold within the remaining deadline.",
    "edge_model": "EfficientAD-S pilot (registry id efficientad-s-pilot-70k/corrected): EXPERIMENTAL, not "
                  "production-validated; known illumination sensitivity, not corrected.",
    "cloud_model": "PatchCore serve-v1 (registered serving entry), run as a separate inference service.",
    "demo_policy": "The routing thresholds are a DEMO configuration derived from validation scores only; not a "
                   "calibrated production policy.",
    "late_cloud_result": "A cloud answer that arrived after the decision was final: stored as late, never applied.",
    "deadline": "Time from capture until the decision must be final; the cloud wait is limited by what is left.",
    "simulated_actuator": "Actuator commands are recorded by a software simulation; no physical actuator is driven.",
}
GLOSSARY.update({f"metric:{k}": v for k, v in DEFINITIONS.items()})


class ToolError(ValueError):
    """A query could not be run (invalid or unknown parameter). ``message`` is safe to show."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def sanitize(v):
    """Remove URLs and absolute paths from every string (recursively). API links (/api/v1/..., /app/...) are kept."""
    if isinstance(v, str):
        if _APP_LINK.match(v):                       # the application's own relative links
            return v
        v = _URL.sub("[internal address removed]", v)
        v = _WIN_PATH.sub("[path removed]", v)
        return _ABS_PATH.sub("[path removed]", v)
    if isinstance(v, dict):
        return {k: sanitize(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [sanitize(x) for x in v]
    return v


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    fn: Callable


def _fmt_pct(r: dict) -> str:
    return "no data" if r["no_data"] else f"{100 * r['value']:.1f} % ({r['numerator']} / {r['denominator']})"


class Tools:
    def __init__(self, ctx, clock: Callable[[], datetime] | None = None):
        self.ctx = ctx
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.registry: dict[str, Tool] = {}
        rng = {"since": {"type": "string", "description": "ISO 8601 start (inclusive); UTC if no offset"},
               "until": {"type": "string", "description": "ISO 8601 end (exclusive); UTC if no offset"},
               "preset": {"type": "string", "enum": list(PRESETS), "description": "named UTC range instead of since/until"}}
        filt = {"category": {"type": "string", "description": "category key, e.g. Sim/CL/Parts"},
                "source_type": {"type": "string", "enum": list(SOURCE_TYPES)}}
        self._add("current_time", "Current server time (UTC) and the UTC ranges of today and yesterday.", {}, self.current_time)
        self._add("quality_summary", "Counts of inspections and outcomes (ACCEPT, REJECT, REVIEW, SYSTEM_FAILURE), defect rate, "
                  "acceptance rate, REVIEW / SYSTEM_FAILURE shares and cloud escalation for a time range and filters.",
                  {**rng, **filt, "session_id": {"type": "string"}}, self.quality_summary)
        self._add("category_ranking", "Outcomes and rates per category for a time range, sorted by defect rate, reject count or "
                  "review count.", {**rng, "sort_by": {"type": "string", "enum": ["defect_rate", "reject_count", "review_count"]}},
                  self.category_ranking)
        self._add("outcome_trend", "Inspections per hour or day by outcome (UTC buckets).",
                  {**rng, **filt, "bucket": {"type": "string", "enum": ["hour", "day"]}}, self.outcome_trend)
        self._add("latency_summary", "Measured latency (edge, cloud, HTTP, decision, queue) with sample counts; percentiles are "
                  "withheld below the minimum sample counts.", {**rng, **filt}, self.latency_summary)
        self._add("reliability_summary", "Cloud timeouts / unavailability / backlog, system failures, deadline misses, late cloud "
                  "results, error events, camera frame drops and queue backpressure for a time range.", {**rng, **filt},
                  self.reliability_summary)
        self._add("cloud_unavailability", "What happened to escalated inspections when the cloud service gave no valid verdict "
                  "(timeout, unavailable, invalid, backlog full, no time), with examples, and the cloud service status now.",
                  rng, self.cloud_unavailability)
        self._add("list_inspections", f"Recent inspections (newest first, at most {MAX_ROWS}) filtered by outcome, category, "
                  "source, escalation, session and time range.",
                  {**rng, **filt, "outcome": {"type": "string", "enum": list(OUTCOMES)}, "escalated": {"type": "boolean"},
                   "session_id": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS}},
                  self.list_inspections)
        self._add("inspection_detail", "One inspection: stored decision, routing explanation, scores and thresholds, model "
                  "versions, timeline, events and actuator command.", {"inspection_id": {"type": "string",
                  "description": "full id or a unique prefix of at least 8 hex characters"}}, self.inspection_detail,
                  required=["inspection_id"])
        self._add("list_sessions", "Acquisition sessions overlapping a time range (newest first).",
                  {**rng, "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS}}, self.list_sessions)
        self._add("session_summary", "Summary of one acquisition session (or the latest one): configuration, counters, outcomes, "
                  "rates, latency and reliability from its stored records.",
                  {"session_id": {"type": "string", "description": "id, unique prefix, or 'latest'"}}, self.session_summary)
        self._add("system_status", "Current system status: readiness, edge and cloud model availability, routing policies, "
                  "active acquisition session.", {}, self.system_status)
        self._add("project_overview", "What this application is and how it works, from its active configuration: architecture "
                  "(edge EfficientAD-S in the backend, cloud PatchCore service), inspected categories, routing rules with the "
                  "active thresholds, decision deadline and cloud wait, outcomes and actuator, image sources and known limits.",
                  {}, self.project_overview)
        self._add("machine_info", "The inspection station: this computer's processor, cores, memory and operating system, the "
                  "compute device of each model, uptime, the active acquisition session with its pacing, and stored-data "
                  "volume.", {}, self.machine_info)
        self._add("maintenance_checks", "Rule-based maintenance and operations checks for a time range, each with the stored "
                  "figures that triggered it and a suggested check (cloud availability, REVIEW and SYSTEM_FAILURE shares, "
                  "deadline misses, late cloud results, frame drops, read failures, categories with high or rising reject "
                  "rates, storage). Suggestions are checks to perform, not diagnosed causes.", {**rng}, self.maintenance_checks)
        self._add("explain_terms", "Definitions of outcomes, routing states, metrics and system terms used by this application.",
                  {"terms": {"type": "array", "items": {"type": "string"}}}, self.explain_terms)

    def _add(self, name, description, props, fn, required=None):
        self.registry[name] = Tool(name, description, {"type": "object", "properties": props,
                                                       "required": required or [], "additionalProperties": False}, fn)

    def specs(self) -> list[dict]:
        """Name, description and parameter schema of every query function (listed by the assistant status)."""
        return [{"name": t.name, "description": t.description, "input_schema": t.schema} for t in self.registry.values()]

    def call(self, name: str, params: dict | None) -> dict:
        t = self.registry.get(name)
        if t is None:
            raise ToolError("unknown_tool", f"there is no query function named {name!r}")
        params = dict(params or {})
        unknown = set(params) - set(t.schema["properties"])
        if unknown:
            raise ToolError("unknown_parameter", f"{name}: unknown parameter(s) {sorted(unknown)}")
        out = t.fn(**params)
        out.setdefault("links", [])
        out.setdefault("notes", [])
        return sanitize({"tool": name, "params": params, **out})

    # ------------------------------------------------------------------ validation
    def known_categories(self) -> list[str]:
        cats = set(self.ctx.policies) | {r["k"] for r in self.ctx.db._rows("SELECT DISTINCT category_key AS k FROM items")}
        return sorted(cats)

    def category(self, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        v = str(value).strip()
        known = self.known_categories()
        for c in known:
            if v.lower() == c.lower():
                return c
        short = [c for c in known if c.split("/")[-1].lower().lstrip("0123456789") == v.lower().lstrip("0123456789")]
        if len(short) == 1:
            return short[0]
        raise ToolError("unknown_category", f"unknown category {v[:60]!r}; known: {', '.join(known) or 'none'}")

    @staticmethod
    def _choice(value, allowed, what):
        if value in (None, ""):
            return None
        v = str(value).strip()
        if v.upper() in allowed:
            return v.upper()
        if v in allowed:
            return v
        raise ToolError(f"invalid_{what}", f"{what} must be one of {', '.join(allowed)}")

    def range(self, since=None, until=None, preset=None) -> dict:
        now = self.clock().astimezone(timezone.utc)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if preset not in (None, ""):
            if preset not in PRESETS:
                raise ToolError("invalid_range", f"preset must be one of {', '.join(PRESETS)}")
            s, u, label = {
                "today": (day0, None, "today (UTC)"), "yesterday": (day0 - timedelta(days=1), day0, "yesterday (UTC)"),
                "last_hour": (now - timedelta(hours=1), None, "the last hour"),
                "last_24_hours": (now - timedelta(hours=24), None, "the last 24 hours"),
                "last_7_days": (now - timedelta(days=7), None, "the last 7 days"),
                "last_30_days": (now - timedelta(days=30), None, "the last 30 days"),
                "all_time": (None, None, "all recorded time")}[preset]
            since, until = (s.isoformat() if s else None), (u.isoformat() if u else None)
        else:
            label = None
        try:
            s, u = normalize_utc(since), normalize_utc(until)
        except ValueError as e:
            raise ToolError("invalid_time", str(e)) from e
        if s and u and u <= s:
            raise ToolError("invalid_range", "the end of the range must be later than its start")
        if label is None:
            label = "all recorded time" if not (s or u) else f"[{s or 'beginning'}, {u or 'now'}) UTC"
        return {"since": s, "until": u, "label": label, "timezone": "UTC", "interval": "[since, until)",
                "basis": "inspection creation time"}

    def _uuid_or_prefix(self, value: str, what: str, lookup) -> str:
        v = str(value or "").strip().lower()
        if _UUID.match(v):
            if not lookup(v):
                raise ToolError(f"{what}_not_found", f"no {what} with id {v}")
            return v
        if re.fullmatch(r"[0-9a-f]{8,35}", v):
            col, table = ("item_id", "items") if what == "inspection" else ("session_id", "sessions")
            ids = [r["i"] for r in self.ctx.db._rows(f"SELECT {col} AS i FROM {table} WHERE {col} LIKE ? LIMIT 3", (v + "%",))]
            if len(ids) == 1:
                return ids[0]
            raise ToolError(f"{what}_not_found" if not ids else f"ambiguous_{what}",
                            f"no {what} id starts with {v}" if not ids else f"several {what}s start with {v}; give more characters")
        raise ToolError(f"invalid_{what}_id", f"{what} ids are UUIDs (or a unique prefix of at least 8 hex characters)")

    # ------------------------------------------------------------------ functions
    def current_time(self) -> dict:
        now = self.clock().astimezone(timezone.utc)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return {"range": None, "data": {"now_utc": now.isoformat(), "today": {"since": day0.isoformat(), "until": None},
                                         "yesterday": {"since": (day0 - timedelta(days=1)).isoformat(), "until": day0.isoformat()},
                                         "timezone": "UTC"}, "facts": []}

    def _analytics(self, r, **f):
        return compute(self.ctx, since=r["since"], until=r["until"], **{k: v for k, v in f.items() if v is not None})

    def quality_summary(self, since=None, until=None, preset=None, category=None, source_type=None, session_id=None) -> dict:
        r = self.range(since, until, preset)
        cat = self.category(category)
        src = self._choice(source_type, SOURCE_TYPES, "source_type")
        sid = self._uuid_or_prefix(session_id, "session", self.ctx.db.session) if session_id else None
        a = self._analytics(r, category_key=cat, source_type=src, session_id=sid)
        q = a["quality"]
        rows = [["inspections", q["inspections"], ""], ["with a final decision", q["decided"], ""],
                *[[o, q["outcomes"][o], ""] for o in OUTCOMES],
                ["defect rate (REJECT / (ACCEPT + REJECT))", _fmt_pct(q["defect_rate"]), "model verdicts"],
                ["acceptance rate among decided inspections", _fmt_pct(q["acceptance_rate"]), "model verdicts"],
                ["REVIEW share", _fmt_pct(q["review_share"]), "total inspections"],
                ["SYSTEM_FAILURE share", _fmt_pct(q["system_failure_share"]), "total inspections"],
                ["escalated to the cloud (PatchCore)", q["escalated"], ""],
                ["escalation rate", _fmt_pct(q["escalation_rate"]), "decided inspections"],
                ["escalated items decided by PatchCore", q["escalated_decided_by_cloud"], ""],
                ["edge-only decisions", q["edge_only"], ""]]
        return {"range": r, "data": {"quality": q, "filters": {"category": cat, "source_type": src, "session_id": sid}},
                "facts": [{"title": f"Outcomes and rates · {r['label']}", "columns": ["metric", "value", "denominator"], "rows": rows}],
                "notes": ["REVIEW and SYSTEM_FAILURE are not model verdicts and are never counted as defects."]}

    def category_ranking(self, since=None, until=None, preset=None, sort_by="defect_rate") -> dict:
        r = self.range(since, until, preset)
        if sort_by not in ("defect_rate", "reject_count", "review_count"):
            raise ToolError("invalid_sort", "sort_by must be defect_rate, reject_count or review_count")
        a = self._analytics(r)
        key = {"defect_rate": lambda c: (c["defect_rate"]["value"] if not c["defect_rate"]["no_data"] else -1, c["outcomes"]["REJECT"]),
               "reject_count": lambda c: (c["outcomes"]["REJECT"],),
               "review_count": lambda c: (c["outcomes"]["REVIEW"],)}[sort_by]
        cats = sorted(a["by_category"], key=key, reverse=True)
        rows = [[c["category_key"], c["inspections"], c["outcomes"]["ACCEPT"], c["outcomes"]["REJECT"], c["outcomes"]["REVIEW"],
                 c["outcomes"]["SYSTEM_FAILURE"], _fmt_pct(c["defect_rate"]),
                 "low sample" if c["model_verdicts"] < MIN_SAMPLES["median"] else ""] for c in cats]
        return {"range": r, "data": {"categories": cats, "sort_by": sort_by},
                "facts": [{"title": f"Categories by {sort_by.replace('_', ' ')} · {r['label']}",
                           "columns": ["category", "inspections", "ACCEPT", "REJECT", "REVIEW", "SYSTEM_FAILURE", "defect rate", "note"],
                           "rows": rows}],
                "notes": [f"Defect rate = REJECT / (ACCEPT + REJECT); 'low sample' = fewer than {MIN_SAMPLES['median']} model verdicts."]}

    def outcome_trend(self, since=None, until=None, preset=None, category=None, source_type=None, bucket=None) -> dict:
        r = self.range(since, until, preset)
        if bucket not in (None, "hour", "day"):
            raise ToolError("invalid_bucket", "bucket must be hour or day")
        a = compute(self.ctx, since=r["since"], until=r["until"], category_key=self.category(category),
                    source_type=self._choice(source_type, SOURCE_TYPES, "source_type"), bucket=bucket)
        series = [b for b in a["trend"]["series"] if b["total"]]
        return {"range": r, "data": {"bucket": a["trend"]["bucket"], "series": series},
                "facts": [{"title": f"Inspections per {a['trend']['bucket']} (UTC) · {r['label']}",
                           "columns": ["bucket (UTC)", *OUTCOMES, "total"],
                           "rows": [[b["bucket"], *[b[o] for o in OUTCOMES], b["total"]] for b in series]}],
                "notes": ["Buckets without inspections are omitted."]}

    def latency_summary(self, since=None, until=None, preset=None, category=None, source_type=None) -> dict:
        r = self.range(since, until, preset)
        a = self._analytics(r, category_key=self.category(category), source_type=self._choice(source_type, SOURCE_TYPES, "source_type"))
        L = a["latency_ms"]
        f = lambda v: "insufficient samples" if v is None else f"{v:.1f}"  # noqa: E731
        rows = [[k, s["n"], f(s["median"]), f(s["p95"]), f(s["p99"])] for k, s in L.items()]
        return {"range": r, "data": {"latency_ms": L, "min_samples": MIN_SAMPLES},
                "facts": [{"title": f"Latency in ms · {r['label']}", "columns": ["measure", "n", "median", "p95", "p99"], "rows": rows}],
                "notes": [f"Percentiles need at least {MIN_SAMPLES['median']} (median), {MIN_SAMPLES['p95']} (p95) and "
                          f"{MIN_SAMPLES['p99']} (p99) samples. Loopback deployment: no real network latency."]}

    def reliability_summary(self, since=None, until=None, preset=None, category=None, source_type=None) -> dict:
        r = self.range(since, until, preset)
        a = self._analytics(r, category_key=self.category(category), source_type=self._choice(source_type, SOURCE_TYPES, "source_type"))
        R, A = a["reliability"], a["acquisition"]
        D = A["date_range_split"]
        rows = [[k.replace("_", " "), R[k]] for k in ("cloud_timeouts", "cloud_unavailable", "cloud_backlog_full", "cloud_no_time_left",
                                                     "cloud_invalid_output", "system_failures", "deadline_missed", "late_cloud_records")]
        rows += [[f"error event {k}", v] for k, v in R["error_events"].items()]
        rows += [["camera frames captured (snapshots)", D["camera_frames_captured"]], ["camera frames dropped (snapshots)", D["camera_frames_dropped"]],
                 ["folder backpressure waits (snapshots)", D["backpressure_waits"]]]
        un = [[s["session_id"][:8], s["source_type"], "unavailable" if s["dropped"] is None else s["dropped"],
               "unavailable" if s["backpressure_waits"] is None else s["backpressure_waits"]] for s in A["not_date_range_split"]]
        facts = [{"title": f"Reliability · {r['label']}", "columns": ["measure", "count"], "rows": rows}]
        if un:
            facts.append({"title": "Sessions recorded before snapshots (whole-session totals, not date-range split)",
                          "columns": ["session", "source", "dropped", "backpressure waits"], "rows": un})
        return {"range": r, "data": {"reliability": R, "acquisition": A}, "facts": facts,
                "notes": [f"Frame drops and backpressure come from cumulative snapshots (resolution ~{A['resolution_s']:g} s). "
                          "Unavailable historical values are not zero."]}

    def cloud_unavailability(self, since=None, until=None, preset=None) -> dict:
        r = self.range(since, until, preset)
        a = self._analytics(r)
        R = a["reliability"]
        bad = ("timeout", "unavailable", "skipped_backlog_full", "skipped_no_time")
        where, args = self.ctx.db._filters(since=r["since"], until=r["until"], escalated=True)
        rows = self.ctx.db._rows(
            "SELECT i.item_id, i.created_utc, i.filename, d.outcome, d.cloud_status, d.reason, d.edge_score FROM items i "
            "JOIN decisions d ON d.item_id = i.item_id WHERE (d.cloud_status IN (?, ?, ?, ?) OR (d.source != 'cloud' "
            "AND d.route_state IN ('uncertain', 'no_edge_score')))" + where + " ORDER BY i.seq DESC LIMIT ?",
            (*bad, *args, MAX_ROWS))
        by_outcome: dict[str, int] = {}
        for s, n in R["cloud_status_of_escalated"].items():
            if s not in ("ok", "degraded", "not_called"):
                by_outcome[s] = n
        p = self.ctx.cloud_probe(force=True)          # 'now' means a fresh check, not the cached probe
        return {"range": r, "data": {"cloud_status_of_escalated": R["cloud_status_of_escalated"], "escalated": R["escalated"],
                                     "examples": rows, "cloud_now": {"reachable": p["reachable"], "status": p["status"]}},
                "facts": [{"title": f"Escalated inspections without a valid cloud verdict · {r['label']}",
                           "columns": ["cloud status", "inspections"], "rows": [[k, v] for k, v in by_outcome.items()] or [["none", 0]]},
                          {"title": f"Examples (newest first, up to {MAX_ROWS})", "columns": ["inspection", "time (UTC)", "file", "outcome", "cloud status", "edge score"],
                           "rows": [[x["item_id"], x["created_utc"], x["filename"], x["outcome"], x["cloud_status"],
                                     None if x["edge_score"] is None else round(x["edge_score"], 4)] for x in rows]}],
                "links": [{"label": x["item_id"][:8], "href": f"/app/#/inspection/{x['item_id']}"} for x in rows],
                "notes": ["Policy: an uncertain item without a valid cloud verdict is held for REVIEW (on_uncertain_without_cloud = review); "
                          "items the edge model decided confidently were not affected.",
                          f"Cloud service now: {'reachable' if p['reachable'] else 'not reachable'}."]}

    def list_inspections(self, since=None, until=None, preset=None, category=None, source_type=None, outcome=None,
                         escalated=None, session_id=None, limit=10) -> dict:
        r = self.range(since, until, preset)
        try:
            limit = max(1, min(MAX_ROWS, int(limit)))
        except (TypeError, ValueError):
            raise ToolError("invalid_limit", f"limit must be an integer 1..{MAX_ROWS}") from None
        if escalated not in (None, True, False):
            raise ToolError("invalid_escalated", "escalated must be true or false")
        f = dict(since=r["since"], until=r["until"], category_key=self.category(category),
                 source_type=self._choice(source_type, SOURCE_TYPES, "source_type"), outcome=self._choice(outcome, OUTCOMES, "outcome"),
                 escalated=escalated,
                 session_id=self._uuid_or_prefix(session_id, "session", self.ctx.db.session) if session_id else None)
        f = {k: v for k, v in f.items() if v is not None}
        total = self.ctx.db.count_items(**f)
        items = self.ctx.db.items(limit=limit, **f)
        rows = [[i["item_id"], i["created_utc"], i["category_key"], i["source_type"], i["filename"], i["outcome"], i["route_state"],
                 None if i["edge_score"] is None else round(i["edge_score"], 4),
                 None if i["cloud_score"] is None else round(i["cloud_score"], 4), i["reason"]] for i in items]
        return {"range": r, "data": {"total": total, "shown": len(items), "filters": f, "items": items},
                "facts": [{"title": f"Inspections ({len(items)} of {total} matching, newest first) · {r['label']}",
                           "columns": ["inspection", "time (UTC)", "category", "source", "file", "outcome", "routing", "edge score",
                                       "cloud score", "reason"], "rows": rows}],
                "links": [{"label": i["item_id"][:8], "href": f"/app/#/inspection/{i['item_id']}"} for i in items]}

    def inspection_detail(self, inspection_id: str) -> dict:
        from piad_ec.app.services import inspection_view
        iid = self._uuid_or_prefix(inspection_id, "inspection", self.ctx.db.item)
        v = inspection_view(self.ctx, iid)
        d = v["decision"] or {}
        preds = [{"role": p["role"], "model": p["model"]["version"], "model_status": p["model_status"], "status": p["status"],
                  "score": p["score"], "late": p["late"], "model_ms": (p["timing_ms"] or {}).get("total"),
                  "error": p["error"]} for p in v["predictions"]]
        t = d.get("thresholds") or {}
        rows = [["outcome", d.get("outcome")], ["decided by", d.get("source")], ["basis", d.get("basis")],
                ["routing state", d.get("route_state")], ["reason", d.get("reason")], ["edge score", d.get("edge_score")],
                ["cloud score", d.get("cloud_score")], ["cloud status", d.get("cloud_status")],
                ["thresholds", f"PatchCore only (no edge model), cloud reject > {t.get('cloud_tau')}" if t.get("cloud_only") else
                 f"normal <= {t.get('normal_at_or_below')}, anomaly > {t.get('anomaly_above')}, cloud reject > {t.get('cloud_tau')}"],
                ["policy", f"{d.get('policy_id')} ({d.get('policy_status')})"], ["decision latency ms", d.get("latency_ms")],
                ["deadline met", d.get("deadline_met")], ["actuator command", (v["actuation"] or {}).get("command")],
                ["category", v["category_key"]], ["source", v["source_type"]], ["file", v["filename"]],
                ["created (UTC)", v["created_utc"]], ["session", v["session_id"]]]
        regions, reg_rows = [], []
        for p in v["predictions"]:
            rg = (p.get("heatmap") or {}).get("regions")
            if p["late"] or not rg or not rg.get("regions"):
                continue
            regions.append({"role": p["role"], "spread": rg["spread"], "hot_area_pct": rg["hot_area_pct"],
                            "regions": [{k: r[k] for k in ("location", "area_pct", "bbox", "peak")} for r in rg["regions"]]})
            for r in rg["regions"]:
                reg_rows.append([p["role"], r["location"], r["area_pct"], ", ".join(f"{x:.2f}" for x in r["bbox"]),
                                 round(r["peak"], 4)])
        facts = [{"title": f"Inspection {iid}", "columns": ["field", "value"], "rows": rows},
                 {"title": "Predictions", "columns": ["role", "model", "status", "score", "late", "model ms"],
                  "rows": [[p["role"], p["model"], p["status"], p["score"], p["late"], p["model_ms"]] for p in preds]}]
        if reg_rows:
            facts.append({"title": "Heatmap regions (where the anomaly map is highest)",
                          "columns": ["model", "location", "area % of image", "box x0, y0, x1, y1 (fractions)", "peak"],
                          "rows": reg_rows})
        notes = ["The routing explanation is the stored decision trace; it states which thresholds applied, not a physical cause."]
        if regions:
            notes.append("Heatmap regions show where the model's anomaly map is highest (at or above half of its own range). "
                         "Every map has a hottest area, also for an accepted part; only the score against the threshold decides.")
        return {"range": None, "data": {"inspection_id": iid, "decision": d, "routing_explanation": v["routing_explanation"],
                                        "predictions": preds, "heatmap_regions": regions,
                                        "events": [{"kind": e["kind"], "utc": e["utc"], "detail": e["detail"]} for e in v["events"]],
                                        "timeline": v["timeline"]},
                "facts": facts, "links": [{"label": "inspection record", "href": f"/app/#/inspection/{iid}"}], "notes": notes}

    def list_sessions(self, since=None, until=None, preset=None, limit=10) -> dict:
        r = self.range(since, until, preset)
        try:
            limit = max(1, min(MAX_ROWS, int(limit)))
        except (TypeError, ValueError):
            raise ToolError("invalid_limit", f"limit must be an integer 1..{MAX_ROWS}") from None
        ss = list(reversed(self.ctx.db.sessions_overlapping(r["since"], r["until"])))[:limit]
        rows = [[s["session_id"], s["source_type"], s["category_key"], s["state"], s["created_utc"], s["stopped_utc"], s["end_reason"],
                 (s["counters"].get("counters") or {}).get("processed")] for s in ss]
        return {"range": r, "data": {"sessions": [{k: s[k] for k in ("session_id", "source_type", "category_key", "state",
                                                                      "created_utc", "started_utc", "stopped_utc", "end_reason")} for s in ss]},
                "facts": [{"title": f"Sessions (newest first) · {r['label']}",
                           "columns": ["session", "source", "category", "state", "created (UTC)", "stopped (UTC)", "end reason", "processed"],
                           "rows": rows}],
                "links": [{"label": f"session {s['session_id'][:8]} summary (CSV)", "href": f"/api/v1/sessions/{s['session_id']}/summary.csv"} for s in ss]}

    def session_summary(self, session_id: str | None = None) -> dict:
        from piad_ec.app.analytics import session_summary
        if session_id in (None, "", "latest"):
            latest = self.ctx.db.sessions(limit=1)
            if not latest:
                raise ToolError("session_not_found", "no acquisition session has been recorded")
            sid = latest[0]["session_id"]
        else:
            sid = self._uuid_or_prefix(session_id, "session", self.ctx.db.session)
        s = session_summary(self.ctx, sid)
        ses, an = s["session"], s["analytics"]
        q, c = an["quality"], ses.get("counters") or {}
        rows = [["session", sid], ["source", ses.get("source_type")], ["category", ses.get("category_key")], ["state", ses.get("state")],
                ["end reason", ses.get("end_reason")], ["started (UTC)", ses.get("started_utc")], ["stopped (UTC)", ses.get("stopped_utc")],
                ["frames captured", c.get("captured")], ["processed", c.get("processed")], ["dropped", c.get("dropped")],
                ["read failures", c.get("read_failed")], ["cancelled", c.get("cancelled")],
                *[[o, q["outcomes"][o]] for o in OUTCOMES], ["defect rate", _fmt_pct(q["defect_rate"])],
                ["escalated", q["escalated"]], ["decision latency median ms (n)",
                 f"{'insufficient samples' if an['latency_ms']['decision_all']['median'] is None else round(an['latency_ms']['decision_all']['median'], 1)} (n={an['latency_ms']['decision_all']['n']})"]]
        cfg = ses.get("config") or {}
        return {"range": None, "data": {"session": {k: ses.get(k) for k in ("session_id", "source_type", "category_key", "state", "end_reason",
                                                                            "created_utc", "started_utc", "stopped_utc", "counters", "failed")},
                                        "config": {k: cfg.get(k) for k in ("root", "path", "order", "interval_ms", "queue_capacity",
                                                                           "queue_policy", "files", "device", "device_label") if k in cfg},
                                        "quality": q, "latency_ms": an["latency_ms"], "reliability": an["reliability"]},
                "facts": [{"title": f"Session {sid[:8]}", "columns": ["field", "value"], "rows": rows}],
                "links": [{"label": "summary (JSON)", "href": f"/api/v1/sessions/{sid}/summary"},
                          {"label": "summary (CSV)", "href": f"/api/v1/sessions/{sid}/summary.csv"}]}

    def system_status(self) -> dict:
        from piad_ec.app.services import readiness
        st, rd = readiness(self.ctx)
        p = self.ctx.cloud_probe(force=True)          # 'now' means a fresh check, not the cached probe
        act = self.ctx.acquisition.manager.active() if self.ctx.acquisition else None
        edge = [{"category": k, "model": m["registry_id"], "status": m["status"], "loaded": m["loaded"]} for k, m in self.ctx.edge_models.items()]
        cloud = [{"category": k, "model": m["registry_id"], "status": m["status"]} for k, m in self.ctx.cloud_models.items()]
        pol = [{"category": k, "policy": p_.policy_id, "status": p_.status, "thresholds": p_.thresholds()} for k, p_ in self.ctx.policies.items()]
        rows = [["readiness", rd["status"]], ["cloud service", "reachable" if p["reachable"] else "not reachable"],
                *[[f"edge model {e['category']}", f"{e['model']} ({e['status']}, {'loaded' if e['loaded'] else 'not loaded'})"] for e in edge],
                *[[f"cloud model {c['category']}", f"{c['model']} ({c['status']})"] for c in cloud],
                *[[f"routing {x['category']}", f"{x['policy']} ({x['status']})"] for x in pol],
                ["active acquisition session", f"{act.spec.source_type} {act.state}" if act else "none"]]
        return {"range": None, "data": {"readiness": rd["status"], "cloud_reachable": p["reachable"], "edge_models": edge,
                                        "cloud_models": cloud, "routing": pol,
                                        "active_session": None if not act else {"source_type": act.spec.source_type, "state": act.state}},
                "facts": [{"title": "System status (now)", "columns": ["item", "value"], "rows": rows}],
                "notes": ["Service addresses, file locations and credentials are not reported."]}

    def project_overview(self) -> dict:
        """Project context for questions about the system itself. Everything comes from the running configuration and
        model registry (no stored inspection data is needed)."""
        cfg, pl = self.ctx.cfg, self.ctx.cfg.pipeline
        cats = []
        for k, pol in self.ctx.policies.items():
            t = pol.thresholds()
            cats.append({"category": k, "edge_model": self.ctx.edge_models.get(k, {}).get("registry_id"),
                         "edge_status": self.ctx.edge_models.get(k, {}).get("status"),
                         "cloud_model": self.ctx.cloud_models.get(k, {}).get("registry_id"), "policy": pol.policy_id,
                         "policy_status": pol.status, "cloud_only": pol.cloud_only,
                         "edge_normal_at_or_below": None if pol.cloud_only else round(t["normal_at_or_below"], 4),
                         "edge_anomaly_above": None if pol.cloud_only else round(t["anomaly_above"], 4),
                         "cloud_reject_above": round(t["cloud_tau"], 4)})
        deadline = None if pl.deadline_ms is None else int(pl.deadline_ms)
        wait = None if pl.cloud_timeout_ms is None else int(pl.cloud_timeout_ms)
        rows = [
            ["application", "PIAD Inspect: automated visual inspection of industrial parts with an edge-cloud model cascade "
                            "(research prototype)"],
            ["dataset", "PIAD (Pose and Illumination agnostic Anomaly Detection, CVPR 2025): real and simulated industrial parts"],
            ["edge model", "EfficientAD-S (student-teacher anomaly detector) inside the backend; scores every image and draws a "
                           "heatmap; EXPERIMENTAL pilot"],
            ["cloud model", "PatchCore (Wide-ResNet-50-2 patch features compared with a memory bank of normal patches) in a "
                            "separate inference service; consulted only for uncertain images"],
            ["edge compute device", str(cfg.edge.device or "default")],
            ["routing", "edge score at or below the normal threshold: ACCEPT; above the anomaly threshold: REJECT; in between: "
                        "uncertain, sent to PatchCore, whose score decides (above the cloud threshold: REJECT, else ACCEPT)"],
            ["no cloud verdict in time", "the uncertain image is held for REVIEW by a person (never guessed)"],
            ["no valid model score", "SYSTEM_FAILURE; actuator command SAFE_HOLD"],
            ["decision deadline", f"{deadline} ms from image capture" if deadline is not None else "none"],
            ["maximum PatchCore wait", f"{wait} ms" if wait is not None else "none"],
            ["actuator", "simulated reject gate: commands PASS, REJECT, HOLD_FOR_REVIEW, SAFE_HOLD are recorded, no device moves"],
            ["image sources", "folder replay, single-image upload, browser camera, device camera"],
            *[[f"category {c['category']}",
               (f"PatchCore only (no edge model), cloud {c['cloud_model']}; policy {c['policy']} ({c['policy_status']}): "
                f"cloud reject > {c['cloud_reject_above']}") if c["cloud_only"] else
               (f"edge {c['edge_model']} ({c['edge_status']}), cloud {c['cloud_model']}; "
                f"policy {c['policy']} ({c['policy_status']}): normal <= {c['edge_normal_at_or_below']}, "
                f"anomaly > {c['edge_anomaly_above']}, cloud reject > {c['cloud_reject_above']}")] for c in cats],
            ["known limits", "the edge model is an experimental pilot and sensitive to lighting; routing thresholds are a DEMO "
                             "policy derived from validation images; photos of other objects are outside the training data"],
        ]
        return {"range": None, "data": {"categories": cats, "deadline_ms": deadline, "cloud_timeout_ms": wait,
                                        "edge_device": cfg.edge.device},
                "facts": [{"title": "PIAD Inspect: how it works (active configuration)", "columns": ["item", "value"], "rows": rows}],
                "notes": ["Taken from the running configuration and model registry."]}

    def machine_info(self) -> dict:
        from piad_ec.app.machine import host_info
        h = host_info()
        cfg = self.ctx.cfg
        act = self.ctx.acquisition.manager.active() if self.ctx.acquisition else None
        st = self.ctx.db.table_counts()
        up_s = time.monotonic() - self.ctx.started_monotonic
        pace = None
        if act is not None:
            c = act.spec.config
            pace = {"source": act.spec.source_type, "state": act.state, "interval_ms": c.get("interval_ms"),
                    "speed": c.get("speed"), "effective_interval_ms": c.get("effective_interval_ms")}
        n_edge = sum(1 for p in self.ctx.policies.values() if not p.cloud_only)
        rows = [["processor", h["processor"]], ["logical cores", h["logical_cores"]],
                ["memory total GB", h["memory_total_gb"]], ["memory available GB", h["memory_available_gb"]],
                ["operating system", h["operating_system"]],
                ["edge model device (EfficientAD-S)", str(cfg.edge.device or "default")],
                ["cloud model service (PatchCore)", "separate inference service on this station"],
                ["categories with edge + cloud models", n_edge],
                ["categories inspected by PatchCore only", len(self.ctx.policies) - n_edge],
                ["decision deadline ms", cfg.pipeline.deadline_ms], ["PatchCore wait ms", cfg.pipeline.cloud_timeout_ms],
                ["actuator", "simulated reject gate (commands are recorded; nothing moves)"],
                ["uptime s", round(up_s)], ["stored inspections", st["items"]], ["stored sessions", st["sessions"]],
                ["active session", f"{pace['source']} {pace['state']}, one image every "
                                   f"{round(pace['effective_interval_ms'] or 0)} ms" if pace and pace.get("effective_interval_ms") is not None
                 else (f"{pace['source']} {pace['state']}" if pace else "none")]]
        return {"range": None, "data": {"host": h, "edge_device": cfg.edge.device, "deadline_ms": cfg.pipeline.deadline_ms,
                                        "cloud_timeout_ms": cfg.pipeline.cloud_timeout_ms, "uptime_s": round(up_s),
                                        "stored": st, "active_session": pace},
                "facts": [{"title": "Inspection station (this computer, now)", "columns": ["item", "value"], "rows": rows}],
                "notes": ["Host name, user, addresses and file locations are not reported."]}

    def maintenance_checks(self, since=None, until=None, preset=None) -> dict:
        """Deterministic checks over the stored records. Every finding carries its figures; the suggestion is an action
        to verify, never a diagnosed cause."""
        r = self.range(since, until, preset)
        a = self._analytics(r)
        q, rel, acq = a["quality"], a["reliability"], a["acquisition"]["date_range_split"]
        n = q["inspections"]
        out = []

        def add(sev, area, finding, check, evidence):
            out.append({"severity": sev, "area": area, "finding": finding, "suggested_check": check, "evidence": evidence})
        if n == 0:
            add("info", "data", f"no inspections were recorded in {r['label']}", "run a session or widen the time range", {"inspections": 0})
        cloud_bad = rel["cloud_timeouts"] + rel["cloud_unavailable"] + rel["cloud_backlog_full"] + rel["cloud_no_time_left"]
        if cloud_bad:
            add("action", "cloud model service", f"{cloud_bad} of {rel['escalated']} escalated inspections got no PatchCore "
                f"verdict in time (timeouts {rel['cloud_timeouts']}, unavailable {rel['cloud_unavailable']}, backlog full "
                f"{rel['cloud_backlog_full']}, no time left {rel['cloud_no_time_left']})",
                "check that the PatchCore service is running and not overloaded; slow the line down (longer interval) if "
                "the backlog or the deadline is the limit", {"no_cloud_verdict": cloud_bad, "escalated": rel["escalated"]})
        rs = q["review_share"]
        if not rs["no_data"] and rs["numerator"] and rs["value"] >= 0.05:
            add("warning", "manual review load", f"{rs['numerator']} of {rs['denominator']} inspections ({100 * rs['value']:.1f} %) "
                "are waiting for a person (REVIEW)", "work through the REVIEW queue; a high share usually follows cloud "
                "unavailability", {"review": rs["numerator"], "inspections": rs["denominator"]})
        if rel["system_failures"]:
            add("action", "models", f"{rel['system_failures']} inspections ended in SYSTEM_FAILURE (no valid model score)",
                "open one of them and check the model status on the System page and the error events",
                {"system_failures": rel["system_failures"]})
        if rel["deadline_missed"]:
            add("warning", "timing", f"{rel['deadline_missed']} decisions missed the decision deadline of "
                f"{self.ctx.cfg.pipeline.deadline_ms} ms", "reduce the line speed (increase the interval) or reduce other "
                "load on this computer", {"deadline_missed": rel["deadline_missed"], "deadline_ms": self.ctx.cfg.pipeline.deadline_ms})
        if rel["late_cloud_records"]:
            add("info", "timing", f"{rel['late_cloud_records']} PatchCore results arrived after the decision was final",
                "these were recorded but did not change decisions; frequent late results mean PatchCore is slower than "
                "the allowed wait on this hardware", {"late_cloud_records": rel["late_cloud_records"]})
        if acq["frames_dropped_all_sources"]:
            add("warning", "camera", f"{acq['frames_dropped_all_sources']} camera frames were dropped because inspection "
                "could not keep up", "increase the camera interval", {"frames_dropped": acq["frames_dropped_all_sources"]})
        if acq["read_failures"]:
            add("warning", "image source", f"{acq['read_failures']} images could not be read", "check the image files of "
                "the folder (format, corruption) or the camera connection", {"read_failures": acq["read_failures"]})
        for c in a["by_category"]:
            dr = c["defect_rate"]
            if not dr["no_data"] and dr["denominator"] >= 20 and dr["value"] >= 0.2:
                add("warning", f"category {c['category_key']}", f"{dr['numerator']} of {dr['denominator']} model verdicts "
                    f"({100 * dr['value']:.1f} %) were REJECT", "look at the rejected parts of this category (heatmaps) and "
                    "check the upstream process, the material and the camera set-up for this product",
                    {"category": c["category_key"], "reject": dr["numerator"], "verdicts": dr["denominator"]})
        if r["since"] is not None:                      # rising reject rate: this range against the 7 days before it
            from datetime import datetime as _dt
            s0 = _dt.fromisoformat(r["since"].replace("Z", "+00:00"))
            prev = compute(self.ctx, since=(s0 - timedelta(days=7)).isoformat(), until=r["since"])
            before = {c["category_key"]: c["defect_rate"] for c in prev["by_category"]}
            for c in a["by_category"]:
                now_, b = c["defect_rate"], before.get(c["category_key"])
                if (b and not now_["no_data"] and not b["no_data"] and now_["denominator"] >= 20 and b["denominator"] >= 20
                        and now_["value"] >= 2 * b["value"] and now_["value"] - b["value"] >= 0.05):
                    add("warning", f"category {c['category_key']}", f"reject rate rose to {100 * now_['value']:.1f} % "
                        f"({now_['numerator']} of {now_['denominator']}) from {100 * b['value']:.1f} % ({b['numerator']} of "
                        f"{b['denominator']}) in the 7 days before", "check what changed on this product line (tooling, "
                        "material batch, lighting, camera position)", {"category": c["category_key"]})
        st = self.ctx.db.table_counts()
        if st["items"] >= 20000:
            add("info", "storage", f"{st['items']} inspections are stored", "export and delete old sessions on the Data "
                "page to keep the database small", {"inspections_stored": st["items"]})
        if any(p.status == "demo" for p in self.ctx.policies.values()):
            add("info", "configuration", "the routing thresholds are a DEMO policy derived from validation images",
                "validate the thresholds on parts from this line before relying on the reject rates", {})
        sev_rank = {"action": 0, "warning": 1, "info": 2}
        out.sort(key=lambda x: sev_rank[x["severity"]])
        rows = [[x["severity"], x["area"], x["finding"], x["suggested_check"]] for x in out]
        return {"range": r, "data": {"checks": out, "inspections": n},
                "facts": [{"title": f"Maintenance and operations checks · {r['label']}",
                           "columns": ["severity", "area", "finding (stored figures)", "suggested check"], "rows": rows}],
                "notes": ["Suggested checks are actions to verify. The records contain scores, thresholds and timings, not "
                          "physical causes."]}

    def explain_terms(self, terms: list | None = None) -> dict:
        keys = list(GLOSSARY)
        if terms:
            want = [str(t).strip() for t in terms][:10]
            sel = []
            for t in want:
                tl = t.lower().replace(" ", "_")
                sel += [k for k in keys if tl == k.lower() or tl == k.lower().removeprefix("metric:") or tl in k.lower()]
            keys = list(dict.fromkeys(sel)) or keys
        return {"range": None, "data": {"definitions": {k: GLOSSARY[k] for k in keys}},
                "facts": [{"title": "Definitions", "columns": ["term", "definition"], "rows": [[k.removeprefix("metric:"), GLOSSARY[k]] for k in keys]}]}
