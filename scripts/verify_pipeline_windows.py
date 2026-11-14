#!/usr/bin/env python
"""End-to-end verification of the complete inspection pipeline with the REAL models on this PC (Windows CPU deployment).
Nothing is mocked; one injected fault is labelled as such (a delaying proxy for the PatchCore timeout case).

    .venv\\Scripts\\python.exe scripts\\verify_pipeline_windows.py [--app-config configs/app/windows_cpu_demo.yaml]
    (or: powershell -ExecutionPolicy Bypass -File scripts\\test_windows.ps1 -Pipeline)

The application must be STOPPED before (this script starts and stops it, on its own instance names). About 25 minutes.
  1  start (operator tool ``up``) with the given configuration; start-up times
  2  dashboard-like load during the run: a live-update stream + the Live page's polling
  3  the presenter sequence (``present``): Parts line (36 images, 3000 ms interval), a GENUINE cloud outage (the PatchCore
     service process is stopped; the line runs again), the cloud service restarted
  4  single-image uploads: PNG, JPEG, a 4032x3024 phone-size JPEG, a Filter JPEG, a broken file
  5  history filters, analytics, CSV exports, the offline assistant, dashboard page and static files
  6  PatchCore timeout with the real service: a second backend reaches it through a proxy that delays every inference
     by 3.5 s (INJECTED delay; the 2500 ms wait expires) -> REVIEW; the late PatchCore result is stored as late only
  7  graceful stop (``down``), database invariants (one decision + one simulated actuation per inspection, late results
     never applied, SQLite integrity)
  8  restart and crash recovery: start again, kill the backend process tree during a folder session, stop, start again:
     undecided inspections become SYSTEM_FAILURE, the session ``interrupted``; invariants again
Memory (working set / private bytes of the interpreter processes) and CPU are sampled every second. Every inspection's
full record is saved. Report: data/app/_verification/pipeline-<time>.json (+ .records.json).
"""
from __future__ import annotations

import argparse
import ctypes
import io
import json
import statistics
import sys
import threading
import time
import urllib.request
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from piad_ec import PROJECT_ROOT
from piad_ec.app.config import load_config
from piad_ec.config import dataset_root, load_yaml
from piad_ec.ops import core as ops
from piad_ec.ops.present import run_sequence
from piad_ec.tools.faultproxy import FaultProxy
from piad_ec.tools.stack import http
from piad_ec.tools.systest import Api, all_ok, invariants

PARTS, FILTER = "Sim/CL/Parts", "Real/IL/11Filter"
LOG = []


def say(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    LOG.append(line)
    print(line, flush=True)


# ---------------------------------------------------------------------------------------------------- Windows sampling
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE


class PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("c", ctypes.c_size_t),
                ("d", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


class PE32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_char * 260)]


_gpmi = ctypes.WinDLL("psapi").GetProcessMemoryInfo
_gpmi.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]


def tree(pid: int) -> list[int]:
    """pid and its descendants (the venv launcher runs the interpreter as a child)."""
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    e = PE32()
    e.dwSize = ctypes.sizeof(PE32)
    parent = {}
    ok = k32.Process32First(snap, ctypes.byref(e))
    while ok:
        parent[e.th32ProcessID] = e.th32ParentProcessID
        ok = k32.Process32Next(snap, ctypes.byref(e))
    k32.CloseHandle(snap)
    out, frontier = [pid], [pid]
    while frontier:
        frontier = [c for c, p in parent.items() if p in frontier and c not in out]
        out += frontier
    return out


def proc_mem(pid: int) -> dict | None:
    h = k32.OpenProcess(0x1000 | 0x0010, False, pid)
    if not h:
        return None
    try:
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        if not _gpmi(h, ctypes.byref(c), c.cb):
            return None
        ct, et, kt, ut = (wintypes.FILETIME() for _ in range(4))
        k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut))
        cpu = ((kt.dwHighDateTime << 32 | kt.dwLowDateTime) + (ut.dwHighDateTime << 32 | ut.dwLowDateTime)) / 1e7
        return {"ws_mb": c.WorkingSetSize / 2**20, "peak_ws_mb": c.PeakWorkingSetSize / 2**20,
                "private_mb": c.PagefileUsage / 2**20, "peak_private_mb": c.PeakPagefileUsage / 2**20, "cpu_s": cpu}
    finally:
        k32.CloseHandle(h)


def tree_mem(pid: int | None) -> dict:
    if not pid:
        return {}
    ms = [m for m in (proc_mem(p) for p in tree(pid)) if m]
    return {k: sum(m[k] for m in ms) for k in ("ws_mb", "peak_ws_mb", "private_mb", "peak_private_mb", "cpu_s")} if ms else {}


def system_times() -> tuple[int, int]:
    idle, kern, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
    f = lambda t: t.dwHighDateTime << 32 | t.dwLowDateTime  # noqa: E731
    return f(idle), f(kern) + f(user)


class Sampler(threading.Thread):
    """Every second: memory of the backend / cloud process trees, system CPU %, available RAM."""

    def __init__(self, instance: str):
        super().__init__(daemon=True)
        self.instance, self.samples, self.stop_ev, self.phase = instance, [], threading.Event(), "start"

    def run(self):
        last = system_times()
        while not self.stop_ev.wait(1.0):
            st = json.loads(ops.pidfile(self.instance).read_text()) if ops.pidfile(self.instance).exists() else {}
            now = system_times()
            busy = 1 - (now[0] - last[0]) / max(now[1] - last[1], 1)
            last = now
            self.samples.append({"t": time.time(), "phase": self.phase, "cpu_pct": round(100 * busy, 1),
                                 "avail_gb": round(ops._memory_available_gb() or 0, 2),
                                 "backend": tree_mem(st.get("backend_pid")), "cloud": tree_mem(st.get("cloud_pid"))})

    def summary(self) -> dict:
        s = self.samples
        if not s:
            return {}
        out = {"n": len(s), "cpu_pct_mean": round(statistics.mean(x["cpu_pct"] for x in s), 1),
               "cpu_pct_max": max(x["cpu_pct"] for x in s), "avail_gb_min": min(x["avail_gb"] for x in s)}
        for role in ("backend", "cloud"):
            v = [x[role] for x in s if x[role]]
            if v:
                out[role] = {"ws_mb_max": round(max(x["ws_mb"] for x in v)), "private_mb_max": round(max(x["private_mb"] for x in v)),
                             "peak_ws_mb": round(max(x["peak_ws_mb"] for x in v)), "peak_private_mb": round(max(x["peak_private_mb"] for x in v))}
        both = [x["backend"].get("private_mb", 0) + x["cloud"].get("private_mb", 0) for x in s]
        out["stack_private_mb_max"] = round(max(both))
        out["stack_ws_mb_max"] = round(max(x["backend"].get("ws_mb", 0) + x["cloud"].get("ws_mb", 0) for x in s))
        by_phase = {}
        for x in s:
            by_phase.setdefault(x["phase"], []).append(x["cpu_pct"])
        out["cpu_pct_by_phase"] = {k: {"mean": round(statistics.mean(v), 1), "max": max(v)} for k, v in by_phase.items()}
        return out


class DashboardLoad(threading.Thread):
    """What an open dashboard does: one live-update stream (SSE) and the Live page's periodic requests."""

    def __init__(self, base: str):
        super().__init__(daemon=True)
        self.base, self.stop_ev, self.requests, self.errors, self.events = base, threading.Event(), 0, 0, 0
        threading.Thread(target=self._sse, daemon=True).start()

    def _sse(self):
        while not self.stop_ev.is_set():
            try:
                with urllib.request.urlopen(f"{self.base}/api/v1/events", timeout=30) as r:
                    for line in r:
                        if self.stop_ev.is_set():
                            return
                        if line.startswith(b"event:") or line.startswith(b"data:"):
                            self.events += 1
            except Exception:  # noqa: BLE001 - backend restarts during the run
                time.sleep(1)

    def run(self):
        api = Api(self.base)
        while not self.stop_ev.wait(2.0):
            for path in ("/system/status", "/acquisition/status", "/sessions/current", "/inspections?limit=12",
                         "/stats/overview"):
                try:
                    api.get(path, timeout=10)
                    self.requests += 1
                except Exception:  # noqa: BLE001
                    self.errors += 1
            try:                                                   # the Live page loads the newest image and heatmap
                it = api.get("/inspections?limit=1", timeout=10)["items"]
                if it:
                    d = api.get(f"/inspections/{it[0]['item_id']}", timeout=10)
                    for u in [d["links"]["image"]] + [p["heatmap"]["url"] for p in d["predictions"] if p.get("heatmap")]:
                        with urllib.request.urlopen(self.base + u, timeout=10) as r:   # binary (PNG / JPEG)
                            r.read()
                        self.requests += 1
            except Exception:  # noqa: BLE001
                self.errors += 1


# ---------------------------------------------------------------------------------------------------- helpers
def detail(api: Api, item_id: str) -> dict:
    return api.get(f"/inspections/{item_id}")


def summarize(records: list[dict]) -> dict:
    """Counts and latencies from stored inspection records."""
    dec = [r["decision"] for r in records]
    lat = lambda xs: ({"n": len(xs), "median_ms": round(statistics.median(xs)), "p95_ms": round(sorted(xs)[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]),  # noqa: E731
                       "max_ms": round(max(xs))} if xs else {"n": 0})
    c2d = lambda f: [d["deadline_ms"] - d["time_left_ms"] for d in dec if f(d) and d.get("time_left_ms") is not None]  # noqa: E731
    model_ms = {"edge": [], "cloud": [], "cloud_http_round_trip": []}
    for r in records:
        for p in r["predictions"]:
            t = (p.get("timing_ms") or {}).get("model_total") or (p.get("timing_ms") or {}).get("total")
            if t and not p.get("late"):
                model_ms[p["role"]].append(t)
            rt = (p.get("transport_ms") or {}).get("round_trip")
            if rt and not p.get("late"):
                model_ms["cloud_http_round_trip"].append(rt)
    out = {"inspections": len(dec),
           "outcomes": {o: sum(d["outcome"] == o for d in dec) for o in ("ACCEPT", "REJECT", "REVIEW", "SYSTEM_FAILURE")},
           "escalated": sum(d["route_state"] in ("uncertain", "no_edge_score") for d in dec),
           "decided_by_patchcore": sum(d["source"] == "cloud" for d in dec),
           "cloud_status": {}, "deadline_ms": sorted({d["deadline_ms"] for d in dec}),
           "deadline_met": sum(bool(d.get("deadline_met")) for d in dec),
           "late_cloud_records": sum(p.get("late", False) for r in records for p in r["predictions"]),
           "capture_to_decision_edge_only": lat(c2d(lambda d: d["route_state"] not in ("uncertain", "no_edge_score"))),
           "capture_to_decision_escalated": lat(c2d(lambda d: d["route_state"] in ("uncertain", "no_edge_score"))),
           "model_ms": {k: lat(v) for k, v in model_ms.items()}}
    for d in dec:
        out["cloud_status"][d["cloud_status"]] = out["cloud_status"].get(d["cloud_status"], 0) + 1
    return out


def jpeg(src: Path, size: tuple[int, int] | None = None) -> bytes:
    with Image.open(src) as im:
        im = im.convert("RGB")
        if size:
            im = im.resize(size, Image.BILINEAR)
        b = io.BytesIO()
        im.save(b, "JPEG", quality=92)
        return b.getvalue()


# ---------------------------------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--app-config", default="configs/app/windows_cpu_demo.yaml")
    ap.add_argument("--interval-ms", type=int, default=3000)
    ap.add_argument("--instance", default=None)
    ap.add_argument("--skip-recovery", action="store_true")
    a = ap.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    inst = a.instance or f"winverify-{stamp.lower()}"
    rep = {"app_config": a.app_config, "instance": inst, "interval_ms": a.interval_ms, "checks": {}, "phases": {}}
    records_all = {}
    ok_all = True

    def check(name, ok, detail_=None):
        nonlocal ok_all
        ok_all &= bool(ok)
        rep["checks"][name] = {"ok": bool(ok), "detail": detail_}
        say(f"[{'OK  ' if ok else 'FAIL'}] {name}" + (f": {json.dumps(detail_, default=str)[:400]}" if detail_ is not None else ""))

    for port in (8000, 8001, 8010):
        if not ops.port_free(port):
            say(f"ERROR: port {port} is in use - stop the application first (scripts\\stop_windows.ps1)")
            return 2

    # 1 start
    sampler = Sampler(inst)
    sampler.start()
    t0 = time.monotonic()
    st = ops.up(inst, app_config=a.app_config)
    rep["phases"]["startup"] = {"startup_s": st["startup_s"], "wall_s": round(time.monotonic() - t0, 1),
                                "summary": st["summary"], "memory_after_start": {"backend": tree_mem(st["backend_pid"]),
                                                                                 "cloud": tree_mem(st["cloud_pid"])}}
    say(f"started: {st['startup_s']}; {st['summary'].get('timing')}")
    base = f"http://127.0.0.1:{st['app_port']}"
    api = Api(base)
    sysst = api.get("/system/status")
    want = load_config(a.app_config, env={}).pipeline
    check("active timing = the configuration's", (sysst["pipeline"]["deadline_ms"], sysst["pipeline"]["cloud_timeout_ms"])
          == (want.deadline_ms, want.cloud_timeout_ms), sysst["pipeline"])
    s, cloud_ready = http("GET", "http://127.0.0.1:8001/v1/health/ready")
    s2, models = http("GET", "http://127.0.0.1:8001/v1/models")
    sc = [m["self_check"] for m in (models or {}).get("models", [])] if isinstance(models, dict) else []
    check("cloud service: 30/30 categories ready, all self-checks passed", s == 200 and len(sc) == 30 and all(x.get("status") == "ok" for x in sc),
          {"ready_status": s, "categories": len(sc), "self_check_max_rel_diff": max((x.get("rel_diff", 0) for x in sc), default=None),
           "tolerance": sorted({x.get("tolerance") for x in sc})})
    rep["phases"]["self_check"] = sc

    # 2 + 3 presenter sequence under dashboard load
    load = DashboardLoad(base)
    load.start()
    sampler.phase = "present"
    t = time.monotonic()
    seq = run_sequence(inst, st["app_port"], pause=lambda title: say(f"STEP {title}"), say=say,
                       interval_ms=a.interval_ms, outage_interval_ms=a.interval_ms)
    rep["phases"]["present_s"] = round(time.monotonic() - t, 1)
    sampler.phase = "after"
    for seg, v in seq["segments"].items():
        recs = [detail(api, r["item_id"]) for r in v["records"]]
        records_all[seg] = recs
        rep["phases"][seg] = {"session": {"state": v["state"], "counters": v["counters"]}, **summarize(recs)}
        say(f"{seg}: {json.dumps(rep['phases'][seg], default=str)[:700]}")
    A, C = rep["phases"]["A_parts_line"], rep["phases"]["C_cloud_outage"]
    check("A: uncertain images escalated to PatchCore and decided by its actual result",
          A["escalated"] > 0 and A["decided_by_patchcore"] > 0 and all(
              d["decision"]["source"] == "cloud" and d["decision"]["cloud_score"] is not None
              for d in records_all["A_parts_line"] if d["decision"]["route_state"] == "uncertain" and d["decision"]["cloud_status"] == "ok"),
          {k: A[k] for k in ("inspections", "outcomes", "escalated", "decided_by_patchcore", "cloud_status")})
    pc_ok = []
    for d in records_all["A_parts_line"]:
        dd = d["decision"]
        if dd["source"] == "cloud":
            tau = dd["thresholds"]["cloud_tau"]
            pc_ok.append((dd["outcome"] == "REJECT") == (dd["cloud_score"] > tau))
    check("A: every PatchCore decision follows its score and the unchanged cloud threshold", pc_ok and all(pc_ok), {"n": len(pc_ok)})
    check("C: genuine cloud outage - every uncertain image REVIEW, none decided by the cloud",
          C["decided_by_patchcore"] == 0 and C["outcomes"]["REVIEW"] == C["escalated"] and C["escalated"] > 0,
          {k: C[k] for k in ("outcomes", "escalated", "cloud_status")})
    _, cr = http("GET", "http://127.0.0.1:8001/v1/health/ready")
    check("D: cloud service restarted and ready", bool(cr) and cr.get("status") == "ready", cr and {"status": cr.get("status")})

    # 4 uploads
    sampler.phase = "uploads"
    demo = PROJECT_ROOT / "data" / "demo" / "parts-line-v1"
    root = dataset_root(load_yaml("configs/dataset/piad.yaml"))
    filt = sorted((root / "Real/IL/11Filter/test/Stains1").glob("*.jpg"))[0]
    ups = [("png_uncertain", (demo / "parts_line_002.png").read_bytes(), PARTS, "parts_line_002.png", "image/png"),
           ("jpeg", jpeg(demo / "parts_line_002.png"), PARTS, "parts_line_002.jpg", "image/jpeg"),
           ("phone_size_jpeg_4032x3024", jpeg(demo / "parts_line_003.png", (4032, 3024)), PARTS, "phone_photo.jpg", "image/jpeg"),
           ("filter_jpeg", filt.read_bytes(), FILTER, filt.name, "image/jpeg")]
    up_res = {}
    for name, data, cat, fn, ctype in ups:
        tt = time.monotonic()
        s, b = api.upload(data, cat, fn, ctype=ctype)
        wall = (time.monotonic() - tt) * 1e3
        v = (b or {}).get("inspection") or {}
        d = v.get("decision") or {}
        up_res[name] = {"http": s, "bytes": len(data), "outcome": d.get("outcome"), "source": d.get("source"),
                        "route_state": d.get("route_state"), "edge_score": d.get("edge_score"), "cloud_score": d.get("cloud_score"),
                        "cloud_status": d.get("cloud_status"), "heatmaps": sum(1 for p in v.get("predictions", []) if p.get("heatmap")),
                        "command": (v.get("actuation") or {}).get("command"), "http_wall_ms": round(wall)}
        if v.get("item_id"):
            records_all.setdefault("uploads", []).append(detail(api, v["item_id"]))
    s, b = api.upload(b"\x89PNG\r\n\x1a\nbroken", PARTS, "broken.png")
    up_res["broken_png"] = {"http": s, "code": ((b or {}).get("error") or {}).get("code") if isinstance(b, dict) else None}
    rep["phases"]["uploads"] = up_res
    say(f"uploads: {json.dumps(up_res)[:900]}")
    check("uploads: PNG, JPEG, phone-size JPEG and Filter JPEG inspected with heatmaps; broken file refused",
          all(up_res[k]["http"] == 201 and up_res[k]["outcome"] and up_res[k]["heatmaps"] >= 1 for k in
              ("png_uncertain", "jpeg", "phone_size_jpeg_4032x3024", "filter_jpeg")) and up_res["broken_png"]["http"] == 415,
          {k: (v.get("outcome"), v.get("source")) for k, v in up_res.items()})

    # 5 history, analytics, exports, assistant, dashboard
    h_up = api.get("/inspections?source_type=api_upload&limit=50")
    h_rev = api.get("/inspections?outcome=REVIEW&limit=500")
    h_esc = api.get("/inspections?escalated=true&limit=500")
    ov = api.get("/stats/overview")
    an = api.get("/analytics")
    with urllib.request.urlopen(base + "/api/v1/exports/inspections.csv", timeout=60) as r:
        csv_rows = [ln for ln in r.read().decode("utf-8").splitlines() if ln and not ln.startswith("#")]
    with urllib.request.urlopen(base + "/api/v1/exports/analytics.csv", timeout=60) as r:
        an_csv = r.read().decode("utf-8")
    total = api.get("/inspections?limit=1")["total"]
    check("history: filters by source / outcome / escalation", h_up["total"] == 4 and h_rev["total"] >= C["outcomes"]["REVIEW"]
          and h_esc["total"] >= A["escalated"] + C["escalated"],
          {"uploads": h_up["total"], "review": h_rev["total"], "escalated": h_esc["total"], "all": total})
    check("analytics and CSV exports", bool(ov) and bool(an) and len(csv_rows) - 1 == total and "#" in an_csv,
          {"csv_rows": len(csv_rows) - 1, "inspections": total, "analytics_csv_bytes": len(an_csv)})
    s, ans = api.post("/assistant/query", {"question": "How many inspections were performed today?"})
    s2, ans2 = api.post("/assistant/query", {"question": "How many inspections were held for review?"})
    a1, a2 = (ans or {}).get("answer") or {}, (ans2 or {}).get("answer") or {}
    check("offline assistant answers from the stored records", s == 200 and s2 == 200 and a1.get("mode") == "offline"
          and f"{total} inspections" in a1.get("text", ""),
          {"q1": a1.get("text", "")[:300], "q2": a2.get("text", "")[:200], "mode": a1.get("mode")})
    codes = {}
    for p in ("/app/", "/static/js/app.js", "/static/js/upload.js", "/static/css/app.css"):
        with urllib.request.urlopen(base + p, timeout=30) as r:
            codes[p] = r.status
    check("dashboard page and static files", all(c == 200 for c in codes.values()), codes)
    load.stop_ev.set()
    rep["phases"]["dashboard_load"] = {"requests": load.requests, "errors": load.errors, "sse_lines": load.events}

    # 6 PatchCore timeout through an injected 3.5 s delay (second backend, same real cloud service)
    sampler.phase = "timeout_case"
    proxy = FaultProxy("http://127.0.0.1:8001", delay_s=3.5).start()
    inst2 = inst[:30] + "-proxy"
    try:
        st2 = ops.up(inst2, app_port=8010, cloud_url=proxy.url, app_config=a.app_config, quick=True)
        api2 = Api("http://127.0.0.1:8010")
        s, b = api2.upload((demo / "parts_line_002.png").read_bytes(), PARTS, "timeout_case.png")
        v = b["inspection"]
        time.sleep(5)                                       # the delayed PatchCore answer arrives after the decision
        v2 = api2.get(f"/inspections/{v['item_id']}")
        late = [p for p in v2["predictions"] if p.get("late")]
        ev = [e for e in v2["events"] if e["kind"] == "late_cloud_result"]
        rep["phases"]["timeout_case"] = {"decision": {k: v["decision"][k] for k in ("outcome", "source", "cloud_status", "deadline_ms", "time_left_ms")},
                                         "after_late_result": {"outcome": v2["decision"]["outcome"], "late_records": len(late),
                                                               "late_event": ev[0]["detail"] if ev else None},
                                         "command": v2["actuation"]["command"]}
        check("PatchCore timeout (INJECTED 3.5 s delay, real service): REVIEW, late result stored as late only",
              v["decision"]["outcome"] == "REVIEW" and v["decision"]["cloud_status"] == "timeout" and v2["decision"]["outcome"] == "REVIEW"
              and len(late) == 1 and late[0].get("score") is not None and v2["actuation"]["command"] == "HOLD_FOR_REVIEW" and len(ev) == 1,
              rep["phases"]["timeout_case"])
        records_all["timeout_case"] = [v2]
        proxy.set(delay_s=0)
        s, b = api2.upload((demo / "parts_line_002.png").read_bytes(), PARTS, "proxy_no_delay.png")
        check("same path without the injected delay: decided by PatchCore", b["inspection"]["decision"]["source"] == "cloud",
              {k: b["inspection"]["decision"][k] for k in ("outcome", "source", "cloud_status")})
        r2 = ops.down(inst2)
        inv2 = invariants(ops.instance_dir(inst2) / "inspections.sqlite")
        check("timeout-case instance: invariants", all_ok(inv2) and r2.get("undecided_inspections") == 0,
              {k: v["detail"] for k, v in inv2.items() if k in ("one_decision_and_one_actuation_per_inspection", "late_cloud_results_never_applied")})
    finally:
        proxy.close()
        if ops.pidfile(inst2).exists():
            ops.down(inst2)

    # 7 graceful stop + invariants
    sampler.phase = "down"
    mem_before_down = {"backend": tree_mem(st["backend_pid"]), "cloud": tree_mem(ops.status(inst).get("cloud_pid"))}
    rep["phases"]["memory_before_down"] = mem_before_down
    r = ops.down(inst)
    rep["phases"]["down"] = r
    check("graceful stop: clean exit, 0 undecided", r["killed_backend"] is False and r.get("undecided_inspections") == 0, r)
    inv = invariants(ops.instance_dir(inst) / "inspections.sqlite")
    rep["phases"]["invariants"] = inv
    for k, v in inv.items():
        check(f"invariant: {k}", v["ok"], v["detail"])

    # 8 restart + crash recovery
    if not a.skip_recovery:
        sampler.phase = "recovery"
        st3 = ops.up(inst, app_config=a.app_config, quick=True)
        api3 = Api(f"http://127.0.0.1:{st3['app_port']}")
        n_before = api3.get("/inspections?limit=1")["total"]
        sid = api3.start_folder(PARTS, "demo", "parts-line-v1", interval_ms=a.interval_ms)
        while api3.get(f"/sessions/{sid}")["counters"]["processed"] < 3:
            time.sleep(0.2)
        ops._win_terminate(st3["backend_pid"])               # simulated crash: process tree killed, no graceful path
        time.sleep(2)
        crashed = {"backend_alive": ops.alive(st3["backend_pid"]), "cloud_alive": ops.alive(st3["cloud_pid"])}
        dbp = ops.instance_dir(inst) / "inspections.sqlite"
        und = invariants(dbp, expect_undecided=0)["one_decision_and_one_actuation_per_inspection"]["detail"]["undecided"]
        r3 = ops.down(inst)
        st4 = ops.up(inst, app_config=a.app_config, quick=True)
        api4 = Api(f"http://127.0.0.1:{st4['app_port']}")
        sess = api4.get(f"/sessions/{sid}")
        sf = api4.get("/inspections?outcome=SYSTEM_FAILURE&limit=50")
        r4 = ops.down(inst)
        inv4 = invariants(dbp)
        rep["phases"]["recovery"] = {"after_kill": crashed, "undecided_after_kill": und, "down_after_crash": r3,
                                     "session_state_after_restart": sess["state"], "system_failures": sf["total"],
                                     "inspections_before": n_before, "down_final": r4}
        check("crash recovery: undecided inspections finalised as SYSTEM_FAILURE, session interrupted, invariants hold",
              crashed["backend_alive"] is False and sf["total"] == und and sess["state"] == "interrupted" and all_ok(inv4)
              and r4.get("undecided_inspections") == 0,
              {"undecided_after_kill": und, "system_failures": sf["total"], "session": sess["state"],
               "invariants": all_ok(inv4)})
    sampler.stop_ev.set()
    rep["resources"] = sampler.summary()
    rep["all_passed"] = ok_all
    rep["log"] = LOG
    out = PROJECT_ROOT / "data" / "app" / "_verification" / f"pipeline-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    out.with_suffix(".records.json").write_text(json.dumps(records_all, indent=1, default=str), encoding="utf-8")
    (out.parent / f"pipeline-{stamp}.samples.json").write_text(json.dumps(sampler.samples), encoding="utf-8")
    say(f"resources: {json.dumps(rep['resources'])}")
    say(f"report: {out}")
    say("ALL PIPELINE CHECKS PASSED" if ok_all else "SOME PIPELINE CHECKS FAILED")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
