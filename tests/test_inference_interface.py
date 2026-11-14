"""Common prediction interface: schema/validator consistency, record rules, heatmap references, single-image
predictor statuses, finalize-once ledger (late cloud results never overwrite)."""
import json
from pathlib import Path

import numpy as np
import pytest

from piad_ec.inference import record as rec
from piad_ec.inference.ledger import AlreadyFinal, DecisionLedger
from piad_ec.inference.predictor import HeatmapStore, SingleImagePredictor
from piad_ec.predict.interface import ImagePrediction

MODEL = {"name": "efficientad", "version": "efficientad-s-256-pilot", "checkpoint_sha256": "a" * 64, "config_sha256": "b" * 64}


def _ok(**kw):
    base = dict(image_id="cam0-000001", role="edge", model=MODEL, category_key="Real/IL/11Filter", device="cuda:test",
                received_utc=rec.utc_now(), status="ok", score=1.5,
                timing_ms={"decode": 1, "preprocess": 1, "inference": 2, "postprocess": 0.5, "total": 4.5})
    return rec.make_record(**{**base, **kw})


def test_schema_file_and_validator_agree_on_fields():
    s = rec.load_schema()
    r = _ok()
    assert set(s["required"]) == set(r) == set(s["properties"])
    assert set(s["properties"]["timing_ms"]["required"]) == set(rec.TIMING_KEYS)
    assert s["properties"]["status"]["enum"] == list(rec.STATUSES)
    assert set(s["properties"]["model"]["required"]) == set(MODEL)


def test_unique_request_ids_and_model_provenance():
    ids = {_ok()["request_id"] for _ in range(200)}
    assert len(ids) == 200
    with pytest.raises(rec.RecordError):
        _ok(model={**MODEL, "checkpoint_sha256": "short"})


def test_status_rules_errors_timeouts_and_embedded_heatmaps():
    with pytest.raises(rec.RecordError, match="requires a score"):
        _ok(score=None)
    with pytest.raises(rec.RecordError, match="requires score = null"):
        _ok(status="timeout", error=None)
    t = _ok(status="timeout", score=None, error={"code": "deadline_exceeded", "message": "x", "retryable": False})
    assert t["status"] == "timeout" and t["score"] is None
    with pytest.raises(rec.RecordError, match="never embedded"):
        _ok(heatmap={"data": [[0.1, 0.2]]})
    with pytest.raises(rec.RecordError):
        _ok(score=float("nan"))
    r = _ok()
    r["extra"] = 1
    with pytest.raises(rec.RecordError, match="unknown field"):
        rec.validate_record(r)
    assert json.loads(json.dumps(_ok()))["schema"] == rec.SCHEMA_ID


class _Fake:
    name = "fake"

    def __init__(self, mode="ok", ms=3.0):
        self.mode, self.ms = mode, ms

    def timed_single(self, path):
        if self.mode == "missing":
            raise FileNotFoundError(path)
        if self.mode == "boom":
            raise RuntimeError("cuda error")
        amap = np.full((8, 8), np.nan if self.mode == "nan" else 0.5, dtype=np.float32)
        return ImagePrediction(Path(path), 0.7, amap), {"decode": 1.0, "preprocess": 0.5, "inference": self.ms,
                                                         "postprocess": 0.1, "total": 1.6 + self.ms}


def _pred(tmp_path, adapter, **kw):
    return SingleImagePredictor(adapter, role="cloud", model_version="patchcore-256-v1/real/corrected",
                                checkpoint_sha256="c" * 64, config_sha256="d" * 64, category_key="Real/IL/11Filter",
                                device="cuda:test", heatmaps=HeatmapStore(tmp_path / "hm"), **kw)


def test_predictor_ok_writes_heatmap_reference(tmp_path):
    r = _pred(tmp_path, _Fake()).predict(tmp_path / "x.png", "img-1")
    assert r["status"] == "ok" and r["heatmap"]["uri"].startswith("file://") and r["heatmap"]["dtype"] == "float16"
    from urllib.parse import urlparse
    from urllib.request import url2pathname                   # file URI -> path (Linux: unchanged; Windows: drive)
    assert np.load(Path(url2pathname(urlparse(r["heatmap"]["uri"]).path))).shape == (8, 8)
    assert {"preprocess", "inference", "postprocess"} <= set(r["timing_ms"])


@pytest.mark.parametrize("mode,status,code", [("missing", "rejected_input", "unreadable_image"),
                                              ("boom", "error", "inference_exception"),
                                              ("nan", "error", "non_finite_output")])
def test_predictor_failures_are_explicit(tmp_path, mode, status, code):
    r = _pred(tmp_path, _Fake(mode)).predict(tmp_path / "x.png", "img-1")
    assert r["status"] == status and r["error"]["code"] == code and r["score"] is None and r["heatmap"] is None


def test_predictor_timeout(tmp_path):
    r = _pred(tmp_path, _Fake(ms=50), timeout_ms=10).predict(tmp_path / "x.png", "img-1", queue_ms=2.0)
    assert r["status"] == "timeout" and r["error"]["code"] == "deadline_exceeded" and r["timing_ms"]["queue"] == 2.0


def test_ledger_one_final_decision_and_late_cloud_never_overwrites():
    led = DecisionLedger()
    edge = _ok(image_id="item-7")
    assert led.offer_result(edge, rec.utc_now())
    led.finalize("item-7", "accept", "edge_fallback", (edge["request_id"],), rec.utc_now())
    cloud = _ok(image_id="item-7", role="cloud")
    assert led.offer_result(cloud, rec.utc_now()) is False
    assert led.get("item-7").decision == "accept" and led.late_results[0]["request_id"] == cloud["request_id"]
    with pytest.raises(AlreadyFinal):
        led.finalize("item-7", "reject", "cloud", (cloud["request_id"],), rec.utc_now())
