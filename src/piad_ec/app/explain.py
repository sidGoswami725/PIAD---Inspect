"""Plain-language routing explanation and processing timeline of one inspection, from its stored trace only."""
from __future__ import annotations


def _f(x) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, str):
        return x
    return f"{x:.4g}"


def routing_explanation(d: dict | None) -> str:
    """One paragraph built only from the stored decision row (no model call, nothing inferred)."""
    if d is None:
        return "No final decision has been recorded for this inspection."
    t, rs = d.get("thresholds") or {}, d["route_state"]
    lo, hi, ct = t.get("normal_at_or_below"), t.get("anomaly_above"), t.get("cloud_tau")
    pol = f"Routing policy {d['policy_id']} ({d['policy_status']})."
    if rs == "confident_normal":
        s = (f"Edge score {_f(d['edge_score'])} is at or below the confident-normal threshold {_f(lo)}, so the item "
             "was accepted at the edge without a cloud call.")
    elif rs == "confident_anomaly":
        s = (f"Edge score {_f(d['edge_score'])} is above the confident-anomaly threshold {_f(hi)}, so the item was "
             "rejected at the edge without a cloud call.")
    else:
        if rs == "uncertain":
            s = (f"Edge score {_f(d['edge_score'])} lies between {_f(lo)} and {_f(hi)} (uncertain), so the item was "
                 "escalated to the cloud model.")
        elif d["edge_status"] == "not_configured":
            s = "This product category has no edge model, so the item was inspected by the cloud model (PatchCore) only."
        else:
            s = f"The edge model gave no valid score (status {d['edge_status']}), so the item was sent to the cloud."
        if d["source"] == "cloud":
            rel = "above" if d["cloud_decision"] == "reject" else "at or below"
            s += (f" Cloud score {_f(d['cloud_score'])} is {rel} the cloud threshold {_f(ct)}, so the cloud verdict "
                  f"{d['cloud_decision'].upper()} is final.")
        elif d["outcome"] == "REVIEW":
            s += (f" No valid cloud verdict was available (cloud status: {d['cloud_status']}), so the item is held "
                  "for human review instead of being accepted or rejected automatically.")
        elif d["source"] == "edge_fallback":
            s += (f" No valid cloud verdict was available (cloud status: {d['cloud_status']}); the configured edge "
                  f"fallback threshold {_f(t.get('fallback_tau'))} gave {d['decision'].upper()}.")
    if d["outcome"] == "SYSTEM_FAILURE":
        if d["edge_status"] == "not_configured":
            s = (f"This category is inspected by the cloud model only, and no valid cloud score was available (status "
                 f"{d['cloud_status']}). This is a system failure, not a product verdict; the item was put on a safe "
                 "hold.")
        else:
            s = (f"No valid score was available from the edge (status {d['edge_status']}) or the cloud (status "
                 f"{d['cloud_status']}). This is a system failure, not a product verdict; the item was put on a safe "
                 "hold.")
    if d.get("deadline_met") is False:
        s += " The decision was final after the item's deadline."
    return f"{s} {pol}"


def _detail_text(d) -> str | None:
    """Event details are stored as objects; the timeline shows them as short text (Phase 6.7: was '[object Object]')."""
    if d is None or isinstance(d, str):
        return d
    if isinstance(d, dict):
        return "; ".join(f"{k}: {_f(v) if isinstance(v, float) else v}" for k, v in d.items() if v is not None)[:300]
    return str(d)[:300]


def timeline(item: dict) -> list[dict]:
    """Chronological processing steps from stored timestamps (UTC ISO strings sort correctly)."""
    ev = []
    if item.get("capture_utc"):
        ev.append({"utc": item["capture_utc"], "step": "captured", "detail": item.get("source_type")})
    if item.get("submitted_utc"):
        ev.append({"utc": item["submitted_utc"], "step": "submitted", "detail": item.get("filename")})
    ev.append({"utc": item["created_utc"], "step": "inspection_created", "detail": item["item_id"]})
    for r in item.get("records", []):
        ts = r["record"].get("timestamps") or {}
        tag = f"{r['role']}{' (late)' if r['late'] else ''}"
        if ts.get("received_utc"):
            ev.append({"utc": ts["received_utc"], "step": f"{r['role']}_inference_started", "detail": tag})
        if ts.get("completed_utc"):
            ev.append({"utc": ts["completed_utc"], "step": f"{r['role']}_inference_completed",
                       "detail": f"{tag}: status {r['status']}, score {_f(r['score'])}"})
    d = item.get("decision")
    if d:
        ev.append({"utc": d["decided_utc"], "step": "decision_final",
                   "detail": f"{d['outcome']} ({d['source']}; {d['reason']})"})
    a = item.get("actuation")
    if a:
        ev.append({"utc": a["issued_utc"], "step": "actuator_command",
                   "detail": f"{a['command']} ({'simulated' if a['simulated'] else 'physical'}; "
                             f"{'ok' if a['ok'] else 'failed'})"})
    for e in item.get("events", []):
        ev.append({"utc": e["utc"], "step": f"event:{e['kind']}", "detail": _detail_text(e["detail"])})
    return sorted(ev, key=lambda x: x["utc"])
