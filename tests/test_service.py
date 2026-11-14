"""Service skeleton: explicit routing states, escalation within the remaining deadline, edge fallback, late results
logged but never applied, duplicate / concurrent submissions, cloud backlog limits, invalid model outputs, system
failures kept apart from model rejects, exactly one decision and at most one actuation per item, history API
(framework-agnostic handlers, stdlib WSGI and FastAPI)."""
import asyncio
import io
import json
import random
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from piad_ec.inference.record import validate_record
from piad_ec.service.api import create_app
from piad_ec.service.coordinator import DecisionCoordinator, check_output
from piad_ec.service.db import DecisionExists, InspectionDB
from piad_ec.service.history_api import HistoryAPI, make_wsgi_app
from piad_ec.service.inference import MockInference
from piad_ec.service.policy import RouteState, RoutingPolicy
from piad_ec.service.ports import ActuationResult, Actuator, Frame, ImageSource, Inference, SourceUnavailable
from piad_ec.service.sources import FolderReplaySource, LoggingActuator, WebcamSource

# Most tests below exercise the configurable edge-fallback option explicitly; REVIEW (the default since Phase 6.1)
# is tested separately with REVIEW_POLICY.
POLICY = RoutingPolicy(policy_id="test-v0", status="demo", normal_at_or_below=0.3, anomaly_above=0.8, cloud_tau=1.0,
                       threshold_set_id="test", on_uncertain_without_cloud="edge_fallback")
REVIEW_POLICY = RoutingPolicy(policy_id="test-review-v0", status="demo", normal_at_or_below=0.3, anomaly_above=0.8,
                              cloud_tau=1.0, threshold_set_id="test")
INVALID_MODES = ("missing_score", "non_finite", "wrong_item", "wrong_role", "missing_field", "not_a_record")


def frame(score_edge, score_cloud=0.0, deadline_ms=None, name="x.png", item_ref=None, captured_ago_ms=None):
    cap = None if captured_ago_ms is None else time.monotonic() - captured_ago_ms / 1e3
    return Frame(Path(name), "2026-11-12T00:00:00+00:00", "Real/IL/11Filter", f"{name}|{score_edge}|{score_cloud}",
                 deadline_ms, item_ref=item_ref, capture_monotonic=cap)


def edge_mock(**kw):
    return MockInference("edge", lambda f: float(f.source_ref.split("|")[1]), **kw)


def cloud_mock(**kw):
    return MockInference("cloud", lambda f: float(f.source_ref.split("|")[2]), **kw)


class CountingActuator(LoggingActuator):
    def per_item(self) -> dict:
        out: dict = {}
        for item_id, _ in self.commands:
            out[item_id] = out.get(item_id, 0) + 1
        return out


def make(cloud=None, edge=None, timeout_ms=200.0, actuator=None, policy=POLICY, **kw):
    db = InspectionDB()
    act = actuator or CountingActuator()
    c = DecisionCoordinator(edge or edge_mock(), cloud, policy, db, act, cloud_timeout_ms=timeout_ms, **kw)
    return c, db, act


def events(db, item_id):
    return [e["kind"] for e in db.item(item_id)["events"]]


# ---------------------------------------------------------------------------------------------------- interfaces
def test_ports_are_satisfied_by_the_implementations():
    assert isinstance(edge_mock(), Inference) and isinstance(LoggingActuator(), Actuator)
    assert isinstance(FolderReplaySource([], "c"), ImageSource)
    with pytest.raises(SourceUnavailable):
        WebcamSource(0)
    assert ActuationResult(True).ok


def test_folder_replay_yields_frames_with_item_refs_and_capture_time(tmp_path):
    src = FolderReplaySource([tmp_path / "a.png", tmp_path / "b.png"], "Sim/CL/Parts", deadline_ms=300)
    a, b, c = src.next_frame(), src.next_frame(), src.next_frame()
    assert (a.source_ref, b.source_ref, c) == ("a.png", "b.png", None) and a.deadline_ms == 300
    assert a.item_ref != b.item_ref and a.capture_monotonic <= b.capture_monotonic <= time.monotonic()


# ---------------------------------------------------------------------------------------------------- routing policy
def test_routing_policy_has_explicit_states_and_validates_its_configuration():
    assert [POLICY.route(s) for s in (0.3, 0.31, 0.8, 0.81, None, float("nan"))] == [
        RouteState.CONFIDENT_NORMAL, RouteState.UNCERTAIN, RouteState.UNCERTAIN, RouteState.CONFIDENT_ANOMALY,
        RouteState.NO_EDGE_SCORE, RouteState.NO_EDGE_SCORE]
    assert POLICY.thresholds()["fallback_tau"] == 0.3  # default edge fallback: every uncertain item is rejected
    for bad in ({"status": "production"}, {"on_system_failure": "ignore"}, {"anomaly_above": 0.1}):
        with pytest.raises(ValueError):
            RoutingPolicy(**{**POLICY.__dict__, **bad})


def test_confident_edge_decisions_do_not_call_the_cloud_and_record_the_trace():
    cloud = cloud_mock()
    c, db, act = make(cloud)
    r1, r2 = c.process(frame(0.1)), c.process(frame(2.0))
    assert (r1.decision, r1.route_state, r2.decision, r2.route_state) == (
        "accept", "confident_normal", "reject", "confident_anomaly")
    assert cloud.calls == 0 and not r1.escalated and r1.basis == r2.basis == "model"
    d = db.decision(r2.item_id)
    assert (d["edge_score"], d["edge_status"], d["cloud_status"], d["policy_id"], d["policy_status"]) == (
        2.0, "ok", "not_called", "test-v0", "demo")
    assert d["thresholds"] == POLICY.thresholds() and d["reason"] == "edge_confident_anomaly"
    c.close()


# ---------------------------------------------------------------------------------------------------- escalation
def test_genuine_edge_uncertainty_escalates_and_cloud_decides_before_the_deadline():
    cloud = cloud_mock(latency_s=0.01)
    c, db, act = make(cloud, timeout_ms=1000)
    r = c.process(frame(0.5, 1.7, deadline_ms=500))
    assert (r.decision, r.source, r.route_state, r.escalated, r.deadline_met) == ("reject", "cloud", "uncertain", True, True)
    assert cloud.calls == 1
    d = db.decision(r.item_id)
    assert (d["edge_score"], d["cloud_score"], d["cloud_status"], d["cloud_decision"], d["basis"]) == (
        0.5, 1.7, "ok", "reject", "model")
    assert 0 <= d["time_left_ms"] <= 500 and d["deadline_met"] is True
    it = db.item(r.item_id)
    assert [x["role"] for x in it["records"]] == ["edge", "cloud"] and not any(x["late"] for x in it["records"])
    assert d["request_ids"] == [x["request_id"] for x in it["records"]]
    c.close()


def test_cloud_timeout_gives_edge_fallback():
    c, db, act = make(cloud_mock(latency_s=0.3), timeout_ms=30)
    r = c.process(frame(0.5, 0.0))
    assert (r.decision, r.source, r.basis, r.reason) == ("reject", "edge_fallback", "model_fallback",
                                                         "edge_fallback:cloud_timeout")
    assert db.decision(r.item_id)["cloud_status"] == "timeout"
    c.close()


def test_wait_is_bounded_by_the_remaining_deadline_not_only_the_cloud_timeout():
    cloud = cloud_mock(latency_s=0.5)
    c, db, act = make(cloud, timeout_ms=5000, actuation_margin_ms=10)
    t = time.monotonic()
    r = c.process(frame(0.5, deadline_ms=120, captured_ago_ms=40))   # 120 - 40 - 10 = 70 ms left at most
    took = (time.monotonic() - t) * 1e3
    assert r.reason == "edge_fallback:cloud_timeout" and took < 200 and r.deadline_met is True
    # captured long ago: the deadline has passed before escalation -> no cloud call at all, deadline recorded as missed
    r2 = c.process(frame(0.5, deadline_ms=120, captured_ago_ms=200))
    assert r2.reason == "edge_fallback:no_time_for_cloud" and r2.deadline_met is False and cloud.calls == 1
    assert db.decision(r2.item_id)["cloud_status"] == "skipped_no_time" and db.stats()["deadline_missed"] == 1
    c.close()


def test_deadline_consumed_by_a_slow_edge_leaves_no_time_for_cloud():
    cloud = cloud_mock()
    c, db, act = make(cloud, edge=edge_mock(latency_s=0.05), timeout_ms=1000)
    r = c.process(frame(0.5, deadline_ms=20))
    assert r.reason == "edge_fallback:no_time_for_cloud" and cloud.calls == 0 and r.deadline_met is False
    c.close()


def test_cloud_failure_or_absence_gives_edge_fallback():
    for mode, reason in (("raise", "edge_fallback:cloud_unavailable"),
                         ("error", "edge_fallback:cloud_invalid_output:status_error")):
        c, db, act = make(cloud_mock(mode=mode))
        r = c.process(frame(0.5))
        assert (r.decision, r.source, r.basis, r.reason) == ("reject", "edge_fallback", "model_fallback", reason)
        c.close()
    c, db, act = make(None)
    assert c.process(frame(0.5)).reason == "edge_fallback:cloud_not_configured"


def test_late_cloud_result_is_logged_and_never_overwrites_the_decision():
    c, db, act = make(cloud_mock(latency_s=0.3), timeout_ms=30)
    r = c.process(frame(0.5, 0.0))           # edge uncertain; cloud would ACCEPT, but is late
    c.close(wait_for_late=True)
    it = db.item(r.item_id)
    assert it["decision"]["decision"] == "reject" and it["decision"]["source"] == "edge_fallback"
    late = [x for x in it["records"] if x["late"]]
    assert len(late) == 1 and late[0]["role"] == "cloud"
    ev = [e for e in it["events"] if e["kind"] == "late_cloud_result"][0]["detail"]
    assert ev["cloud_would_decide"] == "accept" and ev["would_change"] is True and ev["final_decision"] == "reject"
    assert act.commands == [(r.item_id, "REJECT")]
    assert c.ledger.late_results and db.stats()["late_records"] == 1


def test_late_invalid_cloud_output_is_logged_only():
    c, db, act = make(cloud_mock(latency_s=0.2, mode="wrong_item"), timeout_ms=20)
    r = c.process(frame(0.5))
    c.close(wait_for_late=True)
    assert "late_cloud_invalid_output" in events(db, r.item_id) and db.decision(r.item_id)["decision"] == "reject"


# ---------------------------------------------------------------------------------------------------- backlog
def test_cloud_backlog_limit_skips_the_cloud_instead_of_queueing():
    cloud = cloud_mock(latency_s=0.3)
    c, db, act = make(cloud, timeout_ms=20, cloud_workers=1, max_cloud_backlog=1)
    r1, r2, r3 = (c.process(frame(0.5, name=f"{i}.png")) for i in range(3))   # job 1 still running for 2 and 3
    assert r1.reason == "edge_fallback:cloud_timeout"
    assert r2.reason == r3.reason == "edge_fallback:cloud_backlog_full"
    assert db.decision(r2.item_id)["cloud_status"] == "skipped_backlog_full" and "cloud_backlog_full" in events(db, r2.item_id)
    c.close(wait_for_late=True)
    assert cloud.calls == 1 and c.cloud_backlog() == 0


def test_unstarted_cloud_jobs_are_cancelled_after_fallback():
    cloud = cloud_mock(latency_s=0.2)
    c, db, act = make(cloud, timeout_ms=10, cloud_workers=1, max_cloud_backlog=10)
    res = [c.process(frame(0.5)) for _ in range(4)]   # one worker busy with item 1; items 2-4 queue behind it
    c.close(wait_for_late=True)
    assert all(r.source == "edge_fallback" for r in res)
    kinds = [events(db, r.item_id) for r in res]
    assert kinds[0] == ["late_cloud_result"]
    assert sum(k == ["cloud_cancelled"] for k in kinds) >= 2 and cloud.calls < 4
    assert db.stats()["undecided"] == 0 and c.cloud_backlog() == 0


# ---------------------------------------------------------------------------------------------------- invalid outputs
@pytest.mark.parametrize("mode", INVALID_MODES + ("error", "raise"))
def test_invalid_or_missing_edge_output_escalates_and_the_cloud_alone_decides(mode):
    c, db, act = make(cloud_mock(), edge=edge_mock(mode=mode))
    r = c.process(frame(0.1, 0.2))
    assert (r.decision, r.source, r.basis, r.route_state) == ("accept", "cloud", "model", "no_edge_score")
    d = db.decision(r.item_id)
    assert d["edge_score"] is None and d["edge_status"] != "ok"
    assert any(k in ("edge_invalid_output", "edge_unavailable") for k in events(db, r.item_id))
    c.close()


@pytest.mark.parametrize("mode", INVALID_MODES)
def test_invalid_cloud_output_gives_edge_fallback(mode):
    c, db, act = make(cloud_mock(mode=mode))
    r = c.process(frame(0.5, 0.0))
    assert r.source == "edge_fallback" and r.reason.startswith("edge_fallback:cloud_invalid_output:")
    assert "cloud_invalid_output" in events(db, r.item_id)
    c.close()


def test_check_output_names_the_problem():
    rec = edge_mock().predict(frame(0.1), "item-1")
    assert check_output(rec, "edge", "item-1") == (rec, None)
    assert check_output(rec, "edge", "item-2")[1] == "wrong_item_id"
    assert check_output(rec, "cloud", "item-1")[1] == "wrong_role:edge"
    assert check_output(dict(rec, score=float("inf")), "edge", "item-1")[1].startswith("schema_invalid")
    assert check_output(None, "edge", "item-1")[1] == "not_a_record:NoneType"


# ---------------------------------------------------------------------------------------------------- system failure
def test_no_valid_score_is_a_system_failure_not_a_model_reject():
    c, db, act = make(cloud_mock(mode="raise"), edge=edge_mock(mode="non_finite"))
    r = c.process(frame(0.1))
    assert (r.decision, r.source, r.basis) == ("review", "system_failure", "system_failure")
    assert r.reason.startswith("system_failure:no_valid_score:cloud_unavailable")
    assert events(db, r.item_id) == ["edge_invalid_output", "cloud_unavailable", "system_failure"]
    assert act.commands == [(r.item_id, "SAFE_HOLD")] and r.outcome == "SYSTEM_FAILURE" and r.command == "SAFE_HOLD"
    s = db.stats()
    assert s["model_rejects"] == 0 and s["system_failure_dispositions"] == 1
    c.close()


def test_system_failure_action_is_configurable_and_stays_labelled():
    pol = RoutingPolicy(**{**POLICY.__dict__, "on_system_failure": "reject"})
    c, db, act = make(None, edge=edge_mock(mode="raise"), policy=pol)
    r = c.process(frame(0.1))
    assert (r.decision, r.basis) == ("reject", "system_failure")
    s = db.stats()
    assert s["model_rejects"] == 0 and s["system_failure_dispositions"] == 1


def test_db_refuses_a_review_decision_with_a_model_basis():
    db = InspectionDB()
    i = db.create_item(category_key="c", capture_utc=None, source_ref=None, deadline_ms=None)
    trace = {"basis": "model", "route_state": "uncertain", "edge_score": 0.5, "edge_status": "ok", "cloud_score": None,
             "cloud_status": "timeout", "cloud_decision": None, "policy_id": "p", "policy_status": "demo",
             "thresholds": {}, "deadline_ms": None, "time_left_ms": None, "deadline_met": None}
    with pytest.raises(sqlite3.IntegrityError):
        db.finalize(i, decision="review", source="edge", reason="x", request_ids=[], latency_ms=1.0, trace=trace)


def test_unexpected_coordinator_error_still_finalises_the_item():
    class Broken(RoutingPolicy):
        def cloud_decision(self, c):
            raise RuntimeError("bug")
    c, db, act = make(cloud_mock(), policy=Broken(**POLICY.__dict__))
    r = c.process(frame(0.5, 0.2))
    assert r.basis == "system_failure" and r.reason == "system_failure:coordinator_error:RuntimeError"
    assert "coordinator_error" in events(db, r.item_id) and db.stats()["undecided"] == 0
    c.close()


# ---------------------------------------------------------------------------------------------------- duplicates
def test_duplicate_submission_returns_the_existing_decision_without_new_work():
    edge = edge_mock()
    c, db, act = make(cloud_mock(), edge=edge)
    r1 = c.process(frame(2.0, item_ref="belt-17"))
    r2 = c.process(frame(0.1, item_ref="belt-17"))   # resubmitted (possibly a different image of the same item)
    assert not r1.duplicate and r2.duplicate and r2.item_id == r1.item_id and r2.decision == "reject"
    assert edge.calls == 1 and act.per_item() == {r1.item_id: 1} and db.stats()["items"] == 1
    assert events(db, r1.item_id) == ["duplicate_submission"] and db.stats()["duplicate_submissions"] == 1
    c.close()


def test_concurrent_submissions_of_the_same_item_give_one_decision_and_one_actuation():
    edge = edge_mock(latency_s=0.05)
    cloud = cloud_mock(latency_s=0.02)
    c, db, act = make(cloud, edge=edge, timeout_ms=500)
    out, barrier = [], threading.Barrier(8)

    def go():
        barrier.wait()
        out.append(c.process(frame(0.5, 1.5, item_ref="belt-42")))
    ths = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    c.close()
    assert len({r.item_id for r in out}) == 1 and sum(not r.duplicate for r in out) == 1
    assert {r.decision for r in out} == {"reject"} and edge.calls == 1 and cloud.calls == 1
    assert act.per_item() == {out[0].item_id: 1} and db.stats()["items"] == 1


# ---------------------------------------------------------------------------------------------------- invariants
def test_one_final_decision_per_item_enforced_by_db_and_actuator_failure_logged():
    c, db, act = make(cloud_mock(), actuator=CountingActuator(fail_for={"REJECT"}))
    r = c.process(frame(2.0))
    with pytest.raises(DecisionExists):
        db.finalize(r.item_id, decision="accept", source="cloud", reason="x", request_ids=[], latency_ms=None,
                    trace=db.decision(r.item_id) | {"thresholds": {}})
    assert db.decision(r.item_id)["decision"] == "reject" and events(db, r.item_id) == ["actuation_failed"]
    c.close()


def test_mixed_concurrent_workload_exactly_one_decision_and_at_most_one_actuation_per_item():
    rng = random.Random(0)
    modes = ["ok"] * 6 + list(INVALID_MODES) + ["error", "raise"]
    plan = [(round(rng.uniform(0, 1.2), 3), round(rng.uniform(0, 2), 3), rng.choice(modes), rng.choice(modes),
             rng.choice([0.0, 0.005, 0.08]), f"ref-{rng.randrange(30)}") for _ in range(60)]
    edge = MockInference("edge", lambda f: float(f.source_ref.split("|")[1]), mode=lambda f: f.source_ref.split("|")[3])
    cloud = MockInference("cloud", lambda f: float(f.source_ref.split("|")[2]), mode=lambda f: f.source_ref.split("|")[4],
                          latency_s=lambda f: float(f.source_ref.split("|")[5]))
    c, db, act = make(cloud, edge=edge, timeout_ms=40, cloud_workers=2, max_cloud_backlog=3)
    out = []

    def go(p):
        se, sc, me, mc, lat, ref = p
        out.append(c.process(Frame(Path("x.png"), "t", "c", f"x|{se}|{sc}|{me}|{mc}|{lat}", 300, item_ref=ref)))
    ths = [threading.Thread(target=go, args=(p,)) for p in plan]
    [t.start() for t in ths]
    [t.join() for t in ths]
    c.close(wait_for_late=True)
    s = db.stats()
    n_refs = len({p[5] for p in plan})
    assert s["items"] == n_refs and s["undecided"] == 0 and len(out) == 60
    assert sum(not r.duplicate for r in out) == n_refs and s["duplicate_submissions"] == 60 - n_refs
    per = act.per_item()
    assert len(per) == n_refs and set(per.values()) == {1}
    for r in out:
        d = db.decision(r.item_id)
        assert d is not None and (r.decision is None or r.decision == d["decision"])
        for rec in db.item(r.item_id)["records"]:
            validate_record(rec["record"])


# ---------------------------------------------------------------------------------------------------- history API
def _populated():
    c, db, act = make(cloud_mock(), timeout_ms=500)
    r1, r2 = c.process(frame(0.1)), c.process(frame(0.5, 2.0))
    c.close()
    return db, r1, r2


def _wsgi(app, path, query="", method="GET"):
    st = {}
    body = app({"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": query, "wsgi.input": io.BytesIO()},
               lambda s, h: st.setdefault("s", int(s.split()[0])))
    return st["s"], json.loads(b"".join(body))


def _asgi(app, path, query="", method="GET"):
    msgs = []
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query.encode(), "headers": [],
             "client": ("test", 1), "server": ("test", 80), "root_path": ""}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        msgs.append(m)
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in msgs if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in msgs if m["type"] == "http.response.body")
    return status, json.loads(body)


@pytest.mark.parametrize("adapter", ["wsgi", "fastapi"])
def test_history_api_lists_items_and_details(adapter):
    db, r1, r2 = _populated()
    api = HistoryAPI(db)
    app, call = (make_wsgi_app(api), _wsgi) if adapter == "wsgi" else (create_app(api), _asgi)
    s, b = call(app, "/health")
    assert s == 200 and b["status"] == "ok"
    s, b = call(app, "/items", "limit=10")
    assert s == 200 and [x["item_id"] for x in b["items"]] == [r2.item_id, r1.item_id]
    assert b["items"][0]["route_state"] == "uncertain" and b["items"][0]["policy_status"] == "demo"
    assert [x["item_id"] for x in call(app, "/items", "decision=reject")[1]["items"]] == [r2.item_id]
    assert [x["item_id"] for x in call(app, "/items", "basis=model")[1]["items"]] == [r2.item_id, r1.item_id]
    s, b = call(app, f"/items/{r2.item_id}")
    assert b["item"]["decision"]["source"] == "cloud" and len(b["item"]["records"]) == 2
    assert b["item"]["decision"]["thresholds"]["cloud_tau"] == 1.0
    assert call(app, "/items/not-a-uuid")[0] == 400
    assert call(app, "/items/00000000-0000-4000-8000-000000000000")[0] == 404
    assert call(app, "/items", "limit=0")[0] == 400 and call(app, "/items", "decision=maybe")[0] == 400
    s, b = call(app, "/stats")
    assert b["items"] == 2 and b["undecided"] == 0 and b["demo_policy_decisions"] == 2
    assert call(app, "/items", method="POST")[0] == 405
    assert call(app, "/nowhere")[0] == 404


def test_fastapi_rejects_non_integer_paging_and_serves_strict_json():
    db, r1, r2 = _populated()
    app = create_app(HistoryAPI(db))
    assert _asgi(app, "/items", "limit=ten")[0] == 422
    s, b = _asgi(app, "/openapi.json")
    assert s == 200 and set(b["paths"]) == {"/health", "/items", "/items/{item_id}", "/stats"}
    pol = RoutingPolicy(**{**POLICY.__dict__, "anomaly_above": float("inf")})  # escalate-all style policy
    c, db2, _ = make(None, policy=pol)
    r = c.process(frame(0.5))
    s, b = _asgi(create_app(HistoryAPI(db2)), f"/items/{r.item_id}")
    assert s == 200 and b["item"]["decision"]["thresholds"]["anomaly_above"] == "inf"


def test_service_orchestration_does_not_import_torch_or_web_frameworks():
    import subprocess
    import sys
    code = ("import sys; import piad_ec.service.coordinator, piad_ec.service.history_api, piad_ec.service.inference, "
            "piad_ec.service.sources; print('torch' in sys.modules, 'fastapi' in sys.modules)")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() == "False False"


# ---------------------------------------------------------------------------------------------------- outcomes (6.1)
def test_review_is_the_default_for_uncertain_items_without_a_cloud_verdict():
    assert RoutingPolicy(policy_id="p", status="demo", normal_at_or_below=0.3, anomaly_above=0.8,
                         cloud_tau=1.0).on_uncertain_without_cloud == "review"
    cases = [(cloud_mock(latency_s=0.3), 30, "cloud_timeout"), (cloud_mock(mode="raise"), 200, "cloud_unavailable"),
             (cloud_mock(mode="wrong_item"), 200, "cloud_invalid_output:wrong_item_id"),
             (None, 200, "cloud_not_configured")]
    for cloud, tmo, why in cases:
        c, db, act = make(cloud, timeout_ms=tmo, policy=REVIEW_POLICY)
        r = c.process(frame(0.5, 0.0))     # uncertain; the cloud would accept but gives no valid verdict in time
        assert (r.decision, r.outcome, r.command, r.basis) == ("review", "REVIEW", "HOLD_FOR_REVIEW", "model_uncertain")
        assert r.reason == f"review:uncertain_without_cloud_verdict:{why}"
        assert act.commands == [(r.item_id, "HOLD_FOR_REVIEW")] and "held_for_review" in events(db, r.item_id)
        assert db.decision(r.item_id)["outcome"] == "REVIEW" and db.stats()["model_rejects"] == 0
        c.close(wait_for_late=True)
        assert db.decision(r.item_id)["outcome"] == "REVIEW"       # a late cloud result never changes it


def test_outcomes_and_actuator_commands_are_stored_once_per_item():
    c, db, act = make(cloud_mock(), policy=REVIEW_POLICY, actuator=CountingActuator(fail_for={"PASS"}))
    res = {k: c.process(f) for k, f in (("accept", frame(0.1)), ("reject", frame(2.0)), ("cloud", frame(0.5, 1.5)))}
    c2, db2, act2 = make(None, edge=edge_mock(mode="raise"), policy=REVIEW_POLICY)
    sf = c2.process(frame(0.1))
    got = {k: (r.outcome, r.command) for k, r in res.items()}
    assert got == {"accept": ("ACCEPT", "PASS"), "reject": ("REJECT", "REJECT"), "cloud": ("REJECT", "REJECT")}
    assert (sf.outcome, sf.command) == ("SYSTEM_FAILURE", "SAFE_HOLD")
    a = db.actuation(res["accept"].item_id)
    assert (a["command"], a["ok"], a["simulated"], a["actuator"]) == ("PASS", False, True, "logging-actuator")
    assert db.actuation(res["reject"].item_id)["ok"] is True
    from piad_ec.service.db import ActuationExists
    with pytest.raises(ActuationExists):
        db.record_actuation(res["reject"].item_id, command="PASS", ok=True, detail=None, actuator="x", simulated=True,
                            issued_utc="t", completed_utc=None)
    s = db.stats()
    assert s["outcomes"] == {"ACCEPT": 1, "REJECT": 2, "REVIEW": 0, "SYSTEM_FAILURE": 0} and s["actuations_failed"] == 1
    assert db2.stats()["outcomes"]["SYSTEM_FAILURE"] == 1
    c.close()


def test_system_failure_disposition_maps_to_the_configured_command():
    for action, command in (("review", "SAFE_HOLD"), ("reject", "REJECT"), ("accept", "PASS")):
        pol = RoutingPolicy(**{**REVIEW_POLICY.__dict__, "on_system_failure": action})
        c, db, act = make(None, edge=edge_mock(mode="raise"), policy=pol)
        r = c.process(frame(0.1))
        assert (r.outcome, r.command, r.basis) == ("SYSTEM_FAILURE", command, "system_failure")
