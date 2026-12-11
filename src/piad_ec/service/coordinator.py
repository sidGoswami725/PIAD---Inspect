"""Decision coordinator: one final decision per item, edge first, cloud within the remaining deadline, edge fallback.

Flow per frame:
  1. idempotency: a frame whose ``item_ref`` was already submitted (sequentially or concurrently) is a DUPLICATE: no
     new item, no inference, no actuation; it gets the existing item's decision (waiting for it if still in flight);
  2. new item (unique id) in the inspection DB;
  3. edge inference; the output is validated (schema, item id, role, status, finite score) and the routing policy
     gives an explicit state: confident_normal -> accept, confident_anomaly -> reject, uncertain / no_edge_score ->
     escalate;
  4. escalation: the cloud call runs in a worker thread; the coordinator waits at most
     min(cloud_timeout_ms, time left until the item's deadline minus the actuation margin). The deadline is counted
     from the frame's capture (``capture_monotonic``; from the start of processing if the source gives none), so
     queueing and edge time are charged against it. No cloud call if no time is left or the cloud backlog is full;
  5. a valid cloud result in time decides; otherwise (cloud late, unavailable, invalid output, backlog full or no
     time left) the uncertain item goes to REVIEW (policy ``on_uncertain_without_cloud`` = review, the default: held
     for a human, never silently accepted) or, if so configured, to the edge fallback rule. With no valid score
     from either model the item is a SYSTEM FAILURE (basis 'system_failure'; disposition ``on_system_failure``) -
     never recorded as a model-detected defect;
  6. the decision, its final outcome (ACCEPT / REJECT / REVIEW / SYSTEM_FAILURE), reason and full trace (edge
     score/status, routing state, thresholds, cloud score/status, policy id and status, deadline) are finalised in the
     DB (primary key: one decision per item) and the in-memory ledger; then the actuator receives exactly one command
     (PASS / REJECT / HOLD_FOR_REVIEW / SAFE_HOLD), which is stored (primary key: one command per item);
  7. a cloud result arriving after finalisation is stored with late = 1 and an event recording whether it would have
     changed the decision; it is never applied. A cloud job not yet started when its item is finalised is cancelled.
Any unexpected error inside processing still finalises the item (system failure) so no item is left undecided.
"""
from __future__ import annotations

import concurrent.futures as cf
import math
import threading
import time
from dataclasses import dataclass

from piad_ec.inference.ledger import DecisionLedger
from piad_ec.inference.record import RecordError, utc_now, validate_record
from piad_ec.service.db import DuplicateItem, InspectionDB
from piad_ec.service.policy import RouteState, RoutingPolicy, outcome_of
from piad_ec.service.ports import Actuator, Frame, ImageSource, Inference  # noqa: F401 (Inference: typing)


@dataclass(frozen=True)
class ItemResult:
    item_id: str
    decision: str | None        # accept / reject / review; None only for a duplicate whose original is still open
    source: str | None
    reason: str
    latency_ms: float
    escalated: bool
    basis: str | None = None    # model / model_fallback / system_failure
    route_state: str | None = None
    duplicate: bool = False
    deadline_met: bool | None = None
    outcome: str | None = None        # ACCEPT / REJECT / REVIEW / SYSTEM_FAILURE
    command: str | None = None        # actuator command: PASS / REJECT / HOLD_FOR_REVIEW / SAFE_HOLD


def check_output(rec, role: str, item_id: str) -> tuple[dict | None, str | None]:
    """(record if schema-valid else None, problem or None). A problem means: no usable score from this record."""
    if not isinstance(rec, dict):
        return None, f"not_a_record:{type(rec).__name__}"
    try:
        validate_record(rec)
    except RecordError as e:
        return None, f"schema_invalid:{str(e)[:200]}"
    except Exception as e:  # noqa: BLE001 - malformed values can break validation itself
        return None, f"schema_invalid:{type(e).__name__}"
    if rec["image_id"] != item_id:
        return None, "wrong_item_id"
    if rec["role"] != role:
        return None, f"wrong_role:{rec['role']}"
    if rec["status"] not in ("ok", "degraded"):
        return rec, f"status_{rec['status']}"
    if rec["score"] is None or not math.isfinite(rec["score"]):
        return rec, "no_finite_score"
    return rec, None


class _Item:
    """Mutable per-item trace collected while processing."""

    def __init__(self, item_id: str, frame: Frame, anchor: float, t0: float, policy: RoutingPolicy):
        self.item_id, self.frame, self.anchor, self.t0, self.policy = item_id, frame, anchor, t0, policy
        self.used: list[str] = []
        self.edge_score = None
        self.edge_status = "not_called"
        self.cloud_score = None
        self.cloud_status = "not_called"
        self.cloud_decision = None
        self.route_state = RouteState.NO_EDGE_SCORE.value


class DecisionCoordinator:
    def __init__(self, edge: Inference, cloud: Inference | None, policy: RoutingPolicy | dict, db: InspectionDB,
                 actuator: Actuator, *, cloud_timeout_ms: float | None = 500.0, actuation_margin_ms: float = 0.0,
                 cloud_workers: int = 2, max_cloud_backlog: int | None = None, duplicate_wait_ms: float = 5000.0):
        self.edge, self.cloud, self.policy, self.db, self.actuator = edge, cloud, policy, db, actuator
        self.cloud_timeout_ms = None if cloud_timeout_ms is None else float(cloud_timeout_ms)
        self.actuation_margin_ms = float(actuation_margin_ms)
        self.max_cloud_backlog = cloud_workers if max_cloud_backlog is None else int(max_cloud_backlog)
        self.duplicate_wait_ms = float(duplicate_wait_ms)
        self.ledger = DecisionLedger(max_entries=10000, max_late_results=1000)   # bounded: long-running service
        self._ledger_lock = threading.Lock()
        self._pool = cf.ThreadPoolExecutor(max_workers=cloud_workers, thread_name_prefix="cloud")
        self._pending: set[cf.Future] = set()
        self._pending_lock = threading.Lock()
        self._inflight: dict[str, threading.Event] = {}
        self._inflight_lock = threading.Lock()

    # ------------------------------------------------------------------ public
    def policy_for(self, category_key: str) -> RoutingPolicy:
        """``policy`` may be one RoutingPolicy for all categories or a mapping category_key -> RoutingPolicy."""
        if isinstance(self.policy, RoutingPolicy):
            return self.policy
        try:
            return self.policy[category_key]
        except KeyError:
            raise KeyError(f"no routing policy for category {category_key!r}") from None

    def process(self, frame: Frame) -> ItemResult:
        t0 = time.monotonic()
        policy = self.policy_for(frame.category_key)   # unknown category: refused before any item is created
        ref = frame.item_ref
        done = None
        if ref is not None:
            with self._inflight_lock:
                ev = self._inflight.get(ref)
                if ev is None:
                    done = self._inflight[ref] = threading.Event()
            if done is None:                          # the same item is being processed right now
                return self._duplicate(ref, ev, t0)
        try:
            try:
                item_id = self.db.create_item(category_key=frame.category_key, capture_utc=frame.capture_utc,
                                              source_ref=frame.source_ref, deadline_ms=frame.deadline_ms, item_ref=ref,
                                              **(frame.meta or {}))
            except DuplicateItem as e:                # submitted before and already final
                return self._duplicate(ref, None, t0, e.item_id)
            anchor = frame.capture_monotonic if frame.capture_monotonic is not None else t0
            it = _Item(item_id, frame, anchor, t0, policy)
            try:
                return self._process(it)
            except Exception as e:  # noqa: BLE001 - a coordinator bug must not leave an item undecided
                self.db.add_event(item_id, "coordinator_error", {"error": f"{type(e).__name__}: {e}"})
                if self.db.decision(item_id) is None:
                    return self._system_failure(it, f"coordinator_error:{type(e).__name__}")
                d = self.db.decision(item_id)
                a = self.db.actuation(item_id)
                return ItemResult(item_id, d["decision"], d["source"], d["reason"], (time.monotonic() - t0) * 1e3,
                                  d["route_state"] in (RouteState.UNCERTAIN.value, RouteState.NO_EDGE_SCORE.value),
                                  d["basis"], d["route_state"], outcome=d["outcome"],
                                  command=a["command"] if a else None)
        finally:
            if done is not None:
                done.set()
                with self._inflight_lock:
                    self._inflight.pop(ref, None)

    def run(self, source: ImageSource, max_items: int | None = None) -> list[ItemResult]:
        out = []
        while max_items is None or len(out) < max_items:
            f = source.next_frame()
            if f is None:
                break
            out.append(self.process(f))
        return out

    def close(self, wait_for_late: bool = True) -> None:
        """Stop the cloud workers; by default wait so that late results are logged."""
        self._pool.shutdown(wait=wait_for_late)

    def cloud_backlog(self) -> int:
        with self._pending_lock:
            return len(self._pending)

    # ------------------------------------------------------------------ main path
    def _process(self, it: _Item) -> ItemResult:
        if it.policy.cloud_only:                  # no edge model for this category: PatchCore decides (no edge call)
            it.edge_status = "not_configured"
        else:
            er, problem = self._call_edge(it)
            if problem is None:
                it.edge_score, it.edge_status = float(er["score"]), er["status"]
        state = it.policy.route(it.edge_score)
        it.route_state = state.value
        if state is RouteState.CONFIDENT_NORMAL:
            return self._finish(it, "accept", "edge", "model", "edge_confident_normal")
        if state is RouteState.CONFIDENT_ANOMALY:
            return self._finish(it, "reject", "edge", "model", "edge_confident_anomaly")
        # escalate: uncertain edge score, or no valid edge score
        if self.cloud is None:
            return self._fallback(it, "cloud_not_configured")
        wait_s = self._cloud_wait_s(it)
        if wait_s <= 0:
            it.cloud_status = "skipped_no_time"
            return self._fallback(it, "no_time_for_cloud")
        with self._pending_lock:
            if len(self._pending) >= self.max_cloud_backlog:
                it.cloud_status = "skipped_backlog_full"
                full = True
            else:
                full = False
                fut = self._pool.submit(self.cloud.predict, it.frame, it.item_id)
                self._pending.add(fut)
        if full:
            self.db.add_event(it.item_id, "cloud_backlog_full", {"max_cloud_backlog": self.max_cloud_backlog})
            return self._fallback(it, "cloud_backlog_full")
        fut.add_done_callback(self._discard_pending)
        try:
            cr = fut.result(timeout=wait_s)
        except cf.TimeoutError:
            it.cloud_status = "timeout"
            res = self._fallback(it, "cloud_timeout")
            if fut.cancel():  # not started yet: drop it instead of computing a result nobody can use
                self.db.add_event(it.item_id, "cloud_cancelled", {"reason": "decision final before the cloud job started"})
            else:
                fut.add_done_callback(lambda f: self._late(it.item_id, f, it.policy))  # registered AFTER finalisation
            return res
        except Exception as e:  # noqa: BLE001
            it.cloud_status = "unavailable"
            self.db.add_event(it.item_id, "cloud_unavailable", {"error": f"{type(e).__name__}: {e}"})
            return self._fallback(it, "cloud_unavailable")
        rec, problem = check_output(cr, "cloud", it.item_id)
        if rec is not None:
            with self._ledger_lock:
                self.ledger.offer_result(rec, rec["timestamps"]["completed_utc"])
            self._store(it, rec, model=self.cloud)
        if problem is not None:
            it.cloud_status = problem.split(":")[0]
            self.db.add_event(it.item_id, "cloud_invalid_output", {"problem": problem})
            return self._fallback(it, f"cloud_invalid_output:{it.cloud_status}")
        it.cloud_score, it.cloud_status = float(rec["score"]), rec["status"]
        it.cloud_decision = it.policy.cloud_decision(it.cloud_score)
        return self._finish(it, it.cloud_decision, "cloud", "model", "cloud")

    def _call_edge(self, it: _Item) -> tuple[dict | None, str | None]:
        """Synchronous edge call with output validation; schema-valid records are stored."""
        try:
            r = self.edge.predict(it.frame, it.item_id)
        except Exception as e:  # noqa: BLE001 - an unavailable model must not stop the line
            it.edge_status = "unavailable"
            self.db.add_event(it.item_id, "edge_unavailable", {"error": f"{type(e).__name__}: {e}"})
            return None, "unavailable"
        rec, problem = check_output(r, "edge", it.item_id)
        if rec is not None:
            self._store(it, rec, model=self.edge)
        if problem is not None:
            it.edge_status = problem.split(":")[0]
            self.db.add_event(it.item_id, "edge_invalid_output", {"problem": problem})
        return rec, problem

    # ------------------------------------------------------------------ helpers
    def _remaining_ms(self, it: _Item) -> float | None:
        """Time until the item's deadline (decision must be final), counted from capture."""
        if it.frame.deadline_ms is None:
            return None
        return it.frame.deadline_ms - (time.monotonic() - it.anchor) * 1e3

    def _cloud_wait_s(self, it: _Item) -> float:
        """min(cloud timeout, remaining deadline minus the safety margin kept for finalising and actuating)."""
        left = self._remaining_ms(it)
        left = None if left is None else left - self.actuation_margin_ms
        cands = [v for v in (self.cloud_timeout_ms, left) if v is not None]
        if not cands:
            raise ValueError("no cloud timeout and no deadline: the cloud wait would be unbounded")
        return min(cands) / 1e3

    @staticmethod
    def _transport(model, record: dict) -> dict | None:
        """Timings of a remote call, when the inference port provides them (``pop_transport``; HTTP adapters)."""
        pop = getattr(model, "pop_transport", None)
        return pop(record["request_id"]) if callable(pop) else None

    def _store(self, it: _Item, record: dict, late: bool = False, model=None) -> None:
        self.db.add_record(it.item_id, record, late=late, transport=self._transport(model, record))
        it.used.append(record["request_id"])

    def _discard_pending(self, fut: cf.Future) -> None:
        with self._pending_lock:
            self._pending.discard(fut)

    def _fallback(self, it: _Item, why: str) -> ItemResult:
        """Escalated item without a valid cloud verdict."""
        if it.edge_score is not None and it.policy.on_uncertain_without_cloud == "review":
            self.db.add_event(it.item_id, "held_for_review", {"why": why, "edge_score": it.edge_score})
            return self._finish(it, "review", "edge", "model_uncertain", f"review:uncertain_without_cloud_verdict:{why}")
        if it.edge_score is not None:
            return self._finish(it, it.policy.edge_fallback(it.edge_score), "edge_fallback", "model_fallback",
                                f"edge_fallback:{why}")
        return self._system_failure(it, f"no_valid_score:{why}")

    def _system_failure(self, it: _Item, why: str) -> ItemResult:
        self.db.add_event(it.item_id, "system_failure", {"why": why, "action": it.policy.on_system_failure,
                                                         "edge_status": it.edge_status, "cloud_status": it.cloud_status})
        return self._finish(it, it.policy.on_system_failure, "system_failure", "system_failure",
                            f"system_failure:{why}")

    def _finish(self, it: _Item, decision: str, source: str, basis: str, reason: str) -> ItemResult:
        lat = (time.monotonic() - it.t0) * 1e3
        left = self._remaining_ms(it)
        trace = {"basis": basis, "route_state": it.route_state, "edge_score": it.edge_score,
                 "edge_status": it.edge_status, "cloud_score": it.cloud_score, "cloud_status": it.cloud_status,
                 "cloud_decision": it.cloud_decision, "policy_id": it.policy.policy_id,
                 "policy_status": it.policy.status, "thresholds": it.policy.thresholds(),
                 "deadline_ms": it.frame.deadline_ms, "time_left_ms": left,
                 "deadline_met": None if left is None else left >= 0}
        with self._ledger_lock:
            decided = self.db.finalize(it.item_id, decision=decision, source=source, reason=reason,
                                       request_ids=list(it.used), latency_ms=lat, trace=trace)  # DB first
            self.ledger.finalize(it.item_id, decision, source, tuple(it.used), decided)
        outcome = outcome_of(decision, basis)
        command = it.policy.actuator_command(outcome)
        issued = utc_now()
        ok, detail = False, None
        try:
            a = self.actuator.actuate(it.item_id, command)
            ok, detail = bool(a.ok), a.detail
            if not a.ok:
                self.db.add_event(it.item_id, "actuation_failed", {"command": command, "detail": a.detail})
        except Exception as e:  # noqa: BLE001
            detail = f"{type(e).__name__}: {e}"
            self.db.add_event(it.item_id, "actuation_failed", {"command": command, "error": detail})
        self.db.record_actuation(it.item_id, command=command, ok=ok, detail=detail,
                                 actuator=getattr(self.actuator, "name", type(self.actuator).__name__),
                                 simulated=bool(getattr(self.actuator, "simulated", True)), issued_utc=issued,
                                 completed_utc=utc_now())
        return ItemResult(it.item_id, decision, source, reason, lat,
                          it.route_state in (RouteState.UNCERTAIN.value, RouteState.NO_EDGE_SCORE.value), basis,
                          it.route_state, deadline_met=trace["deadline_met"], outcome=outcome, command=command)

    def _duplicate(self, ref: str, ev: threading.Event | None, t0: float, item_id: str | None = None) -> ItemResult:
        if ev is not None:
            ev.wait(self.duplicate_wait_ms / 1e3)
        item_id = item_id or self.db.item_id_for_ref(ref)
        d = self.db.decision(item_id) if item_id else None
        if item_id:
            self.db.add_event(item_id, "duplicate_submission", {"item_ref": ref, "decided": d is not None})
        lat = (time.monotonic() - t0) * 1e3
        if d is None:
            return ItemResult(item_id or "", None, None, "duplicate_submission:original_not_final", lat, False,
                              duplicate=True)
        a = self.db.actuation(item_id)
        return ItemResult(item_id, d["decision"], d["source"], "duplicate_submission", lat, False, d["basis"],
                          d["route_state"], duplicate=True, deadline_met=d["deadline_met"], outcome=d["outcome"],
                          command=a["command"] if a else None)

    def _late(self, item_id: str, fut: cf.Future, policy: RoutingPolicy) -> None:
        try:
            try:
                r = fut.result()
            except Exception as e:  # noqa: BLE001
                self.db.add_event(item_id, "late_cloud_failure", {"error": f"{type(e).__name__}: {e}"})
                return
            rec, problem = check_output(r, "cloud", item_id)
            if rec is None:
                self.db.add_event(item_id, "late_cloud_invalid_output", {"problem": problem})
                return
            with self._ledger_lock:
                usable = self.ledger.offer_result(rec, rec["timestamps"]["completed_utc"])
            final = self.db.decision(item_id)
            # the DB decision is authoritative (the ledger window is bounded): a result for a final item is late
            self.db.add_record(item_id, rec, late=(final is not None) or not usable,
                               transport=self._transport(self.cloud, rec))
            would = policy.cloud_decision(rec["score"]) if problem is None else None
            self.db.add_event(item_id, "late_cloud_result", {
                "request_id": rec["request_id"], "status": rec["status"], "problem": problem,
                "final_decision": final["decision"] if final else None, "cloud_would_decide": would,
                "would_change": bool(final and would and would != final["decision"])})
        except Exception as e:  # noqa: BLE001 - never raise inside a worker callback
            self.db.add_event(item_id, "late_cloud_logging_error", {"error": f"{type(e).__name__}: {e}"})
