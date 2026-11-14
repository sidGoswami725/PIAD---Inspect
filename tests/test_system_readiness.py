"""Phase 6.7 system readiness: operator tooling (check / reset safety), the live status monitor (``system`` event),
start-up recovery of undecided inspections and the fault-injecting proxy (slow / unreachable / failing cloud).
Every fault here is injected and labelled as such; model results come from stubs or the mock models (no GPU)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from app_helpers import ACCEPT_IMG, PARTS, UNCERTAIN_IMG, StubInferenceService, jcall, wait_until, write_config
from piad_ec import PROJECT_ROOT
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.app.recovery import REASON
from piad_ec.inference.record import make_record, new_request_id, utc_now
from piad_ec.ops import core as ops
from piad_ec.tools.faultproxy import FaultProxy


def submit(app, img, name="x.png"):
    return jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}&filename={name}", img, [("content-type", "image/png")])


def build(tmp_path, poll_s=None, **kw):
    p = write_config(tmp_path, **kw)
    if poll_s is not None:
        c = yaml.safe_load(p.read_text())
        c["cloud"]["status_poll_s"] = poll_s
        p.write_text(yaml.safe_dump(c))
    ctx = build_context(load_config(p, env={}))
    return create_app(ctx), ctx


def consistent(db):
    """The invariants every fault case must keep."""
    n_items = db._rows("SELECT COUNT(*) n FROM items")[0]["n"]
    n_dec = db._rows("SELECT COUNT(*) n FROM decisions")[0]["n"]
    n_act = db._rows("SELECT COUNT(*) n FROM actuations")[0]["n"]
    dup = db._rows("SELECT item_id FROM decisions GROUP BY item_id HAVING COUNT(*) > 1")
    dup_a = db._rows("SELECT item_id FROM actuations GROUP BY item_id HAVING COUNT(*) > 1")
    ok = db._rows("PRAGMA integrity_check")[0]
    return n_items == n_dec == n_act and not dup and not dup_a and list(ok.values()) == ["ok"]


# ---------------------------------------------------------------------------------------------------- ops: reset
@pytest.fixture
def data_root(tmp_path, monkeypatch):
    root = tmp_path / "appdata"
    root.mkdir()
    monkeypatch.setenv("PIAD_APP_DATA_DIR", str(root))
    return root


def test_reset_needs_the_instance_name_as_confirmation_and_archives_without_deleting(data_root):
    inst = data_root / "demo"
    (inst / "images").mkdir(parents=True)
    (inst / "app.db").write_bytes(b"db")
    (inst / "images" / "a.png").write_bytes(b"img")
    for confirm in (None, "", "yes", "DEMO", "demo2"):
        with pytest.raises(ops.OpsError, match="confirmation"):
            ops.reset("demo", confirm)
    assert (inst / "app.db").exists()
    r = ops.reset("demo", "demo")
    assert not inst.exists() and r["bytes"] == 5
    arch = list((data_root / "_archive").iterdir())
    assert len(arch) == 1 and (arch[0] / "app.db").read_bytes() == b"db" and (arch[0] / "images" / "a.png").exists()
    assert ops.reset("demo", "demo")["archived"] is None          # nothing left to reset: no error, nothing touched


@pytest.mark.parametrize("name", ["../demo", "demo/..", "/etc", "Demo", "", "a" * 60, "_archive", ".", "demo;rm"])
def test_reset_refuses_invalid_instance_names(data_root, name):
    with pytest.raises(ops.OpsError):
        ops.reset(name, name)


def test_reset_refuses_recorded_run_instances_and_a_running_stack(data_root):
    run = data_root / "20261112t101010z_30_system_e2e"
    run.mkdir()
    with pytest.raises(ops.OpsError, match="recorded run"):
        ops.reset(run.name, run.name)
    assert run.exists()
    rec = data_root / "run-20261112t101010z_31_fault_injection"     # Phase 6.7 recorded runs use run-<run id>
    rec.mkdir()
    with pytest.raises(ops.OpsError, match="recorded run"):
        ops.reset(rec.name, rec.name)
    assert rec.exists()
    inst = data_root / "demo"
    (inst / "run").mkdir(parents=True)
    (inst / "run" / "stack.json").write_text(json.dumps({"backend_pid": os.getpid(), "cloud_pid": None}))
    with pytest.raises(ops.OpsError, match="running"):
        ops.reset("demo", "demo")
    assert inst.exists()


def test_reset_command_line_refuses_without_confirmation(data_root):
    (data_root / "demo").mkdir()
    env = {**os.environ, "PIAD_APP_DATA_DIR": str(data_root)}
    r = subprocess.run([sys.executable, "-m", "piad_ec.ops", "reset", "demo"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, cwd=PROJECT_ROOT, timeout=60)
    assert r.returncode == 2 and "confirmation" in (r.stdout + r.stderr)
    assert (data_root / "demo").exists()


def test_check_reports_named_results_with_fixes(data_root):
    res = ops.check(verify_checkpoints=False, app_port=ops_free_port(), cloud_port=ops_free_port())
    names = {r["name"] for r in res}
    assert {"python", "pip check", "app configuration", "cloud service configuration", "model registry and checkpoints",
            "disk space"} <= names
    assert all(r["status"] in ("ok", "warn", "fail") and isinstance(r["detail"], str) for r in res)
    assert all(r["fix"] for r in res if r["status"] == "fail")
    by = {r["name"]: r for r in res}
    for n in ("pip check", "app configuration", "cloud service configuration", "model registry and checkpoints"):
        assert by[n]["status"] == "ok", by[n]
    assert all(r["status"] == "ok" for r in res if r["name"].startswith("lock requirements.lock"))


def ops_free_port():
    from app_helpers import free_port
    return free_port()


def test_status_and_down_without_a_running_stack(data_root):
    assert ops.status("demo")["running"] is False
    with pytest.raises(ops.OpsError):
        ops.down("demo", timeout_s=1)


# ---------------------------------------------------------------------------------------------------- live status
def test_status_monitor_pushes_a_system_event_within_seconds_of_a_cloud_change(tmp_path):
    with StubInferenceService() as stub, FaultProxy(stub.url) as proxy:
        app, ctx = build(tmp_path, poll_s=0.2, cloud="http", cloud_url=proxy.url)
        try:
            seen = []
            pub = ctx.events.publish
            ctx.events.publish = lambda kind, data, id=None: (seen.append((kind, data)), pub(kind, data, id))
            wait_until(lambda: ctx.monitor.last is not None, 5)
            assert ctx.monitor.last["cloud"]["reachable"] is True
            t0 = time.monotonic()
            proxy.set(mode="drop")                                  # injected: the cloud becomes unreachable
            wait_until(lambda: any(k == "system" and not d["cloud"]["reachable"] for k, d in seen), 5)
            assert time.monotonic() - t0 < 3
            d = next(d for k, d in seen if k == "system")
            assert d["readiness"] == "degraded" and set(d) == {"readiness", "cloud", "utc"}
            assert "url" not in json.dumps(d).lower() and proxy.url not in json.dumps(d)
            assert jcall(app, "GET", "/api/v1/health/ready")[1]["status"] == "degraded"
            proxy.set(mode="pass")                                  # recovered
            wait_until(lambda: [d["cloud"]["reachable"] for k, d in seen if k == "system"][-1] is True, 5)
            assert ctx.monitor.changes == 2
            assert len([e for e in ctx.db.events(kinds=("system_status_changed",), limit=10)]) == 2
            st = jcall(app, "GET", "/api/v1/system/status")[1]
            assert st["status_monitor"] == {"interval_s": 0.2, "changes_seen": 2}
        finally:
            ctx.close()
    assert not ctx.monitor._thread.is_alive()


def test_status_monitor_is_quiet_while_nothing_changes(tmp_path):
    app, ctx = build(tmp_path, poll_s=0.05, cloud="none")
    try:
        time.sleep(0.5)
        assert ctx.monitor.changes == 0 and ctx.monitor.last["cloud"]["configured"] is False
    finally:
        ctx.close()


# ---------------------------------------------------------------------------------------------------- recovery
def _edge_record(item_id, score):
    h = "a" * 64
    return make_record(image_id=item_id, role="edge", model={"name": "efficientad-s", "version": "pilot", "checkpoint_sha256": h,
                                                             "config_sha256": h},
                       category_key=PARTS, device="cpu", received_utc=utc_now(), status="ok", score=score,
                       request_id=new_request_id(), heatmap=None, timing_ms={"inference": 1.0, "total": 1.0})


def test_startup_recovery_finalises_undecided_inspections_as_system_failure(tmp_path):
    app, ctx = build(tmp_path, cloud="none")
    decided = submit(app, ACCEPT_IMG)[1]["inspection"]["item_id"]
    # an abrupt stop (crash / SIGKILL) left two inspections without a decision: one before and one after its edge result
    a = ctx.db.create_item(category_key=PARTS, capture_utc=None, source_ref="crash-a", deadline_ms=None)
    b = ctx.db.create_item(category_key=PARTS, capture_utc=None, source_ref="crash-b", deadline_ms=None)
    ctx.db.add_record(b, _edge_record(b, 0.2))
    before = ctx.db.decision(decided)
    assert not consistent(ctx.db)                                   # 3 items, 1 decision before the restart
    ctx.close()
    app2, ctx2 = build(tmp_path, cloud="none")
    try:
        assert sorted(ctx2.recovered) == sorted([a, b])
        assert consistent(ctx2.db)
        for iid in (a, b):
            v = jcall(app2, "GET", f"/api/v1/inspections/{iid}")[1]
            d = v["decision"]
            assert d["outcome"] == "SYSTEM_FAILURE" and d["basis"] == "system_failure" and d["reason"] == REASON
            assert d["decision"] != "reject"                        # never a model verdict
            act = v["actuation"]
            assert act["ok"] is False and act["simulated"] is True and act["detail"].startswith("not issued")
            assert any(e["kind"] == "recovered_undecided_inspection" for e in v["events"])
        tb = jcall(app2, "GET", f"/api/v1/inspections/{b}")[1]["decision"]
        assert tb["edge_score"] == pytest.approx(0.2) and tb["route_state"] == "not_completed"
        assert ctx2.db.decision(decided) == before                  # decided inspections are untouched
        st = jcall(app2, "GET", "/api/v1/system/status")[1]
        assert st["recovery"]["undecided_inspections_recovered_at_startup"] == 2
        ov = jcall(app2, "GET", "/api/v1/stats/overview")[1]
        assert json.dumps(ov).count("SYSTEM_FAILURE") >= 1
    finally:
        ctx2.close()
    app3, ctx3 = build(tmp_path, cloud="none")                    # idempotent: nothing left to recover
    try:
        assert ctx3.recovered == [] and consistent(ctx3.db)
        assert len(ctx3.db.events(kinds=("startup_recovery",), limit=10)) == 1
    finally:
        ctx3.close()


# ---------------------------------------------------------------------------------------------------- fault proxy
def test_fault_proxy_slow_cloud_times_out_to_review_and_the_late_result_never_overwrites(tmp_path):
    with StubInferenceService() as stub, FaultProxy(stub.url, delay_s=0.8) as proxy:
        app, ctx = build(tmp_path, cloud="http", cloud_url=proxy.url, cloud_timeout_ms=200)
        try:
            v = submit(app, UNCERTAIN_IMG)[1]["inspection"]
            assert (v["decision"]["outcome"], v["decision"]["cloud_status"]) == ("REVIEW", "timeout")
            assert v["decision"]["basis"] == "model_uncertain"
            ctx.coordinator.close(wait_for_late=True)
            v2 = jcall(app, "GET", f"/api/v1/inspections/{v['item_id']}")[1]
            assert v2["decision"] == jcall(app, "GET", f"/api/v1/inspections/{v['item_id']}")[1]["decision"]
            assert v2["decision"]["outcome"] == "REVIEW" and [p["late"] for p in v2["predictions"]] == [False, True]
            assert proxy.forwarded >= 1 and consistent(ctx.db)
        finally:
            ctx.close()


@pytest.mark.parametrize("mode", ["drop", "http500"])
def test_fault_proxy_unreachable_or_failing_cloud_gives_review_not_a_defect(tmp_path, mode):
    with StubInferenceService() as stub, FaultProxy(stub.url, mode=mode) as proxy:
        app, ctx = build(tmp_path, cloud="http", cloud_url=proxy.url)
        try:
            d = submit(app, UNCERTAIN_IMG)[1]["inspection"]["decision"]
            assert d["outcome"] == "REVIEW" and d["cloud_status"] == "unavailable"
            assert submit(app, ACCEPT_IMG, "a.png")[1]["inspection"]["decision"]["outcome"] == "ACCEPT"
            assert (proxy.dropped if mode == "drop" else proxy.failed) >= 1 and stub.calls == 0
            proxy.set(mode="pass")
            d = submit(app, UNCERTAIN_IMG, "u2.png")[1]["inspection"]["decision"]
            assert d["source"] == "cloud" and stub.calls == 1        # recovery without a restart
            assert consistent(ctx.db)
        finally:
            ctx.close()


def test_fault_proxy_validates_its_mode():
    with FaultProxy("http://127.0.0.1:9") as p:
        with pytest.raises(ValueError):
            p.set(mode="explode")


# ---------------------------------------------------------------------------------------------------- real stack
@pytest.mark.skipif(os.environ.get("PIAD_GPU_TESTS") != "1", reason="set PIAD_GPU_TESTS=1 (starts the real cloud service and backend)")
def test_ops_up_and_down_start_and_stop_the_real_stack(data_root):
    """scripts/demo.sh up/down with the real models (cloud: PatchCore serve-v1, Parts only to save time; edge:
    EfficientAD pilot, EXPERIMENTAL) on free ports and a temporary instance; one real inspection over HTTP."""
    import urllib.request
    from app_helpers import free_port
    app_port, cloud_port = free_port(), free_port()
    st = ops.up("smoke", app_port=app_port, cloud_port=cloud_port, categories=PARTS, quick=True)
    try:
        assert st["startup_s"]["cloud_service"] > 0 and st["dashboard_url"] == f"http://127.0.0.1:{app_port}/app/"
        assert any("EXPERIMENTAL" in m.upper() or "experimental" in m for m in st["summary"]["edge_models"])
        assert st["summary"]["assistant"].startswith(("offline", "llm"))
        s = ops.status("smoke")
        assert s["running"] and s["cloud_alive"] and s["readiness"] == "ready"
        img = (PROJECT_ROOT / "data" / "demo" / "parts-line-v1" / "parts_line_002.png").read_bytes()   # stored edge score uncertain
        req = urllib.request.Request(f"http://127.0.0.1:{app_port}/api/v1/inspections?category={PARTS}&filename=parts_line_002.png",
                                     data=img, method="POST", headers={"Content-Type": "image/png"})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read())["inspection"]["decision"]
        assert d["outcome"] in ("ACCEPT", "REJECT", "REVIEW") and d["edge_status"] == "ok"
        with pytest.raises(ops.OpsError, match="running"):
            ops.reset("smoke", "smoke")
    finally:
        r = ops.down("smoke", timeout_s=60)
    assert r["backend_exit"] is not None and not r["killed_backend"] and r["undecided_inspections"] == 0
    assert not ops.alive(st["backend_pid"]) and not ops.alive(st["cloud_pid"])
    assert ops.status("smoke")["running"] is False and ops.port_free(app_port) and ops.port_free(cloud_port)


def test_timeline_event_details_are_readable_text(tmp_path):
    """Phase 6.7 finding: event details in the processing timeline were shown as '[object Object]'."""
    with StubInferenceService(mode="http500") as stub:
        app, ctx = build(tmp_path, cloud="http", cloud_url=stub.url)
        try:
            v = submit(app, UNCERTAIN_IMG)[1]["inspection"]
            ev = [s for s in v["timeline"] if s["step"].startswith("event:")]
            assert {s["step"] for s in ev} >= {"event:cloud_unavailable", "event:held_for_review"}
            assert all(isinstance(s["detail"], str) and "object" not in s["detail"] for s in ev)
            held = next(s for s in ev if s["step"] == "event:held_for_review")["detail"]
            assert "why:" in held and "edge_score: 0.19" in held
        finally:
            ctx.close()


# ---------------------------------------------------------------------------------------------------- Phase 6.8 ops
def test_operator_output_shows_project_relative_paths_only(tmp_path):
    assert ops.shown(PROJECT_ROOT / "data" / "app" / "demo" / "logs" / "backend.out") == "data/app/demo/logs/backend.out"
    assert ops.shown(tmp_path / "x" / "secret.log") == "secret.log"           # outside the project: file name only
    assert "/home/" not in ops.shown(Path.home() / "something.txt")


def test_cloud_stop_start_and_present_need_a_running_stack(data_root):
    for fn in (ops.cloud_stop, ops.cloud_start):
        with pytest.raises(ops.OpsError, match="no running stack"):
            fn("demo")
    from piad_ec.ops.present import run_sequence
    from app_helpers import free_port
    with pytest.raises(ops.OpsError, match="not ready"):
        run_sequence("demo", free_port(), pause=lambda t: None, say=lambda m: None)


def test_optional_language_model_checks_are_warnings_only(tmp_path):
    from piad_ec.config import load_yaml
    c = load_yaml("configs/assistant/llm_server.yaml")
    bad = tmp_path / "llm.yaml"
    bad.write_text(yaml.safe_dump({**c, "model": {**c["model"], "dir": "models/llm/does-not-exist"}}))
    res = ops.llm_checks(ops_free_port(), str(bad))
    assert [r["name"] for r in res][:2] == ["local language model: packages", "local language model: files"]
    files = res[1]
    assert files["status"] == "warn" and "missing" in files["detail"] and files["fix"]
    assert all(r["status"] in ("ok", "warn") for r in res)                  # never a failure: the LLM is optional
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / "logs").mkdir()
    proc, why = ops._start_llm(d, dict(os.environ), ops_free_port(), str(bad), quick=True)
    assert proc is None and "missing" in why                                # refused before starting anything
