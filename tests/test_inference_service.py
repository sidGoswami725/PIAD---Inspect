"""Phase 6.2: the HTTP inference service and its integration with the backend over real HTTP (Uvicorn): request
validation, model failures, health / readiness, request-id and item-id echo, heatmap transfer integrity, transport
timings, cloud decisions, timeout -> REVIEW, late replies, unavailable service, concurrent association."""
import base64
import io
import json
import os
import threading
import uuid

import numpy as np
import pytest

from app_helpers import (ACCEPT_IMG, PARTS, REJECT_IMG, UNCERTAIN_IMG, Served, StubInferenceService, call, fake_pool,
                         grey_png, jcall, write_config)
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import build_context
from piad_ec.inference.record import validate_record
from piad_ec.inference_service.app import create_service_app


def service(pool, **kw):
    pool.load_all()
    return create_service_app(pool, load_on_startup=False, **kw)


def infer(app, category=PARTS, image_id="item-1", request_id=None, body=UNCERTAIN_IMG):
    q = f"category={category}&image_id={image_id}" + (f"&request_id={request_id}" if request_id else "")
    return jcall(app, "POST", "/v1/infer", q, body, [("content-type", "image/png")])


# ---------------------------------------------------------------------------------------------------- service API
def test_infer_returns_a_valid_record_with_echoed_ids_heatmap_and_timings():
    app = service(fake_pool())
    rid = str(uuid.uuid4())
    s, b = infer(app, image_id="item-42", request_id=rid)
    rec = validate_record(b["record"])
    assert s == 200 and (rec["image_id"], rec["request_id"], rec["role"], rec["status"]) == ("item-42", rid, "cloud", "ok")
    assert rec["score"] == pytest.approx(6.0 * 50 / 255) and rec["model"]["version"] == "fake/serve"
    hm = b["heatmap"]
    a = np.frombuffer(base64.b64decode(hm["data_b64"]), dtype=hm["dtype"]).reshape(hm["shape"])
    buf = io.BytesIO()
    np.save(buf, a, allow_pickle=False)
    import hashlib
    assert hashlib.sha256(buf.getvalue()).hexdigest() == rec["heatmap"]["sha256"]
    assert rec["heatmap"]["uri"] == f"inference-service://cloud/heatmaps/{rid}"
    t = b["service_timing_ms"]
    assert set(t) == {"read", "validate", "gpu_wait", "model", "encode", "handler_total"} and t["handler_total"] >= t["model"]
    assert set(rec["timing_ms"]) >= {"decode", "preprocess", "inference", "postprocess", "total", "queue"}
    s, b = infer(app)                                   # no request id: the service generates one
    assert uuid.UUID(b["record"]["request_id"]).version == 4


def test_request_problems_and_model_failures_are_reported_cleanly():
    app = service(fake_pool(broken=("Sim/CL/Box",), failing_load=("Sim/CL/Can",)))
    cases = [((PARTS, "i", "not-a-uuid", UNCERTAIN_IMG), 422, "invalid_request_id"),
             (("Real/CL/99Nope", "i", None, UNCERTAIN_IMG), 404, "category_not_served"),
             (("Sim/CL/Can", "i", None, UNCERTAIN_IMG), 503, "model_unavailable"),
             ((PARTS, "i", None, b"no image here"), 415, "invalid_image")]
    for args, status, code in cases:
        s, b = infer(app, *args)
        assert (s, b["error"]["code"]) == (status, code), args
    assert jcall(app, "POST", "/v1/infer", f"category={PARTS}", UNCERTAIN_IMG)[0] == 422      # image_id missing
    small = service(fake_pool(), max_upload_mb=0.0001)
    assert infer(small)[1]["error"]["code"] == "too_large"
    s, b = infer(app, category="Sim/CL/Box")         # model raises during inference: an error record, not a crash
    assert s == 200 and b["record"]["status"] == "error" and b["record"]["score"] is None and b["heatmap"] is None
    assert b["record"]["error"]["code"] == "inference_exception"
    st = jcall(app, "GET", "/v1/status")[1]["requests"]
    assert st["model_errors"] == 1 and st["rejected"] >= 5


def test_health_readiness_models_and_no_internal_paths():
    app = service(fake_pool(failing_load=("Sim/CL/Can",)))
    assert jcall(app, "GET", "/v1/health")[1]["models"] == [PARTS]
    s, b = jcall(app, "GET", "/v1/health/ready")
    assert (s, b["status"], b["ready"], b["configured"]) == (503, "not_ready", 1, 2)
    assert "checkpoint missing" in b["not_ready"]["Sim/CL/Can"]
    m = jcall(app, "GET", "/v1/models")[1]["models"]
    assert {x["category_key"]: x["status"] for x in m} == {PARTS: "ready", "Sim/CL/Can": "failed"}
    ok = service(fake_pool())
    assert jcall(ok, "GET", "/v1/health/ready")[0] == 200
    for path in ("/v1/health", "/v1/health/ready", "/v1/models", "/v1/status"):
        body = call(ok, "GET", path)[2].decode()
        assert "/home/" not in body and "file://" not in body and ".pt" not in body


def test_real_patchcore_pool_shares_one_backbone_module():
    """Construction check without GPU: the pool replaces later feature extractors by the first one."""
    from piad_ec.inference_service.models import ModelPool

    class M:
        def __init__(self):
            self.feature_extractor = object()

    class A:
        name, device = "patchcore", "cpu"

        def __init__(self):
            self.model = M()

        def config(self):
            return {}
    made = []

    def loader(rid, ck, reg):
        made.append(A())
        return made[-1], {"checkpoint_sha256": "a" * 64}
    pool = ModelPool("cloud", [("r", "a"), ("r", "b"), ("r", "c")], {"models": {"r": {}}}, loader=loader,
                     self_check=False)
    pool.load_all()
    assert len({id(a.model.feature_extractor) for a in made}) == 1 and pool.ready()


# ---------------------------------------------------------------------------------------------------- backend <-> service over HTTP
@pytest.fixture
def stack(tmp_path):
    """Backend context + real HTTP service (fake models) on loopback."""
    made = []

    def _make(pool=None, **kw):
        srv = Served(service(pool or fake_pool()))
        srv.__enter__()
        cfg = load_config(write_config(tmp_path, cloud="http", cloud_url=srv.url, instance=f"i{len(made)}", **kw),
                          env={})
        ctx = build_context(cfg)
        made.append((srv, ctx))
        return create_app(ctx), ctx, srv
    yield _make
    for srv, ctx in made:
        ctx.close()
        srv.stop()


def _service_requests(srv) -> int:
    import urllib.request
    with urllib.request.urlopen(f"{srv.url}/v1/status", timeout=5) as r:
        return json.loads(r.read())["requests"]["requests"]


def submit(app, img, name="x.png", item_ref=None):
    q = f"category={PARTS}&filename={name}" + (f"&item_ref={item_ref}" if item_ref else "")
    return jcall(app, "POST", "/api/v1/inspections", q, img, [("content-type", "image/png")])


def test_edge_confident_items_never_call_the_service_and_uncertain_ones_are_decided_by_it(stack):
    app, ctx, srv = stack()
    a = submit(app, ACCEPT_IMG)[1]["inspection"]
    r = submit(app, REJECT_IMG)[1]["inspection"]
    assert (a["decision"]["outcome"], r["decision"]["outcome"]) == ("ACCEPT", "REJECT")
    assert _service_requests(srv) == 0                  # confident edge decisions made no cloud call
    u = submit(app, UNCERTAIN_IMG)[1]["inspection"]
    assert _service_requests(srv) == 1
    d = u["decision"]
    assert (d["source"], d["outcome"], d["cloud_status"]) == ("cloud", "ACCEPT", "ok")
    assert d["cloud_score"] == pytest.approx(6.0 * 50 / 255, rel=1e-6) and d["cloud_score"] <= d["thresholds"]["cloud_tau"]
    edge, cloud = u["predictions"]
    assert (edge["role"], cloud["role"]) == ("edge", "cloud") and edge["request_id"] != cloud["request_id"]
    assert cloud["model"]["version"] == "fake/serve" and cloud["model_status"] == "REGISTERED_SERVING"
    t = cloud["transport_ms"]
    assert t["round_trip"] >= t["service_handler"] > 0 and t["network_and_http_overhead"] >= 0
    assert edge["transport_ms"] is None
    assert call(app, "GET", cloud["heatmap"]["url"])[0] == 200
    lat = jcall(app, "GET", "/api/v1/stats/latency")[1]
    assert lat["cloud_call_ms"]["round_trip"]["n"] == 1 and lat["inference_ms"]["cloud"]["n"] == 1


def test_cloud_reject_from_the_service(stack):
    app, ctx, srv = stack(fake_pool(scale=100.0))       # cloud score 19.6 > tau 2.50
    d = submit(app, UNCERTAIN_IMG)[1]["inspection"]["decision"]
    assert (d["source"], d["outcome"], d["cloud_decision"]) == ("cloud", "REJECT", "reject")


def test_cloud_timeout_gives_review_and_the_late_reply_is_stored_but_not_applied(stack):
    app, ctx, srv = stack(fake_pool(delay_s=0.5), cloud_timeout_ms=100)
    v = submit(app, UNCERTAIN_IMG)[1]["inspection"]
    assert (v["decision"]["outcome"], v["decision"]["cloud_status"], v["actuation"]["command"]) == (
        "REVIEW", "timeout", "HOLD_FOR_REVIEW")
    ctx.coordinator.close(wait_for_late=True)
    v = jcall(app, "GET", f"/api/v1/inspections/{v['item_id']}")[1]
    late = [p for p in v["predictions"] if p["late"]]
    assert len(late) == 1 and late[0]["role"] == "cloud" and late[0]["transport_ms"]["round_trip"] >= 400
    assert v["decision"]["outcome"] == "REVIEW" and v["actuation"]["command"] == "HOLD_FOR_REVIEW"
    ev = [e for e in v["events"] if e["kind"] == "late_cloud_result"][0]["detail"]
    assert ev["final_decision"] == "review" and ev["cloud_would_decide"] == "accept"


def test_stopped_service_gives_review_cloud_unavailable(stack):
    app, ctx, srv = stack()
    srv.stop()
    d = submit(app, UNCERTAIN_IMG)[1]["inspection"]["decision"]
    # Windows reports a refused local connection only after about 2 s (TCP retries), later than the 500 ms wait
    assert (d["outcome"], d["cloud_status"]) in (("REVIEW", "unavailable"),) + ((("REVIEW", "timeout"),) if os.name == "nt" else ())
    s, b = jcall(app, "GET", "/api/v1/health/ready")
    assert b["status"] == "degraded" and b["checks"]["cloud_service"]["reachable"] is False


@pytest.mark.parametrize("mode", ["other_request_id", "bad_digest"])
def test_mismatched_or_corrupted_replies_are_rejected(tmp_path, mode):
    with StubInferenceService(mode=mode) as stub:
        cfg = load_config(write_config(tmp_path, cloud="http", cloud_url=stub.url), env={})
        ctx = build_context(cfg)
        try:
            v = submit(create_app(ctx), UNCERTAIN_IMG)[1]["inspection"]
            assert (v["decision"]["outcome"], v["decision"]["cloud_status"]) == ("REVIEW", "unavailable")
            assert [p["role"] for p in v["predictions"]] == ["edge"]       # nothing stored from the bad reply
            ev = [e for e in v["events"] if e["kind"] == "cloud_unavailable"][0]["detail"]["error"]
            assert ("another request id" if mode == "other_request_id" else "digest mismatch") in ev
        finally:
            ctx.close()


def test_concurrent_inspections_keep_images_scores_heatmaps_and_ids_together(stack):
    # backlog large enough that every item reaches the service (the backlog limit itself is tested in test_service)
    app, ctx, srv = stack(cloud_timeout_ms=5000, deadline_ms=10000, max_cloud_backlog=30, cloud_workers=8)
    levels = list(range(36, 66))                      # 30 distinct grey levels, all in the uncertain band
    out, errors = {}, []
    barrier = threading.Barrier(len(levels))

    def go(lv):
        barrier.wait()
        try:
            out[lv] = submit(app, grey_png(lv), f"g{lv}.png", item_ref=f"g{lv}")[1]["inspection"]
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ths = [threading.Thread(target=go, args=(lv,)) for lv in levels]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errors and len(out) == 30
    for lv, v in out.items():
        g = lv / 255
        d = v["decision"]
        assert v["filename"] == f"g{lv}.png" and v["item_ref"] == f"g{lv}"
        assert d["edge_score"] == pytest.approx(g, rel=1e-6) and d["source"] == "cloud"
        assert d["cloud_score"] == pytest.approx(6.0 * g, rel=1e-6)
        cloud = v["predictions"][1]
        it = ctx.db.item(v["item_id"])
        rec = next(r for r in it["records"] if r["role"] == "cloud")
        assert rec["record"]["image_id"] == v["item_id"] and rec["request_id"] == cloud["request_id"]
        amap = np.load(ctx.store.resolve(ctx.store.ref_from_uri(rec["heatmap_ref"])))
        assert float(amap.mean()) == pytest.approx(g, abs=2e-3)                 # this image's own heatmap
    st = ctx.db.stats()
    assert st["items"] == 30 and st["undecided"] == 0 and sum(st["actuator_commands"].values()) == 30


# ---------------------------------------------------------------------------------------------------- real models (GPU)
@pytest.mark.skipif(os.environ.get("PIAD_GPU_TESTS") != "1", reason="set PIAD_GPU_TESTS=1 (real PatchCore + EfficientAD)")
def test_real_patchcore_service_and_real_edge_reproduce_stored_scores(tmp_path):
    import csv
    from piad_ec import PROJECT_ROOT
    from piad_ec.config import dataset_root, load_yaml
    from piad_ec.inference_service.__main__ import wanted_models
    from piad_ec.inference_service.models import ModelPool, default_loader
    from piad_ec.model_registry import load_registry
    import yaml
    reg = load_registry()
    c = {"models": ["patchcore-256-v1/sim/corrected/serve-v1"], "categories": [PARTS]}
    device = os.environ.get("PIAD_INFER_DEVICE") or "cuda"         # cpu on the Windows CPU deployment
    pool = ModelPool("cloud", wanted_models(c, reg), reg, loader=default_loader(device))
    # on the CPU the original 1000 ms deadline has passed before the edge score exists (measured): use the approved
    # Windows CPU demo timing (configs/app/windows_cpu_demo.yaml) so that the cloud is consulted; GPU: unchanged
    timing = ({k: yaml.safe_load((PROJECT_ROOT / "configs/app/windows_cpu_demo.yaml").read_text(encoding="utf-8"))["pipeline"][k]
               for k in ("deadline_ms", "cloud_timeout_ms")} if device.startswith("cpu") else {})
    root = dataset_root(load_yaml("configs/dataset/piad.yaml"))

    def scores(run):
        with open(PROJECT_ROOT / "predictions" / run / "image_scores.csv", newline="") as fh:
            return {r["rel_path"]: float(r["score"]) for r in csv.DictReader(fh)
                    if r["category_key"] == PARTS and r["split"] == "test"}
    edge_s, cloud_s = scores("20261110T132615Z_07_predict"), scores("20261110T172248Z_17_patchcore_variants")
    uncertain = [r for r in sorted(edge_s) if 0.1372 < edge_s[r] <= 0.2562][:3]
    with Served(service(pool)) as srv:
        assert pool.models[PARTS].self_check["status"] == "ok"
        cfg = load_config(write_config(tmp_path, edge="local", cloud="http", cloud_url=srv.url, **timing), env={})
        ctx = build_context(cfg)
        try:
            app = create_app(ctx)
            for rel in uncertain:
                v = submit(app, (root / rel).read_bytes(), rel.split("/")[-1])[1]["inspection"]
                d = v["decision"]
                assert d["source"] == "cloud" and d["edge_score"] == pytest.approx(edge_s[rel], rel=1e-4)
                assert d["cloud_score"] == pytest.approx(cloud_s[rel], rel=1e-5)
                assert v["predictions"][1]["model"]["version"] == "patchcore-256-v1/sim/corrected/serve-v1"
        finally:
            ctx.close()
