"""Presenter sequence for the main demonstration video (Phase 6.8): ``scripts/demo.sh present [INSTANCE]``.

Drives the deterministic PRE-RECORDED image demonstration on a running stack, one step at a time (Enter to continue):
  A  Parts line: data/demo/parts-line-v1 (36 copies of Sim/CL/Parts test images: 12 confident normal, 12 uncertain,
     12 confident anomaly by their stored edge scores) - edge decisions, natural escalation to PatchCore;
  B  optional (--filter): Real/IL/11Filter test/good images, labelled EXPERIMENTAL - the known lighting limitation;
  C  genuine cloud outage: the cloud service process is stopped, the Parts line runs again (uncertain -> REVIEW),
     then the cloud service is restarted.
Model results are whatever the real models produce; nothing is injected or altered. Actuator commands are simulated.
The same sequence (``auto`` pauses) is used by scripts/36_demo_repeatability.py to show that two runs are identical.
"""
from __future__ import annotations

import time

from piad_ec.ops.core import OpsError, cloud_start, cloud_stop, http_json
from piad_ec.tools.systest import Api

PARTS, FILTER = "Sim/CL/Parts", "Real/IL/11Filter"


def _records(api: Api, sid: str) -> list[dict]:
    out = []
    for it in sorted(api.items(session_id=sid), key=lambda x: x["frame_seq"]):
        d = api.get(f"/inspections/{it['item_id']}")
        dec = d["decision"]
        out.append({"item_id": d["item_id"], "file": d["filename"], "category": d["category_key"], "outcome": dec["outcome"],
                    "decided_by": dec["source"], "route_state": dec["route_state"], "edge_score": dec["edge_score"],
                    "cloud_score": dec["cloud_score"], "cloud_status": dec["cloud_status"], "command": d["actuation"]["command"]})
    return out


def _session(api: Api, category: str, root: str, path: str, interval_ms: int, limit: int | None = None) -> dict:
    sid = api.start_folder(category, root, path, interval_ms=interval_ms)
    if limit:
        while True:
            v = api.get(f"/sessions/{sid}")
            if v["counters"]["processed"] >= limit or v["state"] not in ("created", "running"):
                break
            time.sleep(0.1)
        if v["state"] in ("created", "running"):
            api.post(f"/sessions/{sid}/stop")
    v = api.wait_session(sid, 1800)
    return {"session_id": sid, "state": v["state"], "counters": v["counters"]}


def run_sequence(instance: str, app_port: int, *, pause, say=print, interval_ms: int = 1500, outage_interval_ms: int = 800,
                 with_filter: bool = False, filter_items: int = 8, restart_cloud: bool = True) -> dict:
    """``pause(step_title)`` is called before each step (``input`` for a presenter, a no-op for automated runs)."""
    base = f"http://127.0.0.1:{app_port}"
    try:
        s, rd = http_json(f"{base}/api/v1/health/ready")
    except OSError:                                       # nothing listening (URLError is an OSError)
        rd = None
    if not rd or rd.get("status") != "ready":
        raise OpsError("the stack is not ready (backend and cloud must be up)", f"scripts/demo.sh up {instance}")
    api = Api(base)
    if (api.get("/sessions/current") or {}).get("session"):
        raise OpsError("a session is already running", "stop it on the Live page first")
    link = lambda iid: f"{base}/app/#/inspection/{iid}"  # noqa: E731
    out = {"segments": {}}

    pause("A. Parts line: pre-recorded normal and defective Parts images (real EfficientAD + PatchCore)")
    say("   Show: Live page. Images arrive one by one; edge score, heatmap and decision appear for each.")
    a = _session(api, PARTS, "demo", "parts-line-v1", interval_ms)
    ra = _records(api, a["session_id"])
    out["segments"]["A_parts_line"] = {**a, "records": ra}
    ex = {"edge ACCEPT": next((r for r in ra if r["decided_by"] == "edge" and r["outcome"] == "ACCEPT"), None),
          "edge REJECT": next((r for r in ra if r["decided_by"] == "edge" and r["outcome"] == "REJECT"), None),
          "escalated to PatchCore": next((r for r in ra if r["route_state"] == "uncertain"), None)}
    say(f"   Done: {a['counters']['processed']} inspections, outcomes {a['counters']['outcomes']}, "
        f"{sum(r['route_state'] == 'uncertain' for r in ra)} escalated to PatchCore.")
    for k, r in ex.items():
        if r:
            say(f"   Detail ({k}, {r['file']}): {link(r['item_id'])}")

    if with_filter:
        pause("B. EXPERIMENTAL: Filter lighting sensitivity (known limitation; no correction applied)")
        say("   Show: Live page. These are the dataset's Filter test/good images; the edge pilot reacts to their lighting.")
        b = _session(api, FILTER, "piad", "Real/IL/11Filter/test/good", 500, limit=filter_items)
        rb = _records(api, b["session_id"])
        out["segments"]["B_filter_experimental"] = {**b, "records": rb}
        say(f"   Done: {len(rb)} Filter inspections, outcomes {b['counters']['outcomes']} (EXPERIMENTAL; known limitation).")
        if rb:
            say(f"   Detail: {link(rb[0]['item_id'])}")

    pause("C. Genuine cloud outage: the cloud service process is stopped now")
    r = cloud_stop(instance)
    say(f"   Cloud service stopped ({r['stop_s']} s). Show: status bar 'cloud: unreachable' and the degraded banner.")
    time.sleep(3)
    c = _session(api, PARTS, "demo", "parts-line-v1", outage_interval_ms)
    rc = _records(api, c["session_id"])
    out["segments"]["C_cloud_outage"] = {**c, "records": rc}
    rev = [x for x in rc if x["outcome"] == "REVIEW"]
    say(f"   Done: outcomes {c['counters']['outcomes']}; {len(rev)} uncertain images held for REVIEW (not defects).")
    if rev:
        say(f"   Detail (REVIEW): {link(rev[0]['item_id'])}")
        say(f"   History filtered to REVIEW: {base}/app/#/history?outcome=REVIEW")
    if restart_cloud:
        pause("D. Restart the cloud service (about 40 s) while showing history, overview, exports and the assistant")
        r = cloud_start(instance)
        say(f"   Cloud service ready again after {r['startup_s']} s; the status bar returns to 'cloud: reachable'.")
    say(f"   Overview: {base}/app/#/overview    History: {base}/app/#/history    Assistant: {base}/app/#/assistant")
    out["examples"] = {k: (v["item_id"] if v else None) for k, v in ex.items()}
    return out
