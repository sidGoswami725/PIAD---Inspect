"""Application services (no web-framework code): submission, inspection views, statistics, health, models.

Every value returned comes from the inspection database, the registry or a live check. Internal file paths, heatmap
file URIs and service URLs are never returned: images and heatmaps are addressed by API paths.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

import numpy as np

from piad_ec.app.context import AppContext
from piad_ec.app.explain import routing_explanation, timeline
from piad_ec.app.storage import inspect_image
from piad_ec.inference.record import utc_now
from piad_ec.service.db import ERROR_EVENT_KINDS, json_safe
from piad_ec.service.policy import OUTCOMES
from piad_ec.service.ports import Frame

API = "/api/v1"
SOURCE_TYPES = ("api_upload", "folder", "device_camera", "browser_camera")


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------------------------------------------- submission
def submit_image(ctx: AppContext, data: bytes, *, category_key: str, filename: str | None = None,
                 item_ref: str | None = None, source_type: str = "api_upload", capture_utc: str | None = None,
                 session_id: str | None = None, frame_seq: int | None = None,
                 received_monotonic: float | None = None, queue_ms: float | None = None) -> tuple[dict, bool]:
    """Run one image through the pipeline. Returns (inspection view, created). ``created`` is False for a duplicate
    ``item_ref`` (no new inspection, no inference, no actuation; the existing inspection is returned)."""
    item_id, created, _ = process_image(ctx, data, category_key=category_key, filename=filename, item_ref=item_ref,
                                        source_type=source_type, capture_utc=capture_utc, session_id=session_id,
                                        frame_seq=frame_seq, received_monotonic=received_monotonic, queue_ms=queue_ms)
    return inspection_view(ctx, item_id), created


def process_image(ctx: AppContext, data: bytes, *, category_key: str, filename: str | None = None,
                  item_ref: str | None = None, source_type: str = "api_upload", capture_utc: str | None = None,
                  session_id: str | None = None, frame_seq: int | None = None,
                  received_monotonic: float | None = None, queue_ms: float | None = None):
    """Store the image, create the inspection and run the coordinator. Returns (item_id, created, ItemResult | None);
    ItemResult is None for a duplicate detected before storage. Used by the upload endpoint and by acquisition
    workers (``queue_ms``: time the frame waited in the acquisition queue)."""
    received_monotonic = received_monotonic or time.monotonic()
    if not ctx.inspectable(category_key):
        raise AppError(422, "unknown_category", f"category {category_key!r} is not configured for inspection")
    if source_type not in SOURCE_TYPES:
        raise AppError(422, "invalid_source_type", f"source_type must be one of {SOURCE_TYPES}")
    if item_ref is not None and not (0 < len(item_ref) <= 200):
        raise AppError(422, "invalid_item_ref", "item_ref must be 1-200 characters")
    if item_ref is not None:
        existing = ctx.db.item_id_for_ref(item_ref)
        if existing is not None:
            ctx.db.add_event(existing, "duplicate_submission", {"item_ref": item_ref, "decided": True,
                                                                "detected": "before_storage"})
            return existing, False, None
    try:
        ext, w, h = inspect_image(data)
    except ValueError as e:
        raise AppError(415, "invalid_image", str(e)) from e
    stored = ctx.store.put_image(data, ext)
    meta = {"source_type": source_type, "filename": filename, "submitted_utc": utc_now(),
            "image_ref": stored["image_ref"], "image_sha256": stored["image_sha256"], "thumb_ref": stored["thumb_ref"],
            "session_id": session_id, "frame_seq": frame_seq,
            "queue_ms": None if queue_ms is None else round(float(queue_ms), 3)}
    frame = Frame(stored["path"], capture_utc or meta["submitted_utc"], category_key, filename or item_ref or "upload",
                  ctx.cfg.pipeline.deadline_ms, item_ref=item_ref, capture_monotonic=received_monotonic,
                  meta={k: v for k, v in meta.items() if v is not None})
    try:
        r = ctx.coordinator.process(frame)
    except Exception:
        ctx.store.discard(stored["image_ref"], stored["thumb_ref"])
        raise
    if r.duplicate:   # concurrent submission of the same item_ref: the other request created the inspection
        ctx.store.discard(stored["image_ref"], stored["thumb_ref"])
        return r.item_id, False, r
    publish_inspection(ctx, r.item_id)
    return r.item_id, True, r


_PUBLISH_LOCK = threading.Lock()


def publish_inspection(ctx: AppContext, item_id: str) -> None:
    """Live update: the history row of a newly decided inspection (never breaks the pipeline).

    Events go out in decision order. With several inspection workers, two decisions can be committed in one order and
    reach this function in the other; so each call publishes every decision after the last one published (the
    database's decision sequence), and a decision already published by another worker's call is skipped. The sequence
    is SQLite's rowid, which can be reused after the newest decisions were deleted (Data management); a decision whose
    sequence is not above the last published one is then published on its own and the sequence restarts from it."""
    if ctx.events is None:
        return
    try:
        row = ctx.db.item_row(item_id)
        if row is None or row.get("decision_seq") is None:
            return
        with _PUBLISH_LOCK:
            st = ctx.__dict__.setdefault("_published", {"seq": None, "recent": OrderedDict()})
            if item_id in st["recent"]:
                return                                            # already sent with an earlier worker's batch
            seq, last = row["decision_seq"], st["seq"]
            restart = last is None or seq <= last                 # first event, or a reused sequence number
            rows = [row] if restart else ctx.db.decided_after(last, 1000)
            if not any(r["item_id"] == item_id for r in rows):
                rows.append(row)
            for r in rows:
                if r["item_id"] not in st["recent"]:
                    ctx.events.publish("inspection", summary_row(r), id=r["decision_seq"])
                    st["recent"][r["item_id"]] = True
            st["seq"] = seq if restart else max([last] + [r["decision_seq"] for r in rows])
            while len(st["recent"]) > 4096:
                st["recent"].popitem(last=False)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("piad_ec.app").exception("live-update publish failed")


# ---------------------------------------------------------------------------------------------------- views
def _links(item_id: str) -> dict:
    return {"self": f"{API}/inspections/{item_id}", "image": f"{API}/inspections/{item_id}/image",
            "thumbnail": f"{API}/inspections/{item_id}/thumbnail"}


def summary_row(r: dict) -> dict:
    keep = ("seq", "decision_seq", "item_id", "item_ref", "created_utc", "capture_utc", "submitted_utc", "category_key",
            "source_type", "session_id", "filename", "frame_seq", "queue_ms", "outcome", "decision", "basis", "source", "reason", "route_state",
            "edge_score", "cloud_score", "cloud_status", "policy_id", "policy_status", "decided_utc", "latency_ms",
            "deadline_met", "actuator_command", "actuation_ok")
    out = {k: r.get(k) for k in keep}
    out["escalated"] = r.get("route_state") in ("uncertain", "no_edge_score") if r.get("route_state") else None
    out["links"] = _links(r["item_id"])
    return json_safe(out)


def inspection_view(ctx: AppContext, item_id: str) -> dict:
    it = ctx.db.item(item_id)
    if it is None:
        raise AppError(404, "not_found", "unknown inspection id")
    preds = []
    for r in it["records"]:
        rec = r["record"]
        p = {"role": r["role"], "request_id": r["request_id"], "status": r["status"], "score": r["score"],
             "late": r["late"], "model": {"name": rec["model"]["name"], "version": rec["model"]["version"],
                                         "checkpoint_sha256": rec["model"]["checkpoint_sha256"]},
             "model_status": (ctx.edge_models if r["role"] == "edge" else ctx.cloud_models)
             .get(it["category_key"], {}).get("status"),
             "threshold_set_id": r["threshold_set_id"], "device": rec.get("device"), "timing_ms": rec["timing_ms"],
             "timestamps": rec["timestamps"], "error": rec.get("error"), "stored_utc": r["stored_utc"],
             "heatmap": None, "transport_ms": None}
        if r.get("transport"):
            t = r["transport"]
            p["transport_ms"] = {"round_trip": t.get("round_trip_ms"), "service_handler": t.get("service_ms"),
                                 "network_and_http_overhead": t.get("overhead_ms"),
                                 "service_gpu_wait": (t.get("service_timing_ms") or {}).get("gpu_wait")}
        if r["heatmap_ref"] and ctx.store.ref_from_uri(r["heatmap_ref"]):
            from piad_ec.app.regions import for_prediction
            p["heatmap"] = {"url": f"{API}/inspections/{item_id}/heatmap/{r['request_id']}",
                            "overlay_url": f"{API}/inspections/{item_id}/heatmap/{r['request_id']}?overlay=true",
                            "shape": (rec.get("heatmap") or {}).get("shape"),
                            "regions": for_prediction(ctx.store, r["heatmap_ref"])}
        preds.append(p)
    d = it["decision"]
    view = {k: it.get(k) for k in ("item_id", "item_ref", "seq", "created_utc", "capture_utc", "submitted_utc",
                                    "category_key", "source_type", "session_id", "filename", "frame_seq",
                                    "deadline_ms", "image_sha256", "queue_ms")}
    view.update(decision=d, actuation=it["actuation"], predictions=preds,
                events=[{k: e[k] for k in ("utc", "kind", "detail")} for e in it["events"]],
                routing_explanation=routing_explanation(d), timeline=timeline(it), links=_links(item_id))
    return json_safe(view)


def heatmap_file(ctx: AppContext, item_id: str, request_id: str, overlay: bool):
    it = ctx.db.item(item_id)
    if it is None:
        raise AppError(404, "not_found", "unknown inspection id")
    r = next((x for x in it["records"] if x["request_id"] == request_id), None)
    ref = ctx.store.ref_from_uri(r["heatmap_ref"]) if r else None
    if ref is None:
        raise AppError(404, "no_heatmap", "no stored heatmap for this prediction")
    return ctx.store.render_heatmap(ref, it.get("image_ref"), overlay)


def image_file(ctx: AppContext, item_id: str, kind: str):
    it = ctx.db.item(item_id)
    if it is None:
        raise AppError(404, "not_found", "unknown inspection id")
    ref = it.get("image_ref" if kind == "image" else "thumb_ref")
    if not ref:
        raise AppError(404, "no_image", "no stored image for this inspection")
    p = ctx.store.resolve(ref)
    if not p.exists():
        raise AppError(410, "image_missing", "the stored image file is missing")
    return p


# ---------------------------------------------------------------------------------------------------- statistics
def _pct(v: list[float]) -> dict:
    a = np.asarray([x for x in v if x is not None], dtype=float)
    if a.size == 0:
        return {"n": 0, "p50": None, "p90": None, "p99": None, "max": None, "mean": None}
    return {"n": int(a.size), "p50": float(np.percentile(a, 50)), "p90": float(np.percentile(a, 90)),
            "p99": float(np.percentile(a, 99)), "max": float(a.max()), "mean": float(a.mean())}


def _outcome_counts(rows: list[dict]) -> dict:
    c = {o: 0 for o in OUTCOMES}
    for r in rows:
        c[r["outcome"]] += 1
    return c


def defect_rate(c: dict, min_n: int = 1) -> dict:
    n = c["ACCEPT"] + c["REJECT"]
    return {"value": (c["REJECT"] / n) if n >= min_n else None, "rejects": c["REJECT"], "model_decided": n,
            "insufficient_data": n < min_n,
            "definition": "REJECT / (ACCEPT + REJECT); REVIEW and SYSTEM_FAILURE are not model verdicts and are "
                          "excluded"}


def stats_overview(ctx: AppContext, **filters) -> dict:
    rows = ctx.db.outcome_rows(**filters)
    c = _outcome_counts(rows)
    edge_only = sum(r["route_state"] in ("confident_normal", "confident_anomaly") for r in rows)
    esc = [r for r in rows if r["route_state"] in ("uncertain", "no_edge_score")]
    s = ctx.db.stats()
    return json_safe({
        "filters": {k: v for k, v in filters.items() if v is not None},
        "inspections": ctx.db.count_items(**filters), "decided": len(rows),
        "undecided": s["undecided"] if not any(v is not None for v in filters.values()) else None,
        "outcomes": c, "defect_rate": defect_rate(c),
        "routing": {"edge_only": edge_only, "escalated": len(esc),
                    "escalated_decided_by_cloud": sum(r["source"] == "cloud" for r in esc),
                    "escalated_to_review": sum(r["outcome"] == "REVIEW" for r in esc),
                    "escalated_edge_fallback": sum(r["source"] == "edge_fallback" for r in esc),
                    "escalated_system_failure": sum(r["outcome"] == "SYSTEM_FAILURE" for r in esc)},
        "deadline_missed": sum(r["deadline_met"] == 0 for r in rows),
        "late_cloud_records": s["late_records"], "duplicate_submissions": s["duplicate_submissions"],
        "actuator_commands": s["actuator_commands"], "actuations_failed": s["actuations_failed"],
        "demo_policy_decisions": sum(r["policy_status"] == "demo" for r in rows)})


def stats_categories(ctx: AppContext, since: str | None = None) -> dict:
    rows = ctx.db.outcome_rows(since=since)
    out = []
    for ck in sorted({r["category_key"] for r in rows} | set(ctx.policies)):
        c = _outcome_counts([r for r in rows if r["category_key"] == ck])
        out.append({"category_key": ck, "inspectable": ctx.inspectable(ck), "outcomes": c, "total": sum(c.values()),
                    "defect_rate": defect_rate(c)})
    return {"categories": out}


def stats_latency(ctx: AppContext, **filters) -> dict:
    rows = ctx.db.outcome_rows(**filters)
    by_route = {"edge_only": [r["latency_ms"] for r in rows if r["route_state"] in ("confident_normal",
                                                                                     "confident_anomaly")],
                "escalated": [r["latency_ms"] for r in rows if r["route_state"] in ("uncertain", "no_edge_score")]}
    return json_safe({
        "kind": "measured",
        "note": "Wall-clock times recorded by the running system (ms). Decision latency is counted from the start "
                "of pipeline processing (image stored, inspection created) to the final decision; the deadline is "
                "counted from capture/receipt, and acquisition sessions report the queue wait and capture-to-decision "
                "time separately; inference times are each model's own total "
                "(decode, preprocess, forward, postprocess). Cloud call: HTTP round trip measured by the backend, "
                "service handler time reported by the service, overhead = round trip - handler time (network, HTTP, "
                "JSON). The cloud service currently runs on the same workstation (loopback, no real network).",
        "decision_latency_ms": {"all": _pct([r["latency_ms"] for r in rows]),
                                **{k: _pct(v) for k, v in by_route.items()}},
        "inference_ms": {"edge": _pct(ctx.db.inference_times("edge", **filters)),
                         "cloud": _pct(ctx.db.inference_times("cloud", **filters))},
        "cloud_call_ms": {k: _pct(v) for k, v in _cloud_call(ctx, **filters).items()}})


def _cloud_call(ctx: AppContext, **filters) -> dict:
    rows = ctx.db.transport_times("cloud", **filters)
    return {"round_trip": [r["round_trip_ms"] for r in rows], "service_handler": [r["service_ms"] for r in rows],
            "network_and_http_overhead": [r["round_trip_ms"] - r["service_ms"] for r in rows
                                          if r["service_ms"] is not None]}


def stats_failures(ctx: AppContext, limit: int = 20) -> dict:
    rows = [r for r in ctx.db.outcome_rows() if r["outcome"] == "SYSTEM_FAILURE"]
    reasons: dict[str, int] = {}
    for r in rows:
        k = r["reason"].split(":")[2] if r["reason"].count(":") >= 2 else r["reason"]
        reasons[k] = reasons.get(k, 0) + 1
    return json_safe({"system_failures": len(rows),
                      "by_reason": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
                      "error_events": ctx.db.event_counts(ERROR_EVENT_KINDS),
                      "recent_errors": ctx.db.events(kinds=ERROR_EVENT_KINDS, limit=limit)})


def stats_timeseries(ctx: AppContext, bucket: str = "minute", **filters) -> dict:
    n = {"minute": 16, "hour": 13, "day": 10}.get(bucket)
    if n is None:
        raise AppError(422, "invalid_bucket", "bucket must be minute, hour or day")
    series: dict[str, dict] = {}
    for r in ctx.db.outcome_rows(**filters):
        b = r["created_utc"][:n]
        e = series.setdefault(b, {"bucket": b, **{o: 0 for o in OUTCOMES}, "total": 0})
        e[r["outcome"]] += 1
        e["total"] += 1
    return {"bucket": bucket, "timezone": "UTC", "series": [series[k] for k in sorted(series)]}


# ---------------------------------------------------------------------------------------------------- health, models
def models_view(ctx: AppContext) -> dict:
    probe = ctx.cloud_probe()
    return json_safe({
        "edge": [{"category_key": ck, **{k: v for k, v in m.items()}} for ck, m in ctx.edge_models.items()],
        "cloud": {"service": ctx.cfg.cloud.name, "backend": ctx.cfg.cloud.backend,
                  "reachable": probe["reachable"], "status": probe["status"], "probe_latency_ms": probe["latency_ms"],
                  "error": probe["error"],
                  "models": [{"category_key": ck, **m} for ck, m in ctx.cloud_models.items()]},
        "routing": [{"category_key": ck, "policy_id": p.policy_id, "status": p.status,
                     "thresholds": p.thresholds(), "provenance": ctx.provenance[ck],
                     "label": "DEMO routing configuration - not a calibrated production policy"
                     if p.status == "demo" else "approved policy"} for ck, p in ctx.policies.items()]})


def readiness(ctx: AppContext) -> tuple[int, dict]:
    checks, hard_fail = {}, False
    try:
        ctx.db.check_writable()
        checks["database"] = {"ok": True, "schema_version": ctx.db.schema_version()}
    except Exception as e:  # noqa: BLE001
        checks["database"], hard_fail = {"ok": False, "error": f"{type(e).__name__}: {e}"}, True
    try:
        ctx.store.check_writable()
        checks["storage"] = {"ok": True}
    except Exception as e:  # noqa: BLE001
        checks["storage"], hard_fail = {"ok": False, "error": f"{type(e).__name__}: {e}"}, True
    edge = {ck: {"loaded": m["loaded"], "error": m["error"]} for ck, m in ctx.edge_models.items()}
    checks["edge_models"] = {"ok": all(v["loaded"] for v in edge.values()), "categories": edge}
    hard_fail |= not checks["edge_models"]["ok"]
    p = ctx.cloud_probe()
    checks["cloud_service"] = {"ok": p["reachable"] and p["status"] in ("ok", "mock (tests only)"),
                               "configured": p["configured"], "reachable": p["reachable"], "status": p["status"],
                               "error": p["error"],
                               "effect_if_unavailable": "uncertain items go to REVIEW (held for a human)"}
    status = "not_ready" if hard_fail else ("ready" if checks["cloud_service"]["ok"] else "degraded")
    return (503 if hard_fail else 200), json_safe({"status": status, "checks": checks, "utc": utc_now()})


def system_status(ctx: AppContext, version: dict) -> dict:
    s = ctx.db.stats()
    p = ctx.cloud_probe()
    cs = ctx.cloud_service_status()
    from piad_ec.app.gpu import snapshot as gpu_snapshot
    from piad_ec.app.machine import host_info
    return json_safe({
        "status": readiness(ctx)[1]["status"], "utc": utc_now(), "started_utc": ctx.started_utc,
        "host": host_info(),
        "uptime_s": time.monotonic() - ctx.started_monotonic, "version": version,
        "database": {"schema_version": ctx.db.schema_version(), "inspections": s["items"], "undecided": s["undecided"]},
        "pipeline": {"cloud_backlog": ctx.coordinator.cloud_backlog(),
                     "max_cloud_backlog": ctx.coordinator.max_cloud_backlog,
                     "deadline_ms": ctx.cfg.pipeline.deadline_ms, "cloud_timeout_ms": ctx.cfg.pipeline.cloud_timeout_ms},
        "edge": {ck: {"loaded": m["loaded"], "status": m["status"]} for ck, m in ctx.edge_models.items()},
        "cloud": {"service": ctx.cfg.cloud.name, "backend": ctx.cfg.cloud.backend, "reachable": p["reachable"],
                  "status": p["status"], "probe_latency_ms": p["latency_ms"], "error": p["error"],
                  "models_ready": len((p.get("detail") or {}).get("models") or []),
                  "service_status": cs},
        "gpu": {"backend_process": gpu_snapshot(),
                "cloud_service": (cs.get("gpu_memory") if cs.get("available") else
                                  {"available": False, "error": cs.get("error")})},
        "recovery": {"undecided_inspections_recovered_at_startup": len(ctx.recovered),
                     "rule": "finalised as SYSTEM_FAILURE; actuator record marked not issued"},
        "status_monitor": {"interval_s": ctx.cfg.cloud.status_poll_s,
                           "changes_seen": ctx.monitor.changes if ctx.monitor else None},
        "live_updates": {"subscribers": ctx.events.subscribers if ctx.events else 0,
                         "published": ctx.events.published if ctx.events else 0},
        "acquisition": ctx.acquisition.manager.overview() if ctx.acquisition is not None else None,
        "recent_errors": ctx.db.events(kinds=ERROR_EVENT_KINDS, limit=10)})
