"""Phase 6.1 backend: configuration, schema v3 + migration, storage, API behaviour, routing outcomes, duplicates,
concurrent submissions, persistence, failure handling, cloud HTTP boundary, health/model reporting, Uvicorn start-up."""
import json
import os
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from app_helpers import (ACCEPT_IMG, PARTS, REJECT_IMG, UNCERTAIN_IMG, StubInferenceService, call, grey_png, jcall,
                         write_config)
from piad_ec.app.api import create_app
from piad_ec.app.config import ConfigError, load_config
from piad_ec.app.context import build_context
from piad_ec.app.remote import RemoteInference, RemoteInferenceError, probe_health
from piad_ec.service.db import SCHEMA_V2_SQL, InspectionDB
from piad_ec.service.inference import MockInference
from piad_ec.service.ports import Frame


@pytest.fixture
def make_app(tmp_path):
    made = []

    def _make(**kw):
        overrides = {k: kw.pop(k) for k in ("edge_inf", "cloud_inf", "actuator") if k in kw}
        cfg = load_config(write_config(tmp_path, **kw), env={})
        ctx = build_context(cfg, edge=overrides.get("edge_inf"), cloud=overrides.get("cloud_inf"),
                            actuator=overrides.get("actuator"))
        made.append(ctx)
        return create_app(ctx), ctx
    yield _make
    for c in made:
        c.close()


def submit(app, img, name="x.png", item_ref=None, category=PARTS):
    q = f"category={category}&filename={name}" + (f"&item_ref={item_ref}" if item_ref else "")
    return jcall(app, "POST", "/api/v1/inspections", q, img, [("content-type", "image/png")])


# ---------------------------------------------------------------------------------------------------- configuration
def test_default_configuration_is_valid_and_env_overrides_apply():
    cfg = load_config(env={})
    assert cfg.edge.backend == "local" and cfg.cloud.backend == "http" and cfg.server.host == "127.0.0.1"
    assert {c.category_key for c in cfg.categories} == {PARTS, "Real/IL/11Filter"}
    assert all(c.routing["status"] == "demo" for c in cfg.categories)
    cfg = load_config(env={"PIAD_APP_PORT": "9001", "PIAD_CLOUD_URL": "http://10.0.0.5:8001",
                           "PIAD_APP_DATA_DIR": "/tmp/x", "PIAD_LOG_LEVEL": "debug"})
    assert (cfg.server.port, cfg.cloud.url, cfg.storage.data_dir, cfg.logging.level) == (
        9001, "http://10.0.0.5:8001", "/tmp/x", "debug")


def test_configuration_errors(tmp_path):
    p = write_config(tmp_path)
    raw = p.read_text()
    with pytest.raises(ConfigError, match="tests only"):
        p.write_text(raw.replace("allow_mock_inference: true", "allow_mock_inference: false"))
        load_config(p, env={})
    with pytest.raises(ConfigError, match="unknown sections"):
        p.write_text(raw + "\nbogus: 1\n")
        load_config(p, env={})
    p.write_text(raw)
    with pytest.raises(ConfigError, match="PIAD_APP_PORT"):
        load_config(p, env={"PIAD_APP_PORT": "eighty"})
    with pytest.raises(ConfigError, match="cloud.url"):
        load_config(write_config(tmp_path, cloud="http", cloud_url="not-a-url"), env={})
    with pytest.raises(ConfigError, match="cloud.url"):
        load_config(write_config(tmp_path, cloud="http"), env={"PIAD_CLOUD_URL": "ftp://x"})


# ---------------------------------------------------------------------------------------------------- database v3
def _v2_file(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(SCHEMA_V2_SQL)
    con.execute("INSERT INTO meta VALUES ('schema_version', '2')")
    con.execute("INSERT INTO items (item_id, created_utc, category_key) VALUES ('i1', 't', 'c')")
    rec = MockInference("edge", lambda f: 0.5).predict(Frame(Path("a.png"), "t", "c", "a|0.5", None), "i1")
    con.execute("INSERT INTO records VALUES (?, 'i1', 'edge', 'ok', 0.5, 0, 't', ?)",
                (rec["request_id"], json.dumps(rec)))
    con.execute("INSERT INTO decisions VALUES ('i1', 'review', 'system_failure', 'system_failure', 'r', 'uncertain', "
                "NULL, 'error', NULL, 'unavailable', NULL, 'p', 'demo', '{}', '[]', 't', 1.0, NULL, NULL, NULL)")
    con.commit()
    con.close()


def test_schema_v2_database_is_migrated_in_place_with_a_backup(tmp_path):
    p = tmp_path / "old.sqlite"
    _v2_file(p)
    db = InspectionDB(p)
    assert db.schema_version() == 5 and (tmp_path / "old.sqlite.v2.bak").exists()
    d = db.decision("i1")
    assert (d["outcome"], d["basis"], d["decision"]) == ("SYSTEM_FAILURE", "system_failure", "review")
    r = db.item("i1")["records"][0]
    assert (r["model_name"], r["model_version"]) == ("mock", "mock-v0 (MOCK)") and r["total_ms"] is not None
    assert [e["detail"] for e in db.events()] == [{"from": 4, "to": 5}, {"from": 3, "to": 4}, {"from": 2, "to": 3}]
    assert r["transport"] is None and "round_trip_ms" in r
    db.close()
    db = InspectionDB(p)            # reopening a current file does not migrate again
    assert db.schema_version() == 5 and len(db.events()) == 3
    db.close()


def test_schema_v3_database_gains_transport_columns(tmp_path):
    p = tmp_path / "v3.sqlite"
    _v2_file(p)
    from piad_ec.service.db import MIGRATIONS
    con = sqlite3.connect(p, isolation_level=None)
    MIGRATIONS[2](con)               # build a genuine v3 file
    con.close()
    db = InspectionDB(p)
    assert db.schema_version() == 5 and (tmp_path / "v3.sqlite.v3.bak").exists()
    i = db.create_item(category_key="c", capture_utc=None, source_ref=None, deadline_ms=None)
    rec = MockInference("cloud", lambda f: 1.0).predict(Frame(Path("a.png"), "t", "c", "a|1|1", None), i)
    db.add_record(i, rec, transport={"round_trip_ms": 12.5, "service_ms": 10.0, "overhead_ms": 2.5})
    r = db.item(i)["records"][0]
    assert (r["round_trip_ms"], r["service_ms"], r["transport"]["overhead_ms"]) == (12.5, 10.0, 2.5)
    assert db.transport_times("cloud")[0]["round_trip_ms"] == 12.5
    db.close()


def test_unsupported_schema_is_refused(tmp_path):
    p = tmp_path / "v1.sqlite"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    con.commit()
    con.close()
    with pytest.raises(RuntimeError, match="not supported"):
        InspectionDB(p)


def test_outcome_must_match_basis():
    db = InspectionDB()
    i = db.create_item(category_key="c", capture_utc=None, source_ref=None, deadline_ms=None)
    with pytest.raises(sqlite3.IntegrityError):
        db._con.execute("INSERT INTO decisions (item_id, decision, outcome, basis, source, reason, route_state, "
                        "edge_status, cloud_status, policy_id, policy_status, thresholds_json, request_ids_json, "
                        "decided_utc) VALUES (?, 'reject', 'SYSTEM_FAILURE', 'model', 's', 'r', 'u', 'ok', 'x', 'p', "
                        "'demo', '{}', '[]', 't')", (i,))
    with pytest.raises(ValueError, match="unknown item fields"):
        db.create_item(category_key="c", capture_utc=None, source_ref=None, deadline_ms=None, bogus=1)


# ---------------------------------------------------------------------------------------------------- pipeline API
def test_submissions_give_the_four_outcomes_with_full_records(make_app):
    app, ctx = make_app(cloud="none")       # no cloud: uncertain items cannot get a cloud verdict -> REVIEW
    out = {k: submit(app, img, f"{k}.png")[1]["inspection"] for k, img in
           (("accept", ACCEPT_IMG), ("reject", REJECT_IMG), ("review", UNCERTAIN_IMG))}
    assert {k: (v["decision"]["outcome"], v["actuation"]["command"]) for k, v in out.items()} == {
        "accept": ("ACCEPT", "PASS"), "reject": ("REJECT", "REJECT"), "review": ("REVIEW", "HOLD_FOR_REVIEW")}
    rv = out["review"]
    assert rv["decision"]["reason"] == "review:uncertain_without_cloud_verdict:cloud_not_configured"
    assert "held for human review" in rv["routing_explanation"] and "demo-parts-v1 (demo)" in rv["routing_explanation"]
    assert out["accept"]["decision"]["route_state"] == "confident_normal"
    e = out["accept"]["predictions"][0]
    assert (e["role"], e["model_status"], e["model"]["version"]) == ("edge", "EXPERIMENTAL", "mock-edge (tests only)-v0 (MOCK)")
    assert e["threshold_set_id"] is None or isinstance(e["threshold_set_id"], str)
    steps = [s["step"] for s in out["accept"]["timeline"]]
    assert steps.index("inspection_created") < steps.index("decision_final") < steps.index("actuator_command")
    # system failure: edge unavailable and no cloud
    app2, _ = make_app(cloud="none", edge_inf=MockInference("edge", lambda f: 0.1, mode="raise"))
    sf = submit(app2, ACCEPT_IMG)[1]["inspection"]
    assert (sf["decision"]["outcome"], sf["actuation"]["command"], sf["decision"]["basis"]) == (
        "SYSTEM_FAILURE", "SAFE_HOLD", "system_failure")
    assert "system failure, not a product verdict" in sf["routing_explanation"]


def test_escalated_item_is_decided_by_the_cloud_over_real_http_with_heatmaps(make_app):
    with StubInferenceService(scale=6.0) as stub:      # cloud score = 6 * 50/255 = 1.18 <= tau 2.50 -> ACCEPT
        app, ctx = make_app(cloud="http", cloud_url=stub.url)
        s, b = submit(app, UNCERTAIN_IMG, "u.png")
        v = b["inspection"]
        assert s == 201 and v["decision"]["source"] == "cloud" and v["decision"]["outcome"] == "ACCEPT"
        assert stub.calls == 1 and [p["role"] for p in v["predictions"]] == ["edge", "cloud"]
        for p in v["predictions"]:
            st, h, png = call(app, "GET", p["heatmap"]["url"])
            assert st == 200 and h["content-type"] == "image/png" and png[:4] == b"\x89PNG"
        st, h, png = call(app, "GET", v["predictions"][1]["heatmap"]["overlay_url"].split("?")[0], "overlay=true")
        assert st == 200 and png[:4] == b"\x89PNG"
        stub.scale = 100.0                                 # now the cloud rejects the uncertain item
        assert submit(app, UNCERTAIN_IMG, "u2.png")[1]["inspection"]["decision"]["outcome"] == "REJECT"


@pytest.mark.parametrize("mode,status", [("http500", "unavailable"), ("garbage", "unavailable"),
                                         ("wrong_item", "wrong_item_id")])
def test_cloud_service_failures_send_uncertain_items_to_review(make_app, mode, status):
    with StubInferenceService(mode=mode) as stub:
        app, ctx = make_app(cloud="http", cloud_url=stub.url)
        d = submit(app, UNCERTAIN_IMG)[1]["inspection"]["decision"]
        assert (d["outcome"], d["cloud_status"]) == ("REVIEW", status)


def test_slow_cloud_goes_to_review_and_the_late_result_is_only_logged(make_app):
    with StubInferenceService(delay_s=0.6) as stub:
        app, ctx = make_app(cloud="http", cloud_url=stub.url, cloud_timeout_ms=100)
        v = submit(app, UNCERTAIN_IMG)[1]["inspection"]
        assert (v["decision"]["outcome"], v["decision"]["cloud_status"]) == ("REVIEW", "timeout")
        ctx.coordinator.close(wait_for_late=True)
        v2 = jcall(app, "GET", f"/api/v1/inspections/{v['item_id']}")[1]
        assert v2["decision"]["outcome"] == "REVIEW" and [p["late"] for p in v2["predictions"]] == [False, True]
        assert any(e["kind"] == "late_cloud_result" for e in v2["events"])


def test_image_endpoints_return_the_stored_bytes_and_no_internal_paths(make_app):
    app, ctx = make_app()
    v = submit(app, REJECT_IMG, "r.png")[1]["inspection"]
    st, h, data = call(app, "GET", v["links"]["image"])
    assert st == 200 and data == REJECT_IMG and h["content-type"] == "image/png"
    st, h, data = call(app, "GET", v["links"]["thumbnail"])
    assert st == 200 and data[:2] == b"\xff\xd8"
    for path in (v["links"]["self"], "/api/v1/inspections", "/api/v1/models", "/api/v1/system/status",
                 "/api/v1/health/ready"):
        body = call(app, "GET", path)[2].decode()
        assert "file://" not in body and str(ctx.store.root) not in body and "127.0.0.1:9" not in body


def test_listing_filters_search_and_pagination(make_app):
    app, ctx = make_app(cloud="none")
    for i, img in enumerate([ACCEPT_IMG, ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG]):
        submit(app, img, f"img_{i}.png")
    s, b = jcall(app, "GET", "/api/v1/inspections", "limit=2")
    assert s == 200 and b["total"] == 4 and len(b["items"]) == 2 and b["items"][0]["filename"] == "img_3.png"
    assert jcall(app, "GET", "/api/v1/inspections", "outcome=ACCEPT")[1]["total"] == 2
    assert jcall(app, "GET", "/api/v1/inspections", "escalated=true")[1]["total"] == 1
    assert [x["filename"] for x in jcall(app, "GET", "/api/v1/inspections", "q=img_2")[1]["items"]] == ["img_2.png"]
    assert jcall(app, "GET", "/api/v1/inspections", "min_edge_score=0.4")[1]["total"] == 1
    assert jcall(app, "GET", "/api/v1/inspections", "outcome=MAYBE")[0] == 422


def test_statistics_match_the_recorded_inspections(make_app):
    app, ctx = make_app(cloud="none")
    for img in [ACCEPT_IMG] * 3 + [REJECT_IMG] + [UNCERTAIN_IMG] * 2:
        submit(app, img)
    o = jcall(app, "GET", "/api/v1/stats/overview")[1]
    assert o["outcomes"] == {"ACCEPT": 3, "REJECT": 1, "REVIEW": 2, "SYSTEM_FAILURE": 0} and o["inspections"] == 6
    assert o["defect_rate"]["value"] == pytest.approx(0.25) and o["defect_rate"]["model_decided"] == 4
    assert o["routing"] == {"edge_only": 4, "escalated": 2, "escalated_decided_by_cloud": 0, "escalated_to_review": 2,
                            "escalated_edge_fallback": 0, "escalated_system_failure": 0}
    assert o["actuator_commands"] == {"PASS": 3, "REJECT": 1, "HOLD_FOR_REVIEW": 2} and o["demo_policy_decisions"] == 6
    c = jcall(app, "GET", "/api/v1/stats/categories")[1]["categories"]
    assert c[0]["category_key"] == PARTS and c[0]["total"] == 6
    lat = jcall(app, "GET", "/api/v1/stats/latency")[1]
    assert lat["kind"] == "measured" and lat["decision_latency_ms"]["all"]["n"] == 6
    assert lat["inference_ms"]["edge"]["n"] == 6 and lat["inference_ms"]["cloud"]["n"] == 0
    ts = jcall(app, "GET", "/api/v1/stats/timeseries", "bucket=hour")[1]
    assert sum(x["total"] for x in ts["series"]) == 6
    assert jcall(app, "GET", "/api/v1/stats/timeseries", "bucket=week")[0] == 422
    empty, _ = make_app(cloud="none", instance="empty")
    e = jcall(empty, "GET", "/api/v1/stats/overview")[1]["defect_rate"]
    assert e["value"] is None and e["insufficient_data"] is True


def test_persistence_survives_a_restart(tmp_path, make_app):
    app, ctx = make_app(cloud="none")
    ids = [submit(app, img)[1]["inspection"]["item_id"] for img in (ACCEPT_IMG, REJECT_IMG)]
    ctx.close()
    cfg = load_config(write_config(tmp_path, cloud="none"), env={})
    ctx2 = build_context(cfg)
    app2 = create_app(ctx2)
    try:
        b = jcall(app2, "GET", "/api/v1/inspections")[1]
        assert b["total"] == 2 and {x["item_id"] for x in b["items"]} == set(ids)
        assert call(app2, "GET", f"/api/v1/inspections/{ids[1]}/image")[2] == REJECT_IMG
    finally:
        ctx2.close()


# ---------------------------------------------------------------------------------------------------- errors
def test_request_errors_are_json_problems_with_request_ids(make_app):
    app, ctx = make_app(max_upload_mb=0.001)
    s, h, b = call(app, "POST", "/api/v1/inspections", f"category={PARTS}", b"", [("x-request-id", "req-1")])
    p = json.loads(b)["error"]
    assert (s, p["code"], p["request_id"], h["x-request-id"]) == (400, "empty_body", "req-1", "req-1")
    assert jcall(app, "POST", "/api/v1/inspections", f"category={PARTS}", b"x" * 5000)[1]["error"]["code"] == "too_large"
    app, ctx = make_app()
    cases = [(("POST", "/api/v1/inspections", f"category={PARTS}", b"not an image"), 415, "invalid_image"),
             (("POST", "/api/v1/inspections", "category=Nope/X", ACCEPT_IMG), 422, "unknown_category"),
             (("POST", "/api/v1/inspections", "", ACCEPT_IMG), 422, "validation_error"),
             (("POST", "/api/v1/inspections", f"category={PARTS}&source_type=webcam", ACCEPT_IMG), 422,
              "invalid_source_type"),
             (("GET", "/api/v1/inspections/not-a-uuid", "", b""), 400, "invalid_id"),
             (("GET", "/api/v1/inspections/00000000-0000-4000-8000-000000000000", "", b""), 404, "not_found"),
             (("GET", "/api/v1/nowhere", "", b""), 404, "not_found"),
             (("DELETE", "/api/v1/inspections", "", b""), 405, "method_not_allowed")]
    for args, status, code in cases:
        s, b = jcall(app, *args)
        assert (s, b["error"]["code"]) == (status, code), args
    assert ctx.db.stats()["items"] == 0            # rejected requests create no inspection


def test_unexpected_errors_become_500_problems(make_app, monkeypatch):
    app, ctx = make_app()
    import piad_ec.app.services as S
    monkeypatch.setattr(S, "stats_categories", lambda c: 1 / 0)
    s, b = jcall(app, "GET", "/api/v1/stats/categories")
    assert s == 500 and b["error"]["code"] == "internal_error" and "ZeroDivision" not in json.dumps(b)


# ---------------------------------------------------------------------------------------------------- duplicates, concurrency
def test_duplicate_item_ref_creates_nothing_new(make_app):
    app, ctx = make_app()
    s1, b1 = submit(app, REJECT_IMG, item_ref="belt-7")
    files = len(list((ctx.store.root / "images").rglob("*.png")))
    s2, b2 = submit(app, ACCEPT_IMG, item_ref="belt-7")
    assert (s1, s2, b2["duplicate"]) == (201, 200, True)
    assert b2["inspection"]["item_id"] == b1["inspection"]["item_id"]
    assert b2["inspection"]["decision"]["outcome"] == "REJECT"
    assert len(list((ctx.store.root / "images").rglob("*.png"))) == files and ctx.db.stats()["items"] == 1
    assert ctx.db.stats()["duplicate_submissions"] == 1


def test_concurrent_submissions_keep_every_invariant(make_app):
    with StubInferenceService(scale=6.0, delay_s=0.02) as stub:
        app, ctx = make_app(cloud="http", cloud_url=stub.url, cloud_timeout_ms=400, max_cloud_backlog=4)
        imgs = [ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG]
        plan = [(imgs[i % 3], f"ref-{i % 25}") for i in range(40)]     # 25 distinct items, 15 duplicate submissions
        results, errors = [], []
        barrier = threading.Barrier(len(plan))

        def go(img, ref):
            barrier.wait()
            try:
                results.append(submit(app, img, f"{ref}.png", item_ref=ref))
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ths = [threading.Thread(target=go, args=p) for p in plan]
        [t.start() for t in ths]
        [t.join() for t in ths]
        ctx.coordinator.close(wait_for_late=True)
        assert not errors and len(results) == 40
        assert sorted(s for s, _ in results).count(201) == 25
        st = ctx.db.stats()
        assert st["items"] == 25 and st["undecided"] == 0 and sum(st["outcomes"].values()) == 25
        assert sum(st["actuator_commands"].values()) == 25
        by_ref = {}
        for s, b in results:
            by_ref.setdefault(b["inspection"]["item_ref"], set()).add(b["inspection"]["item_id"])
        assert all(len(v) == 1 for v in by_ref.values())
        stored = list((ctx.store.root / "images").rglob("*.png"))
        assert len(stored) == 25                                    # no orphan image files from duplicates


# ---------------------------------------------------------------------------------------------------- health, models
def test_health_readiness_and_model_reporting(make_app):
    app, ctx = make_app(cloud="mock")
    assert jcall(app, "GET", "/api/v1/health") == (200, {"status": "alive", "api": "piad_ec.app/1"})
    s, b = jcall(app, "GET", "/api/v1/health/ready")
    assert (s, b["status"]) == (200, "ready") and b["checks"]["database"]["schema_version"] == 5
    m = jcall(app, "GET", "/api/v1/models")[1]
    assert m["edge"][0]["status"] == "EXPERIMENTAL" and m["edge"][0]["registry_id"] == "efficientad-s-pilot-70k/corrected"
    assert m["cloud"]["models"][0]["registry_id"] == "patchcore-256-v1/sim/corrected/serve-v1"
    r = m["routing"][0]
    assert r["status"] == "demo" and "not a calibrated production policy" in r["label"]
    assert "quantile 0.8" in r["provenance"]["normal_at_or_below"] and r["thresholds"]["normal_at_or_below"] == pytest.approx(0.1372, abs=1e-4)
    app2, ctx2 = make_app(cloud="http", cloud_url="http://127.0.0.1:9")     # nothing listens on port 9
    s, b = jcall(app2, "GET", "/api/v1/health/ready")
    assert (s, b["status"], b["checks"]["cloud_service"]["reachable"]) == (200, "degraded", False)
    assert jcall(app2, "GET", "/api/v1/models")[1]["cloud"]["reachable"] is False
    ctx2.edge_models[PARTS]["loaded"] = False
    ctx2.edge_models[PARTS]["error"] = "simulated load failure"
    s, b = jcall(app2, "GET", "/api/v1/health/ready")
    assert (s, b["status"]) == (503, "not_ready")
    st = jcall(app2, "GET", "/api/v1/system/status")[1]
    assert st["status"] == "not_ready" and st["database"]["schema_version"] == 5 and st["version"]["api"] == "piad_ec.app/1"
    cats = jcall(app2, "GET", "/api/v1/categories")[1]["categories"]
    assert cats[0]["edge_status"] == "EXPERIMENTAL" and cats[0]["policy_status"] == "demo"


def test_system_errors_endpoint_lists_recorded_failures(make_app):
    app, ctx = make_app(cloud="none", edge_inf=MockInference("edge", lambda f: 0.1, mode="raise"))
    submit(app, ACCEPT_IMG)
    f = jcall(app, "GET", "/api/v1/stats/failures")[1]
    assert f["system_failures"] == 1 and "edge_unavailable" in f["error_events"]
    assert f["recent_errors"][0]["kind"] in ("system_failure", "edge_unavailable")


# ---------------------------------------------------------------------------------------------------- remote client
def test_remote_inference_client_and_health_probe(tmp_path):
    from piad_ec.inference.predictor import HeatmapStore
    img = tmp_path / "a.png"
    img.write_bytes(UNCERTAIN_IMG)
    fr = Frame(img, "t", PARTS, "a", None)
    with StubInferenceService(scale=6.0) as stub:
        assert probe_health(stub.url)["reachable"] is True
        rec = RemoteInference("cloud", stub.url, heatmaps=HeatmapStore(tmp_path / "hm")).predict(fr, "item-1")
        assert rec["image_id"] == "item-1" and rec["heatmap"]["uri"].startswith("file://")
        assert rec["heatmap"]["uri"].endswith(f"{rec['request_id']}.npy")
        stub.mode = "http500"
        with pytest.raises(RemoteInferenceError, match="HTTP 500"):
            RemoteInference("cloud", stub.url).predict(fr, "item-2")
        stub.mode, stub.delay_s = "ok", 0.5
        with pytest.raises(RemoteInferenceError, match="imeout"):
            RemoteInference("cloud", stub.url, request_timeout_s=0.1).predict(fr, "item-3")
    p = probe_health("http://127.0.0.1:9", 0.3)
    assert p["reachable"] is False and p["error"]


# ---------------------------------------------------------------------------------------------------- uvicorn
def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_uvicorn_serves_the_app_and_handles_concurrent_http_requests(tmp_path):
    import uvicorn
    from piad_ec.app.logs import configure_logging
    port = _free_port()
    cfg = load_config(write_config(tmp_path, cloud="none"), env={"PIAD_APP_PORT": str(port)})
    log_file = tmp_path / "app.jsonl"
    configure_logging("INFO", True, log_file)
    server = uvicorn.Server(uvicorn.Config(create_app(cfg=cfg), host="127.0.0.1", port=port, log_config=None,
                                           access_log=False, lifespan="on"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{base}/api/v1/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        out = []

        def post(i):
            req = urllib.request.Request(f"{base}/api/v1/inspections?category={PARTS}&item_ref=u{i}",
                                         data=[ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG][i % 3], method="POST",
                                         headers={"Content-Type": "image/png"})
            with urllib.request.urlopen(req, timeout=10) as r:
                out.append((r.status, json.loads(r.read())))
        ths = [threading.Thread(target=post, args=(i,)) for i in range(12)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        assert sorted(s for s, _ in out) == [201] * 12
        with urllib.request.urlopen(f"{base}/api/v1/stats/overview", timeout=5) as r:
            o = json.loads(r.read())
        assert o["outcomes"] == {"ACCEPT": 4, "REJECT": 4, "REVIEW": 4, "SYSTEM_FAILURE": 0}
        with urllib.request.urlopen(f"{base}/api/v1/health/ready", timeout=5) as r:
            assert json.loads(r.read())["status"] == "degraded"
    finally:
        server.should_exit = True
        th.join(timeout=10)
        configure_logging("WARNING", True, None)
    assert not th.is_alive()
    lines = [json.loads(x) for x in log_file.read_text().splitlines()]
    reqs = [x for x in lines if x.get("msg") == "request"]
    assert len(reqs) >= 14 and all("request_id" in x and "status" in x for x in reqs)
    assert any(x.get("msg") == "application stopped" for x in lines)


# ---------------------------------------------------------------------------------------------------- real models (GPU)
@pytest.mark.skipif(os.environ.get("PIAD_GPU_TESTS") != "1", reason="set PIAD_GPU_TESTS=1 (loads the real edge model)")
def test_real_edge_model_reproduces_stored_pilot_scores(tmp_path):
    import csv
    from piad_ec import PROJECT_ROOT
    from piad_ec.config import dataset_root, load_yaml
    cfg = load_config(write_config(tmp_path, edge="local", cloud="none"), env={})
    ctx = build_context(cfg)
    app = create_app(ctx)
    try:
        stored = {}
        with open(PROJECT_ROOT / "predictions" / "20261110T132615Z_07_predict" / "image_scores.csv", newline="") as fh:
            for r in csv.DictReader(fh):
                if r["category_key"] == PARTS and r["split"] == "test":
                    stored[r["rel_path"]] = float(r["score"])
        root = dataset_root(load_yaml("configs/dataset/piad.yaml"))
        for rel in sorted(stored)[:5]:
            v = submit(app, (root / rel).read_bytes(), Path(rel).name)[1]["inspection"]
            e = v["predictions"][0]
            assert e["status"] == "ok" and e["model_status"] == "EXPERIMENTAL"
            assert e["score"] == pytest.approx(stored[rel], rel=1e-4)
            assert v["decision"]["outcome"] in ("ACCEPT", "REJECT", "REVIEW")
            assert call(app, "GET", e["heatmap"]["url"])[0] == 200
    finally:
        ctx.close()
