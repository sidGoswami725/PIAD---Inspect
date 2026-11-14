"""Quality and operational analytics (Phase 6.5), computed from the stored records only.

Rules (approved 2026-11-12, D72):
  * only a final model-based REJECT is a detected defect; REVIEW (held for a human) and SYSTEM_FAILURE (no valid model
    score) are reported separately and never counted as defects;
  * defect rate = REJECT / (ACCEPT + REJECT); acceptance rate among decided inspections = ACCEPT / (ACCEPT + REJECT);
    REVIEW and SYSTEM_FAILURE shares are shown against the total number of inspections;
  * routing rates (cloud escalation, edge-only) are shares of the inspections with a final decision;
  * no accuracy, precision, recall or F1: the application has no ground-truth labels;
  * latency percentiles need at least 5 (median), 20 (p95) and 100 (p99) samples; below that the value is withheld
    ("Insufficient samples") and the sample count is always reported;
  * time ranges are [since, until) in UTC on the inspection's creation time (``items.created_utc``);
  * camera frame drops and queue backpressure come from cumulative ``acquisition_snapshot`` events (written at most
    about once per second): a range total is the difference between the last snapshot before the range end and the
    last snapshot before the range start. Sessions recorded before snapshots existed are listed separately with their
    whole-session totals ("not date-range split"); unavailable values stay null, never zero.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone

import numpy as np

from piad_ec.acquisition.manager import SNAPSHOT_EVENT, SNAPSHOT_FIELDS
from piad_ec.inference.record import utc_now
from piad_ec.service.db import ERROR_EVENT_KINDS, json_safe, normalize_utc

OUTCOMES = ("ACCEPT", "REVIEW", "REJECT", "SYSTEM_FAILURE")
MIN_SAMPLES = {"median": 5, "p95": 20, "p99": 100}
SNAPSHOT_RESOLUTION_S = 1.0
CAMERA_SOURCES = ("device_camera", "browser_camera")
BUCKETS = {"hour": (13, timedelta(hours=1)), "day": (10, timedelta(days=1))}

DEFINITIONS = {
    "inspections": "Inspections created in the range (items.created_utc in [since, until), UTC).",
    "decided": "Inspections with a final decision (one per inspection).",
    "defect_rate": "Model defect rate = REJECT / (ACCEPT + REJECT). Only a final model-based REJECT is a defect; "
                   "REVIEW and SYSTEM_FAILURE are not model verdicts and are excluded.",
    "acceptance_rate": "Acceptance rate among decided inspections = ACCEPT / (ACCEPT + REJECT); REVIEW and "
                       "SYSTEM_FAILURE are excluded from the denominator.",
    "review_share": "REVIEW / total inspections: uncertain items held for a human because no valid cloud verdict "
                    "was available.",
    "system_failure_share": "SYSTEM_FAILURE / total inspections: no valid score from any model (operational fault).",
    "escalation_rate": "Cloud escalation rate = escalated / decided inspections (edge score uncertain, or no valid "
                       "edge score).",
    "edge_only_rate": "Edge-only rate = decided by the edge model alone / decided inspections.",
    "latency": "Wall-clock milliseconds recorded by the running system. Percentiles are withheld below "
               "5 (median), 20 (p95) and 100 (p99) samples; the sample count n is always shown. Late cloud "
               "results are excluded.",
    "edge_inference": "Edge model total (decode, preprocess, forward, postprocess) per valid edge prediction.",
    "cloud_inference": "Cloud model total per valid, on-time cloud prediction.",
    "cloud_round_trip": "HTTP round trip of the cloud call measured by the backend.",
    "cloud_service_handler": "Handling time reported by the cloud service.",
    "network_and_http_overhead": "Round trip minus service handling time (network, HTTP, JSON).",
    "decision": "From the start of pipeline processing to the final decision.",
    "acquisition_queue_wait": "Time a frame waited in the acquisition session queue.",
    "capture_to_decision": "From capture (folder: file read; camera: frame capture; browser: receipt) to the final "
                           "decision (deadline minus time left).",
    "frame_drops": "Frames discarded because a camera session's queue was full, from cumulative snapshots "
                   "(resolution ~1 s); folder sessions never drop.",
    "backpressure": "Waits of a folder session's reader for queue space, from cumulative snapshots (~1 s).",
}


def _pct(values) -> dict:
    a = np.asarray([v for v in values if v is not None], dtype=float)
    n = int(a.size)
    out = {"n": n, "min_samples": dict(MIN_SAMPLES), "insufficient": [],
           "max": float(a.max()) if n else None}
    for k, q in (("median", 50), ("p95", 95), ("p99", 99)):
        if n >= MIN_SAMPLES[k]:
            out[k] = float(np.percentile(a, q))
        else:
            out[k] = None
            out["insufficient"].append(k)
    out["mean"] = float(a.mean()) if n >= MIN_SAMPLES["median"] else None
    return out


def _rate(num: int, den: int, key: str) -> dict:
    return {"value": (num / den) if den else None, "numerator": num, "denominator": den, "no_data": den == 0,
            "definition": DEFINITIONS[key]}


def _outcome_counts(rows) -> dict:
    c = {o: 0 for o in OUTCOMES}
    for r in rows:
        if r["outcome"] in c:
            c[r["outcome"]] += 1
    return c


def _quality(rows, inspections: int) -> dict:
    c = _outcome_counts(rows)
    model = c["ACCEPT"] + c["REJECT"]
    decided = len(rows)
    esc = sum(r["route_state"] in ("uncertain", "no_edge_score") for r in rows)
    edge_only = sum(r["route_state"] in ("confident_normal", "confident_anomaly") for r in rows)
    return {"inspections": inspections, "decided": decided, "outcomes": c, "model_verdicts": model,
            "defect_rate": _rate(c["REJECT"], model, "defect_rate"),
            "acceptance_rate": _rate(c["ACCEPT"], model, "acceptance_rate"),
            "review_share": _rate(c["REVIEW"], inspections, "review_share"),
            "system_failure_share": _rate(c["SYSTEM_FAILURE"], inspections, "system_failure_share"),
            "escalated": esc, "edge_only": edge_only,
            "escalated_decided_by_cloud": sum(r["source"] == "cloud" for r in rows),
            "escalation_rate": _rate(esc, decided, "escalation_rate"),
            "edge_only_rate": _rate(edge_only, decided, "edge_only_rate")}


def _bucket_series(rows, bucket: str, since: str | None, until: str | None) -> list[dict]:
    n, step = BUCKETS[bucket]
    counts: dict[str, dict] = {}
    for r in rows:
        b = r["created_utc"][:n]
        e = counts.setdefault(b, {o: 0 for o in OUTCOMES})
        e[r["outcome"]] += 1
    keys = set(counts)
    start = since or (min(keys) if keys else None)
    if start is not None:                                 # fill empty buckets inside the range (zero = observed none)
        fmt = "%Y-%m-%dT%H" if bucket == "hour" else "%Y-%m-%d"
        t = datetime.strptime(start[:n], fmt).replace(tzinfo=timezone.utc)
        end = datetime.fromisoformat(until) if until else datetime.now(timezone.utc)
        while t < end and len(keys) < 2000:
            keys.add(t.strftime(fmt))
            t += step
    return [{"bucket": k, **counts.get(k, {o: 0 for o in OUTCOMES}),
             "total": sum(counts.get(k, {}).values())} for k in sorted(keys)]


def _acquisition(db, since, until, filters) -> dict:
    """Drops / backpressure in the range from cumulative snapshots; older sessions listed whole ("not split")."""
    sessions = {s["session_id"]: s for s in db.sessions_overlapping(since, until)}
    if filters.get("session_id"):
        sessions = {k: v for k, v in sessions.items() if k == filters["session_id"]}
    if filters.get("source_type"):
        sessions = {k: v for k, v in sessions.items() if v["source_type"] == filters["source_type"]}
    if filters.get("category_key"):
        sessions = {k: v for k, v in sessions.items() if v["category_key"] == filters["category_key"]}
    by_session: dict[str, list] = {}
    for e in db.events_of_kind(SNAPSHOT_EVENT, until):
        sid = e["detail"].get("session_id")
        if sid in sessions:
            by_session.setdefault(sid, []).append(e)
    split, unsplit = [], []
    zero = {k: 0 for k in SNAPSHOT_FIELDS}
    for sid, s in sessions.items():
        snaps = by_session.get(sid)
        if not snaps:
            snap = s["counters"] or {}
            c, q = snap.get("counters") or {}, snap.get("queue") or {}
            unsplit.append({"session_id": sid, "source_type": s["source_type"], "state": s["state"],
                            "created_utc": s["created_utc"], "stopped_utc": s["stopped_utc"],
                            "dropped": c.get("dropped"), "captured": c.get("captured"),
                            "backpressure_waits": q.get("backpressure_waits"), "backpressure_ms": q.get("backpressure_ms"),
                            "note": "not date-range split: whole-session totals (recorded before timestamped snapshots)"})
            continue
        before = [x for x in snaps if since is not None and x["utc"] < since]
        base = before[-1]["detail"] if before else zero
        end = snaps[-1]["detail"]
        if since is not None and snaps[-1]["utc"] < since:
            continue                                      # nothing changed inside the range
        d = {k: (end.get(k) or 0) - (base.get(k) or 0) for k in SNAPSHOT_FIELDS}
        split.append({"session_id": sid, "source_type": s["source_type"], "state": s["state"], **d,
                      "snapshots_in_range": sum(1 for x in snaps if since is None or x["utc"] >= since)})
    tot = lambda rows, k: sum(r[k] for r in rows)  # noqa: E731
    cams = [r for r in split if r["source_type"] in CAMERA_SOURCES]
    return {
        "resolution_s": SNAPSHOT_RESOLUTION_S, "definition_drops": DEFINITIONS["frame_drops"],
        "definition_backpressure": DEFINITIONS["backpressure"],
        "date_range_split": {"sessions": len(split), "camera_frames_captured": tot(cams, "captured"),
                             "camera_frames_dropped": tot(cams, "dropped"),
                             "frames_dropped_all_sources": tot(split, "dropped"),
                             "backpressure_waits": tot(split, "backpressure_waits"),
                             "backpressure_s": round(tot(split, "backpressure_ms") / 1e3, 3),
                             "frames_cancelled": tot(split, "cancelled"), "read_failures": tot(split, "read_failed"),
                             "frozen_frames": tot(split, "frozen_frames"), "per_session": split},
        "not_date_range_split": unsplit}


def compute(ctx, *, since=None, until=None, category_key=None, source_type=None, session_id=None,
            bucket: str | None = None) -> dict:
    since, until = normalize_utc(since), normalize_utc(until)
    if since and until and until <= since:
        raise ValueError("until must be later than since")
    db = ctx.db
    f = {k: v for k, v in dict(since=since, until=until, category_key=category_key, source_type=source_type,
                                session_id=session_id).items() if v is not None}
    rows = db.outcome_rows(**f)
    inspections = db.count_items(**f)
    q = _quality(rows, inspections)
    if bucket is None:
        first = min((r["created_utc"] for r in rows), default=None)
        span_start = since or first
        end = until or utc_now()
        bucket = "hour" if span_start is None or (datetime.fromisoformat(end) - datetime.fromisoformat(span_start)) \
            <= timedelta(days=2) else "day"
    if bucket not in BUCKETS:
        raise ValueError("bucket must be hour or day")
    tr = db.transport_times("cloud", **f)
    esc_rows = [r for r in rows if r["route_state"] in ("uncertain", "no_edge_score")]
    latency = {
        "edge_inference": _pct(db.inference_times("edge", **f)),
        "cloud_inference": _pct(db.inference_times("cloud", **f)),
        "cloud_round_trip": _pct([t["round_trip_ms"] for t in tr]),
        "cloud_service_handler": _pct([t["service_ms"] for t in tr]),
        "network_and_http_overhead": _pct([t["round_trip_ms"] - t["service_ms"] for t in tr if t["service_ms"] is not None]),
        "decision_all": _pct([r["latency_ms"] for r in rows]),
        "decision_edge_only": _pct([r["latency_ms"] for r in rows if r["route_state"] in ("confident_normal", "confident_anomaly")]),
        "decision_escalated": _pct([r["latency_ms"] for r in esc_rows]),
        "acquisition_queue_wait": _pct([r["queue_ms"] for r in rows]),
        "capture_to_decision": _pct([r["deadline_ms"] - r["time_left_ms"] for r in rows
                                     if r["deadline_ms"] is not None and r["time_left_ms"] is not None]),
    }
    cloud_status: dict[str, int] = {}
    for r in esc_rows:
        cloud_status[r["cloud_status"] or "none"] = cloud_status.get(r["cloud_status"] or "none", 0) + 1
    reliability = {
        "escalated": len(esc_rows), "cloud_status_of_escalated": cloud_status,
        "cloud_timeouts": cloud_status.get("timeout", 0), "cloud_unavailable": cloud_status.get("unavailable", 0),
        "cloud_backlog_full": cloud_status.get("skipped_backlog_full", 0),
        "cloud_no_time_left": cloud_status.get("skipped_no_time", 0),
        "cloud_invalid_output": sum(v for k, v in cloud_status.items()
                                    if k not in ("ok", "degraded", "timeout", "unavailable", "skipped_backlog_full",
                                                 "skipped_no_time", "not_called", "none")),
        "system_failures": q["outcomes"]["SYSTEM_FAILURE"],
        "deadline_missed": sum(r["deadline_met"] == 0 for r in rows),
        "late_cloud_records": db.late_record_count(**f),
        "error_events": db.error_event_counts(ERROR_EVENT_KINDS, **f),
        "note": "Counts of the selected inspections; error events are those attached to them.",
    }
    by_cat, by_src, by_sess = {}, {}, {}
    for r in rows:
        by_cat.setdefault(r["category_key"], []).append(r)
        by_src.setdefault(r["source_type"] or "unknown", []).append(r)
        if r["session_id"]:
            by_sess.setdefault(r["session_id"], []).append(r)
    n_by = lambda field: _count_by(db, f, field)  # noqa: E731
    cat_n, src_n = n_by("category_key"), n_by("source_type")
    sessions = []
    for sid, rr in by_sess.items():
        s = db.session(sid) or {}
        sessions.append({"session_id": sid, "source_type": s.get("source_type"), "category_key": s.get("category_key"),
                         "state": s.get("state"), "created_utc": s.get("created_utc"), "started_utc": s.get("started_utc"),
                         "stopped_utc": s.get("stopped_utc"), "end_reason": s.get("end_reason"),
                         "replay_of": s.get("replay_of"), **_quality(rr, len(rr)),
                         "decision_latency_ms": _pct([r["latency_ms"] for r in rr]),
                         "links": {"summary_json": f"/api/v1/sessions/{sid}/summary",
                                   "summary_csv": f"/api/v1/sessions/{sid}/summary.csv"}})
    sessions.sort(key=lambda x: x["created_utc"] or "")
    return json_safe({
        "kind": "analytics", "generated_utc": utc_now(),
        "range": {"since": since, "until": until, "timezone": "UTC", "interval": "[since, until)",
                  "basis": "inspection creation time (items.created_utc)"},
        "filters": {k: v for k, v in dict(category_key=category_key, source_type=source_type, session_id=session_id).items()
                    if v is not None},
        "definitions": DEFINITIONS, "min_samples": MIN_SAMPLES,
        "not_reported": "accuracy, precision, recall, F1: no ground-truth labels are available to the application",
        "quality": q,
        "trend": {"bucket": bucket, "timezone": "UTC", "series": _bucket_series(rows, bucket, since, until)},
        "by_category": [{"category_key": k, **_quality(v, cat_n.get(k, len(v)))} for k, v in sorted(by_cat.items())],
        "by_source": [{"source_type": k, **_quality(v, src_n.get(k, len(v)))} for k, v in sorted(by_src.items())],
        "sessions": sessions, "latency_ms": latency, "reliability": reliability,
        "acquisition": _acquisition(db, since, until, f),
        "configuration": {"model_versions": db.model_versions(**f),
                          "routing_recorded": [{"category_key": r["category_key"], "policy_id": r["policy_id"],
                                                "policy_status": r["policy_status"], "decisions": r["n"],
                                                "thresholds": json.loads(r["thresholds_json"])} for r in db.routing_configs(**f)],
                          "routing_current": [{"category_key": ck, "policy_id": p.policy_id, "status": p.status,
                                               "thresholds": p.thresholds()} for ck, p in ctx.policies.items()]},
    })


def _count_by(db, f: dict, field: str) -> dict:
    """Total inspections (decided or not) per category / source type for the share denominators."""
    col = {"category_key": "i.category_key", "source_type": "COALESCE(i.source_type, 'unknown')"}[field]
    where, args = db._filters(**f)
    return {r["k"]: r["n"] for r in db._rows(
        f"SELECT {col} AS k, COUNT(*) AS n FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id WHERE 1 = 1"
        + where + " GROUP BY k", tuple(args))}


# ---------------------------------------------------------------------------------------------------- CSV
def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)                      # shortest exact round trip (no precision loss)
    return str(v)


def _preamble(lines: dict) -> str:
    return "".join(f"# {k}: {v}\n" for k, v in lines.items())


def analytics_csv(a: dict) -> str:
    """Long format: section, metric, value, numerator, denominator, n, unit, definition."""
    out = io.StringIO()
    out.write(_preamble({
        "report": "PIAD edge-cloud inspection analytics (generated from stored records)",
        "generated_utc": a["generated_utc"], "range_utc": f"[{a['range']['since'] or 'beginning'}, {a['range']['until'] or 'now'})",
        "range_basis": a["range"]["basis"], "filters": json.dumps(a["filters"]) or "{}",
        "model_versions": "; ".join(f"{m['role']}={m['model_version']} (n={m['n']})" for m in a["configuration"]["model_versions"]) or "none",
        "routing_recorded": "; ".join(f"{r['category_key']}={r['policy_id']} ({r['policy_status']}) "
                                      f"{json.dumps(r['thresholds'], sort_keys=True)}" for r in a["configuration"]["routing_recorded"]) or "none",
        "not_reported": a["not_reported"],
        "percentile_minimum_samples": json.dumps(a["min_samples"])}))
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["section", "metric", "value", "numerator", "denominator", "n", "unit", "definition"])
    q = a["quality"]
    for k in ("inspections", "decided", "model_verdicts", "escalated", "edge_only", "escalated_decided_by_cloud"):
        w.writerow(["quality", k, q[k], "", "", "", "count", DEFINITIONS.get(k, "")])
    for o in OUTCOMES:
        w.writerow(["quality", f"outcome_{o}", q["outcomes"][o], "", "", "", "count", ""])
    for k in ("defect_rate", "acceptance_rate", "review_share", "system_failure_share", "escalation_rate", "edge_only_rate"):
        r = q[k]
        w.writerow(["quality", k, _fmt(r["value"]), r["numerator"], r["denominator"], "", "ratio", r["definition"]])
    for k, s in a["latency_ms"].items():
        for stat in ("median", "p95", "p99", "mean", "max"):
            val = s[stat]
            w.writerow(["latency", f"{k}_{stat}", _fmt(val) if val is not None else
                        ("insufficient samples" if stat in s["insufficient"] or (stat == "mean" and s["n"] < MIN_SAMPLES["median"]) else ""),
                        "", "", s["n"], "ms", DEFINITIONS.get(k, DEFINITIONS["decision"] if k.startswith("decision") else "")])
    rel = a["reliability"]
    for k in ("cloud_timeouts", "cloud_unavailable", "cloud_backlog_full", "cloud_no_time_left", "cloud_invalid_output",
              "system_failures", "deadline_missed", "late_cloud_records"):
        w.writerow(["reliability", k, rel[k], "", "", "", "count", ""])
    for k, v in rel["error_events"].items():
        w.writerow(["reliability", f"error_event_{k}", v, "", "", "", "count", rel["note"]])
    ds = a["acquisition"]["date_range_split"]
    for k in ("camera_frames_captured", "camera_frames_dropped", "frames_dropped_all_sources", "backpressure_waits",
              "backpressure_s", "frames_cancelled", "read_failures", "frozen_frames"):
        w.writerow(["acquisition", k, ds[k], "", "", "", "s" if k.endswith("_s") else "count",
                    f"from cumulative snapshots, resolution ~{a['acquisition']['resolution_s']:g} s"])
    for s in a["acquisition"]["not_date_range_split"]:
        for k in ("dropped", "backpressure_waits"):
            w.writerow(["acquisition_not_date_range_split", f"{s['session_id']}_{k}", _fmt(s[k]) if s[k] is not None else "unavailable",
                        "", "", "", "count", s["note"]])
    for dim, rows in (("category", a["by_category"]), ("source", a["by_source"])):
        for r in rows:
            key = r["category_key"] if dim == "category" else r["source_type"]
            for o in OUTCOMES:
                w.writerow([f"by_{dim}", f"{key}|outcome_{o}", r["outcomes"][o], "", "", "", "count", ""])
            for k in ("defect_rate", "acceptance_rate", "escalation_rate"):
                w.writerow([f"by_{dim}", f"{key}|{k}", _fmt(r[k]["value"]), r[k]["numerator"], r[k]["denominator"], "",
                            "ratio", r[k]["definition"]])
    for b in a["trend"]["series"]:
        for o in OUTCOMES:
            w.writerow([f"trend_{a['trend']['bucket']}", f"{b['bucket']}|{o}", b[o], "", "", "", "count", "UTC bucket"])
    return out.getvalue()


INSPECTION_COLUMNS = (
    "item_id", "created_utc", "capture_utc", "decided_utc", "category_key", "source_type", "session_id", "filename",
    "frame_seq", "outcome", "basis", "decided_by", "route_state", "reason", "edge_score", "edge_status",
    "edge_model_version", "cloud_score", "cloud_status", "cloud_model_version", "late_cloud_records", "policy_id",
    "policy_status", "threshold_normal_at_or_below", "threshold_anomaly_above", "threshold_cloud_tau",
    "decision_latency_ms", "queue_ms", "deadline_ms", "time_left_ms", "deadline_met", "actuator_command",
    "actuator_simulated", "actuation_ok", "image_sha256")


def inspections_csv(rows: list[dict], *, filters: dict, total: int, preamble: bool = True) -> str:
    out = io.StringIO()
    if preamble:
        out.write(_preamble({
            "report": "PIAD edge-cloud inspection history export (stored records; one row per inspection)",
            "generated_utc": utc_now(), "filters": json.dumps({k: v for k, v in filters.items() if v is not None}, sort_keys=True),
            "range": "[since, until) on inspection creation time, UTC; all times are UTC ISO 8601",
            "rows": f"{len(rows)} of {total} matching" + (" (truncated)" if len(rows) < total else ""),
            "notes": "outcome REVIEW / SYSTEM_FAILURE are not defects; images and heatmaps: GET /api/v1/inspections/{item_id}"}))
    w = csv.writer(out, lineterminator="\n")
    w.writerow(INSPECTION_COLUMNS)
    for r in rows:
        t = json.loads(r["thresholds_json"]) if r.get("thresholds_json") else {}
        row = {**r, "threshold_normal_at_or_below": t.get("normal_at_or_below"),
               "threshold_anomaly_above": t.get("anomaly_above"), "threshold_cloud_tau": t.get("cloud_tau"),
               "deadline_met": None if r["deadline_met"] is None else bool(r["deadline_met"]),
               "actuator_simulated": None if r["actuator_simulated"] is None else bool(r["actuator_simulated"]),
               "actuation_ok": None if r["actuation_ok"] is None else bool(r["actuation_ok"])}
        w.writerow([_fmt(row.get(c)) for c in INSPECTION_COLUMNS])
    return out.getvalue()


def session_summary(ctx, session_id: str) -> dict:
    view = ctx.acquisition.manager.view(session_id)
    a = compute(ctx, session_id=session_id)
    keep = ("session_id", "source_type", "category_key", "policy_id", "state", "config", "replay_of", "created_utc",
            "started_utc", "stopped_utc", "end_reason", "error", "stop_mode", "active_s", "counters", "failed", "queue",
            "listing", "failures", "cancelled_names", "dropped_examples", "summary", "accounting")
    return json_safe({"kind": "session_summary", "generated_utc": utc_now(),
                      "session": {k: view.get(k) for k in keep if k in view},
                      "analytics": {k: a[k] for k in ("quality", "latency_ms", "reliability", "acquisition",
                                                      "configuration", "definitions", "min_samples", "not_reported")}})


def session_summary_csv(s: dict) -> str:
    out = io.StringIO()
    ses = s["session"]
    out.write(_preamble({"report": "PIAD acquisition session summary (stored records)", "generated_utc": s["generated_utc"],
                         "session_id": ses["session_id"], "source_type": ses["source_type"],
                         "times_utc": f"created {ses.get('created_utc')} started {ses.get('started_utc')} stopped {ses.get('stopped_utc')}",
                         "config": json.dumps(ses.get("config"), sort_keys=True)}))
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["section", "key", "value", "numerator", "denominator", "n"])
    for k in ("state", "end_reason", "category_key", "policy_id", "replay_of", "active_s", "failed"):
        w.writerow(["session", k, _fmt(ses.get(k)), "", "", ""])
    for k, v in (ses.get("counters") or {}).items():
        if isinstance(v, dict):
            for kk, vv in v.items():
                w.writerow(["counters", f"{k}_{kk}", _fmt(vv), "", "", ""])
        else:
            w.writerow(["counters", k, _fmt(v), "", "", ""])
    for k, v in (ses.get("queue") or {}).items():
        w.writerow(["queue", k, _fmt(v), "", "", ""])
    q = s["analytics"]["quality"]
    for o in OUTCOMES:
        w.writerow(["quality", f"outcome_{o}", q["outcomes"][o], "", "", ""])
    for k in ("defect_rate", "acceptance_rate", "review_share", "system_failure_share", "escalation_rate", "edge_only_rate"):
        w.writerow(["quality", k, _fmt(q[k]["value"]), q[k]["numerator"], q[k]["denominator"], ""])
    for k, st in s["analytics"]["latency_ms"].items():
        for stat in ("median", "p95", "p99"):
            w.writerow(["latency_ms", f"{k}_{stat}", _fmt(st[stat]) if st[stat] is not None else "insufficient samples",
                        "", "", st["n"]])
    for m in s["analytics"]["configuration"]["model_versions"]:
        w.writerow(["model_versions", m["role"], m["model_version"], "", "", m["n"]])
    for r in s["analytics"]["configuration"]["routing_recorded"]:
        w.writerow(["routing", f"{r['category_key']}|{r['policy_id']} ({r['policy_status']})",
                    json.dumps(r["thresholds"], sort_keys=True), "", "", r["decisions"]])
    for f in ses.get("failures") or []:
        w.writerow(["failures", f.get("name"), f"{f.get('stage')}: {f.get('reason')}", "", "", ""])
    return out.getvalue()
