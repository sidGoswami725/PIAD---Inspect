"""Prediction records (schema ``piad_ec.inference/1``): construction and validation without extra dependencies.

The JSON Schema file next to this module is the external contract; :func:`validate_record` enforces the same
rules (tested for consistency against the schema file)."""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import uuid
from pathlib import Path

SCHEMA_ID = "piad_ec.inference/1"
SCHEMA_PATH = Path(__file__).with_name("prediction_record.schema.json")
STATUSES = ("ok", "degraded", "timeout", "error", "rejected_input")
FAILED = ("timeout", "error", "rejected_input")
TIMING_KEYS = ("queue", "decode", "preprocess", "inference", "postprocess", "total")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class RecordError(ValueError):
    pass


def new_request_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text())


def validate_record(r: dict) -> dict:
    """Raise RecordError listing every violation; return the record unchanged if valid."""
    s = load_schema()
    p: list[str] = []
    missing = [k for k in s["required"] if k not in r]
    extra = [k for k in r if k not in s["properties"]]
    p += [f"missing field {k}" for k in missing] + [f"unknown field {k}" for k in extra]
    if missing:
        raise RecordError(p)
    if r["schema"] != SCHEMA_ID:
        p.append(f"schema must be {SCHEMA_ID}")
    if not isinstance(r["request_id"], str) or not _UUID4.match(r["request_id"]):
        p.append("request_id must be a UUID4 string")
    if not isinstance(r["image_id"], str) or not r["image_id"]:
        p.append("image_id must be a non-empty string")
    if r["role"] not in ("edge", "cloud"):
        p.append("role must be edge or cloud")
    m = r["model"]
    if not isinstance(m, dict) or set(m) != {"name", "version", "checkpoint_sha256", "config_sha256"}:
        p.append("model must have exactly name, version, checkpoint_sha256, config_sha256")
    else:
        for k in ("checkpoint_sha256", "config_sha256"):
            if not isinstance(m[k], str) or not _HEX64.match(m[k]):
                p.append(f"model.{k} must be a lowercase SHA-256 hex digest")
        if not m["version"]:
            p.append("model.version must be non-empty")
    if r["score_direction"] != "higher_is_anomalous":
        p.append("score_direction must be higher_is_anomalous")
    if r["status"] not in STATUSES:
        p.append(f"status must be one of {STATUSES}")
    sc = r["score"]
    if sc is not None and (isinstance(sc, bool) or not isinstance(sc, (int, float)) or not math.isfinite(sc)):
        p.append("score must be a finite number or null")
    hm = r["heatmap"]
    if hm is not None:
        if not isinstance(hm, dict) or set(hm) != {"uri", "shape", "dtype", "encoding", "sha256"}:
            p.append("heatmap must be a reference {uri, shape, dtype, encoding, sha256} (never embedded data)")
        else:
            if not re.match(r"^[a-z][a-z0-9+.-]*://", str(hm["uri"])):
                p.append("heatmap.uri must be a URI")
            if not (isinstance(hm["shape"], list) and len(hm["shape"]) == 2 and all(isinstance(x, int) and x >= 1 for x in hm["shape"])):
                p.append("heatmap.shape must be [h, w]")
            if hm["dtype"] not in ("float16", "float32") or hm["encoding"] != "npy" or not _HEX64.match(str(hm["sha256"])):
                p.append("heatmap dtype/encoding/sha256 invalid")
    t = r["timing_ms"]
    if not isinstance(t, dict) or set(t) != set(TIMING_KEYS):
        p.append(f"timing_ms must have exactly {TIMING_KEYS}")
    else:
        for k, v in t.items():
            if v is not None and (not isinstance(v, (int, float)) or v < 0 or not math.isfinite(v)):
                p.append(f"timing_ms.{k} must be a non-negative number or null")
    ts = r["timestamps"]
    if not isinstance(ts, dict) or set(ts) != {"capture_utc", "received_utc", "completed_utc"}:
        p.append("timestamps must have capture_utc, received_utc, completed_utc")
    err = r["error"]
    if err is not None and (not isinstance(err, dict) or set(err) != {"code", "message", "retryable"}
                            or not isinstance(err.get("retryable"), bool)):
        p.append("error must be {code, message, retryable} or null")
    # conditional rules (schema allOf)
    if r["status"] in ("ok", "degraded") and sc is None:
        p.append(f"status {r['status']} requires a score")
    if r["status"] in FAILED and (sc is not None or hm is not None or err is None):
        p.append(f"status {r['status']} requires score = null, heatmap = null and an error object")
    if r["status"] == "ok" and err is not None:
        p.append("status ok must not carry an error")
    if p:
        raise RecordError(p)
    return r


def make_record(*, image_id: str, role: str, model: dict, category_key: str, device: str, received_utc: str,
                status: str, score: float | None = None, heatmap: dict | None = None, timing_ms: dict | None = None,
                threshold_set_id: str | None = None, capture_utc: str | None = None, error: dict | None = None,
                request_id: str | None = None) -> dict:
    r = {"schema": SCHEMA_ID, "request_id": request_id or new_request_id(), "image_id": image_id, "role": role,
         "model": model, "category_key": category_key, "score": score, "score_direction": "higher_is_anomalous",
         "threshold_set_id": threshold_set_id, "heatmap": heatmap,
         "timing_ms": {k: (timing_ms or {}).get(k) for k in TIMING_KEYS},
         "timestamps": {"capture_utc": capture_utc, "received_utc": received_utc, "completed_utc": utc_now()},
         "device": device, "status": status, "error": error}
    return validate_record(r)
