"""Phase 6.5 analytics and exports: UTC range handling, metric definitions and denominators, percentile rules,
acquisition snapshots, historical data without snapshots, CSV exports, concurrent access and the dashboard pages."""
from __future__ import annotations

import csv
import io
import json
import threading
import time
import uuid

import pytest
import yaml

from app_helpers import (ACCEPT_IMG, PARTS, REJECT_IMG, UNCERTAIN_IMG, FakeCaptureBackend, Served, call, grey_png, jcall,
                         make_images, wait_until, write_config)
from piad_ec.app import services as S
from piad_ec.app.analytics import MIN_SAMPLES, _pct, compute
from piad_ec.app.api import create_app
from piad_ec.app.config import load_config
from piad_ec.app.context import _brightness_score, build_context
from piad_ec.service.db import normalize_utc
from piad_ec.service.inference import MockInference
from piad_ec.tools.headless_chrome import HeadlessChrome, find_chrome

FAIL_IMG = grey_png(230)          # edge mock raises for very bright images (-> no edge score)


@pytest.fixture
def made(tmp_path):
    ctxs = []

    def make(instance="an", cloud="mock", edge_fail=False, edge_latency=0.0, cloud_latency=0.0, camera=None, **acq):
        make_images(tmp_path / "imgs" / "line", [20, 50, 128, 21, 51, 129, 22, 52])
        p = write_config(tmp_path, instance=instance, cloud=cloud)
        c = yaml.safe_load(p.read_text())
        c["acquisition"].update(folder_roots={"t": str(tmp_path / "imgs")}, status_flush_s=0.1, **acq)
        p.write_text(yaml.safe_dump(c))
        mode = (lambda f: "raise" if _brightness_score(f) > 0.8 else "ok") if edge_fail else "ok"
        edge = MockInference("edge", _brightness_score, latency_s=edge_latency, mode=mode, name="mock-edge")
        cl = MockInference("cloud", lambda f: 2.0 * _brightness_score(f), latency_s=cloud_latency, name="mock-cloud") if cloud == "mock" else None
        ctx = build_context(load_config(p), edge=edge, **({"cloud": cl} if cl else {}), camera_backend_factory=camera)
        ctxs.append(ctx)
        return ctx, create_app(ctx)
    yield make
    for c in ctxs:
        c.close()


def upload(ctx, img, name="x.png"):
    return S.process_image(ctx, img, category_key=PARTS, filename=name)[0]


def set_created(ctx, item_id, utc):
    with ctx.db._lock:
        ctx.db._con.execute("UPDATE items SET created_utc = ? WHERE item_id = ?", (utc, item_id))


def data_rows(text):
    return list(csv.reader(line for line in io.StringIO(text) if not line.startswith("#")))


# ---------------------------------------------------------------------------------------------------- time ranges
def test_range_bounds_are_normalised_to_stored_utc():
    assert normalize_utc("2026-11-12T10:00:00Z") == "2026-11-12T10:00:00+00:00"
    assert normalize_utc("2026-11-12T12:00:00+02:00") == "2026-11-12T10:00:00+00:00"
    assert normalize_utc("2026-11-12T05:30:00-04:30") == "2026-11-12T10:00:00+00:00"
    assert normalize_utc("2026-11-12T10:00:00.250Z") == "2026-11-12T10:00:00.250000+00:00"
    assert normalize_utc("2026-11-12T10:00:00") == "2026-11-12T10:00:00+00:00"      # no offset: UTC
    assert normalize_utc(None) is None and normalize_utc("") is None
    for bad in ("yesterday", "2026-13-01", "12/11/2026"):
        with pytest.raises(ValueError):
            normalize_utc(bad)


def test_ranges_are_half_open_and_correct_across_formats_and_offsets(made):
    ctx, app = made()
    ids = [upload(ctx, ACCEPT_IMG, f"t{i}.png") for i in range(4)]
    for i, t in zip(ids, ("2026-11-12T09:59:59.999999+00:00", "2026-11-12T10:00:00+00:00",
                          "2026-11-12T10:00:00.500000+00:00", "2026-11-12T11:00:00+00:00")):
        set_created(ctx, i, t)
    want = {ids[1], ids[2]}                                    # [10:00, 11:00)
    for since, until in (("2026-11-12T10:00:00Z", "2026-11-12T11:00:00Z"),
                         ("2026-11-12T12:00:00+02:00", "2026-11-12T13:00:00+02:00"),
                         ("2026-11-12T10:00:00", "2026-11-12T11:00:00"),
                         ("2026-11-12T10:00:00.000Z", "2026-11-12T11:00:00.000Z")):   # the browser's toISOString()
        s, b = jcall(app, "GET", "/api/v1/inspections", f"since={since.replace('+', '%2B')}&until={until.replace('+', '%2B')}")
        assert s == 200 and {x["item_id"] for x in b["items"]} == want, (since, b["total"])
        a = compute(ctx, since=since, until=until)
        assert a["quality"]["inspections"] == 2 and a["range"]["since"] == "2026-11-12T10:00:00+00:00"
    assert jcall(app, "GET", "/api/v1/inspections", "since=tomorrow")[1]["error"]["code"] == "invalid_time"
    s, e = jcall(app, "GET", "/api/v1/analytics", "since=2026-11-12T11:00:00Z&until=2026-11-12T10:00:00Z")
    assert s == 422 and e["error"]["code"] == "invalid_range"
    s, t = jcall(app, "GET", "/api/v1/analytics", "since=2026-11-12T00:00:00Z&until=2026-11-13T00:00:00Z&bucket=hour")
    hours = {b["bucket"]: b["total"] for b in t["trend"]["series"]}
    assert len(hours) == 24 and hours["2026-11-12T09"] == 1 and hours["2026-11-12T10"] == 2 and hours["2026-11-12T11"] == 1
    s, d = jcall(app, "GET", "/api/v1/analytics", "since=2026-11-12T00:00:00Z&until=2026-11-13T00:00:00Z&bucket=day")
    assert [b["bucket"] for b in d["trend"]["series"]] == ["2026-11-12"] and d["trend"]["series"][0]["total"] == 4


def test_latency_endpoints_honour_the_range(made):
    """The Phase 6.4 overview showed all-time inference latency; now every latency follows the range."""
    ctx, app = made()
    old = [upload(ctx, UNCERTAIN_IMG, f"o{i}.png") for i in range(3)]
    for i in old:
        set_created(ctx, i, "2026-01-01T00:00:00+00:00")
    upload(ctx, UNCERTAIN_IMG, "new.png")
    a_all, a_new = compute(ctx), compute(ctx, since="2026-06-01T00:00:00Z")
    assert a_all["latency_ms"]["edge_inference"]["n"] == 4 and a_new["latency_ms"]["edge_inference"]["n"] == 1
    assert a_new["latency_ms"]["cloud_inference"]["n"] == 1 and a_new["latency_ms"]["decision_all"]["n"] == 1
    s, l_ = jcall(app, "GET", "/api/v1/stats/latency", "since=2026-06-01T00:00:00Z")
    assert l_["inference_ms"]["edge"]["n"] == 1 and l_["inference_ms"]["cloud"]["n"] == 1


# ---------------------------------------------------------------------------------------------------- definitions
def test_empty_dataset_reports_no_data_instead_of_zero_rates(made):
    ctx, app = made()
    s, a = jcall(app, "GET", "/api/v1/analytics")
    q = a["quality"]
    assert s == 200 and q["inspections"] == 0 and q["decided"] == 0
    for k in ("defect_rate", "acceptance_rate", "review_share", "system_failure_share", "escalation_rate", "edge_only_rate"):
        assert q[k]["value"] is None and q[k]["no_data"] is True and q[k]["denominator"] == 0
    for v in a["latency_ms"].values():
        assert v["n"] == 0 and v["median"] is None and v["p95"] is None and v["p99"] is None and v["max"] is None
    assert a["trend"]["series"] == [] or all(b["total"] == 0 for b in a["trend"]["series"])
    rows = data_rows(call(app, "GET", "/api/v1/exports/analytics.csv")[2].decode())
    by = {r[1]: r for r in rows[1:]}
    assert by["defect_rate"][2] == "" and by["defect_rate"][4] == "0"     # no value, denominator 0
    assert by["decision_all_median"][2] == "insufficient samples" and by["decision_all_median"][5] == "0"


def test_metric_denominators_keep_review_and_system_failures_out_of_defects(made):
    ctx, app = made(cloud="none", edge_fail=True)               # no cloud: uncertain -> REVIEW; edge failure -> SYSTEM FAILURE
    for img in (ACCEPT_IMG, ACCEPT_IMG, ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG, UNCERTAIN_IMG, FAIL_IMG):
        upload(ctx, img)
    a = compute(ctx)
    q = a["quality"]
    assert q["outcomes"] == {"ACCEPT": 3, "REVIEW": 2, "REJECT": 1, "SYSTEM_FAILURE": 1} and q["inspections"] == 7
    assert (q["defect_rate"]["numerator"], q["defect_rate"]["denominator"]) == (1, 4) and q["defect_rate"]["value"] == 0.25
    assert (q["acceptance_rate"]["numerator"], q["acceptance_rate"]["denominator"]) == (3, 4)
    assert (q["review_share"]["numerator"], q["review_share"]["denominator"]) == (2, 7)
    assert (q["system_failure_share"]["numerator"], q["system_failure_share"]["denominator"]) == (1, 7)
    assert (q["escalation_rate"]["numerator"], q["escalation_rate"]["denominator"]) == (3, 7)
    assert (q["edge_only_rate"]["numerator"], q["edge_only_rate"]["denominator"]) == (4, 7)
    assert "REVIEW and SYSTEM_FAILURE are excluded" in q["acceptance_rate"]["definition"]
    assert a["reliability"]["system_failures"] == 1 and "accuracy" in a["not_reported"]
    assert not any(k in json.dumps(a).lower() for k in ('"precision"', '"recall"', '"f1"', '"accuracy":'))
    src = {r["source_type"]: r for r in a["by_source"]}
    assert src["api_upload"]["inspections"] == 7 and src["api_upload"]["defect_rate"]["denominator"] == 4


def test_percentiles_are_withheld_below_the_minimum_sample_counts():
    assert MIN_SAMPLES == {"median": 5, "p95": 20, "p99": 100}
    for n, have in ((0, set()), (4, set()), (5, {"median"}), (19, {"median"}), (20, {"median", "p95"}),
                    (99, {"median", "p95"}), (100, {"median", "p95", "p99"})):
        s = _pct(list(range(1, n + 1)))
        assert s["n"] == n and {k for k in ("median", "p95", "p99") if s[k] is not None} == have, n
        assert set(s["insufficient"]) == {"median", "p95", "p99"} - have
    s = _pct(list(range(1, 101)))
    assert s["median"] == pytest.approx(50.5) and s["p99"] == pytest.approx(99.01) and s["max"] == 100
    assert _pct([None, 1.0, 2.0])["n"] == 2                      # missing values are not samples


# ---------------------------------------------------------------------------------------------------- acquisition snapshots
def _session(ctx, source, start, stop, counters=None, state="stopped"):
    sid = str(uuid.uuid4())
    ctx.db.create_session(session_id=sid, source_type=source, category_key=PARTS, policy_id="p", config={})
    with ctx.db._lock:
        ctx.db._con.execute("UPDATE sessions SET state = ?, created_utc = ?, started_utc = ?, stopped_utc = ?, "
                            "counters_json = ? WHERE session_id = ?",
                            (state, start, start, stop, json.dumps(counters or {}), sid))
    return sid


def _snap(ctx, sid, source, utc, dropped, waits=0, captured=0):
    detail = {"session_id": sid, "source_type": source, "captured": captured, "dropped": dropped, "cancelled": 0,
              "read_failed": 0, "frozen_frames": 0, "backpressure_waits": waits, "backpressure_ms": waits * 10.0}
    with ctx.db._lock:
        ctx.db._con.execute("INSERT INTO events (item_id, kind, detail_json, utc) VALUES (NULL, 'acquisition_snapshot', ?, ?)",
                            (json.dumps(detail), utc))


def test_snapshot_differences_give_range_totals_without_double_counting(made):
    ctx, app = made()
    T = "2026-11-12T10:00:{:02d}+00:00"
    cam = _session(ctx, "browser_camera", T.format(0), T.format(30))
    for t, d, c in ((0, 0, 0), (10, 3, 20), (20, 7, 40), (30, 12, 60)):
        _snap(ctx, cam, "browser_camera", T.format(t), d, captured=c)
    fold = _session(ctx, "folder", T.format(5), T.format(25))
    for t, w in ((5, 0), (12, 4), (25, 9)):
        _snap(ctx, fold, "folder", T.format(t), 0, waits=w)
    old = _session(ctx, "device_camera", T.format(1), T.format(29),
                   counters={"counters": {"dropped": 5, "captured": 50}})        # pre-6.5: no snapshots, no queue figures

    def acq(since=None, until=None):
        return compute(ctx, since=since, until=until)["acquisition"]
    full = acq()["date_range_split"]
    assert full["camera_frames_dropped"] == 12 and full["camera_frames_captured"] == 60 and full["backpressure_waits"] == 9
    mid = acq("2026-11-12T10:00:15Z", "2026-11-12T10:00:25Z")["date_range_split"]
    assert mid["camera_frames_dropped"] == 7 - 3 and mid["camera_frames_captured"] == 20     # snapshots at 10 s and 20 s
    assert mid["backpressure_waits"] == 4 - 4                                                # 12 s -> before 25 s: 4
    tail = acq("2026-11-12T10:00:15Z")["date_range_split"]
    assert tail["camera_frames_dropped"] == 12 - 3 and tail["backpressure_waits"] == 9 - 4
    parts = [acq(f"2026-11-12T10:00:{a:02d}Z", f"2026-11-12T10:00:{b:02d}Z")["date_range_split"]["camera_frames_dropped"]
             for a, b in ((0, 11), (11, 21), (21, 59))]
    assert parts == [3, 4, 5] and sum(parts) == 12                                            # additive, no double count
    un = acq()["not_date_range_split"]
    assert [u["session_id"] for u in un] == [old] and un[0]["dropped"] == 5
    assert un[0]["backpressure_waits"] is None and "not date-range split" in un[0]["note"]   # unavailable, not zero
    assert acq("2026-11-12T11:00:00Z")["date_range_split"]["sessions"] == 0
    csv_rows = data_rows(call(app, "GET", "/api/v1/exports/analytics.csv")[2].decode())
    by = {r[1]: r for r in csv_rows[1:]}
    assert by[f"{old}_backpressure_waits"][2] == "unavailable" and by[f"{old}_dropped"][2] == "5"
    assert by["camera_frames_dropped"][2] == "12" and "~1 s" in by["camera_frames_dropped"][7]


def test_live_sessions_write_snapshots_that_match_their_counters(made):
    ctx, app = made(cloud_latency=0.3, camera=lambda: FakeCaptureBackend(level=50), edge_latency=0.0)
    s, v = jcall(app, "POST", "/api/v1/sessions", body=json.dumps({"source_type": "device_camera", "category": PARTS,
                 "config": {"interval_ms": 50, "queue_capacity": 2}, "start": True}).encode())
    time.sleep(1.5)
    v = jcall(app, "POST", f"/api/v1/sessions/{v['session_id']}/stop")[1]
    snaps = [e for e in ctx.db.events_of_kind("acquisition_snapshot") if e["detail"]["session_id"] == v["session_id"]]
    assert snaps[0]["detail"]["dropped"] == 0 and snaps[-1]["detail"]["dropped"] == v["counters"]["dropped"] > 0
    assert all(a["detail"]["dropped"] <= b["detail"]["dropped"] for a, b in zip(snaps, snaps[1:]))   # cumulative
    d = compute(ctx)["acquisition"]["date_range_split"]
    assert d["camera_frames_dropped"] == v["counters"]["dropped"] and d["camera_frames_captured"] == v["counters"]["captured"]
    ctx2, app2 = made(instance="bp", edge_latency=0.03)
    s, f = jcall(app2, "POST", "/api/v1/sessions", body=json.dumps({"source_type": "folder", "category": PARTS,
                 "config": {"root": "t", "path": "line", "interval_ms": 0, "queue_capacity": 2}, "start": True}).encode())
    f = wait_until(lambda: (x := jcall(app2, "GET", f"/api/v1/sessions/{f['session_id']}")[1])["state"] == "completed" and x, 20)
    d2 = compute(ctx2)["acquisition"]["date_range_split"]
    assert d2["backpressure_waits"] == f["queue"]["backpressure_waits"] > 0 and d2["frames_dropped_all_sources"] == 0


# ---------------------------------------------------------------------------------------------------- exports
def test_inspection_csv_export_matches_the_filters_and_hides_internal_paths(made, tmp_path):
    ctx, app = made()
    ids = {n: upload(ctx, img, n) for n, img in (("a.png", ACCEPT_IMG), ("r.png", REJECT_IMG), ("u.png", UNCERTAIN_IMG))}
    s, h, b = call(app, "GET", "/api/v1/exports/inspections.csv", "outcome=ACCEPT")
    text = b.decode()
    assert s == 200 and h["content-type"].startswith("text/csv") and "attachment" in h["content-disposition"]
    assert text.startswith("# report: PIAD edge-cloud inspection history export") and "# filters:" in text
    rows = data_rows(text)
    hdr, body = rows[0], rows[1:]
    assert len(body) == 2 and {r[hdr.index("item_id")] for r in body} == {ids["a.png"], ids["u.png"]}
    r = {k: v for k, v in zip(hdr, next(x for x in body if x[hdr.index("item_id")] == ids["u.png"]))}
    d = ctx.db.decision(ids["u.png"])
    assert r["outcome"] == "ACCEPT" and r["decided_by"] == "cloud" and r["route_state"] == "uncertain"
    assert float(r["edge_score"]) == pytest.approx(d["edge_score"]) and float(r["cloud_score"]) == pytest.approx(d["cloud_score"])
    assert r["edge_model_version"] == "mock-edge-v0 (MOCK)" and r["cloud_model_version"] == "mock-cloud-v0 (MOCK)"
    assert float(r["threshold_cloud_tau"]) == pytest.approx(d["thresholds"]["cloud_tau"]) and r["policy_id"] == "demo-parts-v1"
    assert r["actuator_command"] == "PASS" and r["actuator_simulated"] == "true" and r["created_utc"].endswith("+00:00")
    for leak in (str(tmp_path), "/home/", "file:", "inference-service://", "heatmaps/", "images/"):
        assert leak not in text
    plain = call(app, "GET", "/api/v1/exports/inspections.csv", "preamble=false&escalated=true")[2].decode()
    assert not plain.startswith("#") and len(list(csv.reader(io.StringIO(plain)))) == 2
    assert call(app, "GET", "/api/v1/exports/inspections.csv", "since=never")[0] == 422


def test_analytics_csv_carries_definitions_denominators_and_configuration(made):
    ctx, app = made()
    for img in (ACCEPT_IMG, ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG):
        upload(ctx, img)
    s, h, b = call(app, "GET", "/api/v1/exports/analytics.csv", "since=2026-01-01T00:00:00Z")
    text = b.decode()
    assert s == 200 and "piad_analytics_" in h["content-disposition"]
    pre = [line for line in text.splitlines() if line.startswith("#")]
    assert any("range_utc: [2026-01-01T00:00:00+00:00, now)" in line for line in pre)
    assert any(line.startswith("# model_versions:") and "edge=mock-edge-v0 (MOCK)" in line and "cloud=mock-cloud-v0 (MOCK)" in line for line in pre)
    assert any("routing_recorded: Sim/CL/Parts=demo-parts-v1 (demo)" in line and "cloud_tau" in line for line in pre)
    rows = data_rows(text)
    assert rows[0] == ["section", "metric", "value", "numerator", "denominator", "n", "unit", "definition"]
    by = {r[1]: r for r in rows[1:]}
    assert by["defect_rate"][2:5] == ["0.25", "1", "4"] and "REJECT / (ACCEPT + REJECT)" in by["defect_rate"][7]
    assert by["acceptance_rate"][2:5] == ["0.75", "3", "4"]
    assert by["decision_all_median"][2] == "insufficient samples" and by["decision_all_median"][5] == "4"
    assert by["decision_all_max"][2] != "" and by["outcome_REVIEW"][2] == "0"
    assert all(len(r) == 8 for r in rows)


def test_session_summary_downloads(made, tmp_path):
    ctx, app = made()
    s, v = jcall(app, "POST", "/api/v1/sessions", body=json.dumps({"source_type": "folder", "category": PARTS,
                 "config": {"root": "t", "path": "line", "interval_ms": 0}, "start": True}).encode())
    sid = v["session_id"]
    wait_until(lambda: jcall(app, "GET", f"/api/v1/sessions/{sid}")[1]["state"] == "completed", 15)
    s, j = jcall(app, "GET", f"/api/v1/sessions/{sid}/summary")
    q = j["analytics"]["quality"]
    assert s == 200 and j["session"]["session_id"] == sid and q["inspections"] == 8 and q["decided"] == 8
    assert j["session"]["config"]["root"] == "t" and j["analytics"]["configuration"]["model_versions"]
    s, h, b = call(app, "GET", f"/api/v1/sessions/{sid}/summary.csv")
    text = b.decode()
    rows = data_rows(text)
    by = {(r[0], r[1]): r for r in rows[1:]}
    assert s == 200 and by[("counters", "processed")][2] == "8" and by[("quality", "defect_rate")][4] == str(q["defect_rate"]["denominator"])
    assert ("latency_ms", "decision_all_p95") in by and by[("latency_ms", "decision_all_p95")][2] == "insufficient samples"
    assert str(tmp_path) not in text and str(tmp_path) not in json.dumps(j)
    assert call(app, "GET", f"/api/v1/sessions/{uuid.uuid4()}/summary")[0] == 404


# ---------------------------------------------------------------------------------------------------- concurrency
def test_analytics_and_exports_are_consistent_under_concurrent_writes(made):
    ctx, app = made()
    errors, done = [], threading.Event()

    def writer(k):
        try:
            for i in range(15):
                upload(ctx, (ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG)[(k + i) % 3], f"w{k}_{i}.png")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def reader():
        try:
            while not done.is_set():
                a = compute(ctx)
                q = a["quality"]
                assert sum(q["outcomes"].values()) == q["decided"] <= q["inspections"]
                assert q["defect_rate"]["denominator"] == q["outcomes"]["ACCEPT"] + q["outcomes"]["REJECT"]
                text = call(app, "GET", "/api/v1/exports/inspections.csv", "preamble=false")[2].decode()
                assert all(len(r) == len(data_rows(text)[0]) for r in data_rows(text))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ws = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
    rs = [threading.Thread(target=reader) for _ in range(3)]
    [t.start() for t in ws + rs]
    [t.join() for t in ws]
    done.set()
    [t.join() for t in rs]
    assert not errors, errors[:2]
    q = compute(ctx)["quality"]
    assert q["inspections"] == q["decided"] == 60 and q["outcomes"]["REJECT"] == 20


# ---------------------------------------------------------------------------------------------------- pages
@pytest.mark.skipif(find_chrome() is None, reason="Chrome not installed")
def test_overview_shows_definitions_sample_counts_and_working_exports(made):
    ctx, app = made()
    for img in (ACCEPT_IMG, ACCEPT_IMG, ACCEPT_IMG, REJECT_IMG, UNCERTAIN_IMG, ACCEPT_IMG):
        upload(ctx, img)
    old = upload(ctx, REJECT_IMG, "old.png")
    set_created(ctx, old, "2026-01-01T12:00:00+00:00")
    with Served(app) as srv, HeadlessChrome() as c:
        c.open(f"{srv.url}/app/#/overview?range=all")
        c.wait_for("document.getElementById('ov-total') && document.getElementById('ov-total').textContent === '7'", timeout=20)
        assert "2 / 7" in c.text("ov-defect-rate") and "5 / 7" in c.text("ov-acceptance-rate")
        assert "Acceptance rate among decided inspections" in c.text("ov-acceptance-rate")
        lat = c.eval("Object.fromEntries([...document.querySelectorAll('#ov-latency tr[data-metric]')].map(r => [r.dataset.metric, [...r.cells].map(x => x.textContent)]))")
        assert lat["decision_all"][1] == "7" and lat["decision_all"][2] != "Insufficient samples" and lat["decision_all"][3] == "Insufficient samples"
        assert lat["cloud_inference"][1] == "1" and lat["cloud_inference"][2] == "Insufficient samples"
        assert "REJECT / (ACCEPT + REJECT)" in c.eval("document.getElementById('ov-definitions').textContent")
        first = c.eval("fetch(document.getElementById('ov-export-analytics').href).then(r => r.text()).then(t => t.split('\\n').find(l => !l.startsWith('#')))")
        assert first == "section,metric,value,numerator,denominator,n,unit,definition"
        # custom range: only the January inspection
        c.set_value("ov-range", "custom")
        c.eval("document.getElementById('ov-since').value = '2026-01-01T00:00'; document.getElementById('ov-until').value = '2026-01-02T00:00'")
        c.click("ov-apply")
        c.wait_for("document.getElementById('ov-total') && document.getElementById('ov-total').textContent === '1'", timeout=15)
        assert "1 / 1" in c.text("ov-defect-rate") and "2026-01-01" in c.text("ov-rangeline")
        href = c.eval("document.getElementById('ov-export-inspections').href")
        assert "since=2026-01-01T00%3A00%3A00.000Z" in href and "until=2026-01-02" in href
        n = c.eval("fetch(document.getElementById('ov-export-inspections').href + '&preamble=false').then(r => r.text()).then(t => t.trim().split('\\n').length)")
        assert n == 2                                                                   # header + the January row
        c.eval("location.hash = '#/history'")
        c.wait_for("!!document.getElementById('f-outcome')")
        c.set_value("f-outcome", "REJECT")
        c.click("f-apply")
        c.wait_for("document.getElementById('hist-export').href.includes('outcome=REJECT')")
        rows = c.eval("fetch(document.getElementById('hist-export').href + '&preamble=false').then(r => r.text()).then(t => t.trim().split('\\n').length)")
        assert rows == 3                                                                # header + 2 REJECT
        assert not [e for e in c.events if e.get("method") == "Runtime.exceptionThrown"]
