"""Acquisition sessions: one active source at a time, feeding the inspection pipeline through a bounded queue.

Lifecycle (persisted in the ``sessions`` table; every transition is also an event):

    created --start--> running <--pause/resume--> paused
    running|paused --stop--> stopping --> stopped        (user stop, source switch, backend shutdown)
    running --(folder exhausted, queue drained)--> completed
    running|paused --(source failure)--> failed            (camera lost after reconnect attempts, client error)
    created --stop--> stopped                              (never started)
    any active state at backend start-up --> interrupted   (previous process ended without stopping it)

Threads of a running session (independent, so slow inference never freezes acquisition):
  * acquisition thread (pull sources: folder, device camera): paces reads (interval), validates frames and puts
    them into the session's FrameQueue - 'block' for folders (backpressure: reading waits, nothing dropped),
    'drop_oldest' for cameras (dropped frames counted);
  * inspection workers (``inspection_workers``): take frames and run them through the pipeline callable (the
    application's submission service -> decision coordinator). One frame is submitted exactly once, with
    item_ref ``<session_id>:<seq>`` (the coordinator's idempotency key);
  * supervisor: starts the others, persists counters every ``flush_s``, ends the session when acquisition is done
    and the queue is drained, and applies the browser-camera idle timeout.
Push sources (browser camera) have no acquisition thread: ``ingest`` validates and queues posted frames.

Stop modes: ``drain`` (default: every frame already acquired is still inspected) or ``cancel`` (queued frames are not
inspected; they are counted as cancelled and listed by name). Items already in a worker are always finished, so each
inspection still gets exactly one decision and one actuator command.

Counters (all frames are accounted for; at the end ``captured = submitted + dropped + cancelled`` and
``submitted = processed + submit_failed``):
  captured        frames acquired (file read and decoded / camera frame captured / browser frame received and valid)
  read_failed     files that could not be read or decoded, or invalid browser frames (listed in ``failures``)
  dropped         frames discarded because the queue was full (camera policies only; never for folders)
  cancelled       queued frames not inspected because the session was stopped with mode=cancel
  submitted       frames taken by an inspection worker; processed: final decision stored; submit_failed: the
                  pipeline refused or failed the frame (no decision)
  outcomes        ACCEPT / REJECT / REVIEW / SYSTEM_FAILURE of the processed frames
  duplicate_content  folder files with the same bytes as an earlier file of the session (still inspected)
  frozen_frames   camera frames identical to the previous one (possible frozen feed; still inspected)
"""
from __future__ import annotations

import collections
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from piad_ec.acquisition.camera import CameraError, SourceFailed
from piad_ec.acquisition.frames import CapturedFrame, FrameFailure, InvalidImage
from piad_ec.acquisition.queue import FrameQueue, QueueClosed
from piad_ec.inference.record import utc_now
from piad_ec.service.db import ACTIVE_SESSION_STATES, InspectionDB

log = logging.getLogger("piad_ec.acquisition")
OUTCOME_KEYS = ("ACCEPT", "REJECT", "REVIEW", "SYSTEM_FAILURE")
SNAPSHOT_EVENT = "acquisition_snapshot"
SNAPSHOT_FIELDS = ("captured", "dropped", "cancelled", "read_failed", "frozen_frames", "backpressure_waits",
                   "backpressure_ms")
STOP_MODES = ("drain", "cancel")


class SessionError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail = status, code, message, detail or {}


class PipelineRejected(Exception):
    """The pipeline refused a frame (e.g. invalid image); counted as submit_failed with ``reason``."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass
class SourceSpec:
    """A validated source configuration, built by the application layer."""
    source_type: str                 # folder / device_camera / browser_camera
    mode: str                        # pull / push
    config: dict                     # public configuration (JSON; stored and returned; no absolute paths)
    make: Callable[[], object]       # creates the source object
    queue_policy: str
    queue_capacity: int
    total: int | None = None         # folder: number of files (progress)
    listing: dict | None = None      # folder: listing summary (files, ignored, order, listing_sha256)


@dataclass
class ManagerSettings:
    inspection_workers: int = 2
    flush_s: float = 1.0
    max_listed_failures: int = 50
    stop_timeout_s: float = 60.0
    worker_poll_s: float = 0.1


def _new_counters() -> dict:
    return {"captured": 0, "read_failed": 0, "dropped": 0, "cancelled": 0, "submitted": 0, "processed": 0,
            "submit_failed": 0, "outcomes": {k: 0 for k in OUTCOME_KEYS}, "duplicate_content": 0,
            "frozen_frames": 0, "client_skipped": 0, "ingest_refused": 0}


@dataclass
class Session:
    session_id: str
    spec: SourceSpec
    category_key: str
    policy_id: str | None
    replay_of: str | None
    state: str = "created"
    created_utc: str = field(default_factory=utc_now)
    started_utc: str | None = None
    stopped_utc: str | None = None
    end_reason: str | None = None
    error: dict | None = None
    counters: dict = field(default_factory=_new_counters)
    source: object = None
    queue: FrameQueue | None = None
    failures: collections.deque = field(default_factory=lambda: collections.deque(maxlen=50))
    cancelled_names: collections.deque = field(default_factory=lambda: collections.deque(maxlen=200))
    dropped_examples: collections.deque = field(default_factory=lambda: collections.deque(maxlen=20))
    last_item: dict | None = None
    busy_workers: int = 0
    stop_mode: str | None = None
    seen_sha: set = field(default_factory=set)
    # timing
    t_started: float | None = None
    t_paused: float | None = None
    paused_s: float = 0.0
    t_ended: float | None = None
    t_push_ref: float = 0.0          # browser camera: idle timeout reference (start / resume)
    # synchronisation
    lock: threading.RLock = field(default_factory=threading.RLock)
    stop_evt: threading.Event = field(default_factory=threading.Event)
    cancel_evt: threading.Event = field(default_factory=threading.Event)
    resume_evt: threading.Event = field(default_factory=threading.Event)
    acq_done: threading.Event = field(default_factory=threading.Event)
    ended: threading.Event = field(default_factory=threading.Event)
    supervisor: threading.Thread | None = None
    source_failure: dict | None = None
    last_snapshot: tuple | None = None
    ending: bool = False             # _end in progress (final records being written)

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_SESSION_STATES

    def active_s(self) -> float:
        if self.t_started is None:
            return 0.0
        end = self.t_ended or time.monotonic()
        paused = self.paused_s + ((time.monotonic() - self.t_paused) if self.t_paused and not self.t_ended else 0.0)
        return max(0.0, end - self.t_started - paused)


class AcquisitionManager:
    def __init__(self, db: InspectionDB, pipeline: Callable[[CapturedFrame, Session], dict],
                 settings: ManagerSettings | None = None, summarize: Callable[[str], dict] | None = None):
        """``pipeline(frame, session) -> dict`` runs one frame through inspection and returns at least
        {item_id, outcome}; it raises PipelineRejected for frames it refuses. ``summarize(session_id)`` builds the
        stored-records part of a session summary (application layer)."""
        self.db, self.pipeline, self.settings = db, pipeline, settings or ManagerSettings()
        self.summarize = summarize
        self.listeners: list[Callable[[dict], None]] = []   # live updates: called with the session view
        self._lock = threading.RLock()
        self._active: Session | None = None
        self._recent: collections.OrderedDict[str, Session] = collections.OrderedDict()
        self.interrupted = db.interrupt_active_sessions("backend restarted while the session was active")
        for sid in self.interrupted:
            db.add_event(None, "session_interrupted", {"session_id": sid})

    # ------------------------------------------------------------------ queries
    def active(self) -> Session | None:
        with self._lock:
            return self._active if self._active is not None and self._active.active else None

    def _get(self, sid: str) -> Session | None:
        with self._lock:
            if self._active is not None and self._active.session_id == sid:
                return self._active
            return self._recent.get(sid)

    def forget(self, sids) -> None:
        """Drop ended sessions from the in-memory cache (after their records were deleted), so a deleted session is
        not served again from memory. The active session is never forgotten."""
        with self._lock:
            for sid in sids:
                s = self._recent.get(sid)
                if s is not None and not s.active:
                    del self._recent[sid]
                if self._active is not None and self._active.session_id == sid and not self._active.active:
                    self._active = None           # the last session stays here after it ends, until the next one

    def view(self, sid: str) -> dict:
        s = self._get(sid)
        if s is not None:
            return self._view(s)
        row = self.db.session(sid)
        if row is None:
            raise SessionError(404, "session_not_found", "unknown session id")
        return self._stored_view(row)

    def current(self) -> dict | None:
        s = self.active()
        return self._view(s) if s else None

    def list(self, limit: int = 20, offset: int = 0) -> dict:
        rows = self.db.sessions(limit=limit, offset=offset)
        return {"total": self.db.count_sessions(), "limit": limit, "offset": offset,
                "sessions": [self._view(self._get(r["session_id"])) if self._get(r["session_id"]) else
                             self._stored_view(r, brief=True) for r in rows]}

    def overview(self) -> dict:
        s = self.active()
        last = next(reversed(self._recent.values()), None) if self._recent else None
        return {"active_session": None if s is None else {
                    "session_id": s.session_id, "source_type": s.spec.source_type, "state": s.state,
                    "category_key": s.category_key, "queue": s.queue.status() if s.queue is not None else None,
                    "busy_workers": s.busy_workers},
                "inspection_workers": self.settings.inspection_workers,
                "last_session": None if last is None or last is s else {
                    "session_id": last.session_id, "source_type": last.spec.source_type, "state": last.state,
                    "end_reason": last.end_reason},
                "interrupted_at_startup": list(self.interrupted)}

    def _notify(self, s: Session) -> None:
        """Send the session view to the listeners (state changes, counter flushes); never raises."""
        if not self.listeners:
            return
        try:
            from piad_ec.service.db import json_safe
            v = json_safe(self._view(s))
        except Exception:  # noqa: BLE001
            log.exception("session view for listeners failed")
            return
        for fn in list(self.listeners):
            try:
                fn(v)
            except Exception:  # noqa: BLE001
                log.exception("session listener failed")

    # ------------------------------------------------------------------ lifecycle
    def create(self, spec: SourceSpec, *, category_key: str, policy_id: str | None, replay_of: str | None = None,
               replace_active: bool = False) -> dict:
        with self._lock:
            cur = self.active()
            if cur is not None:
                if not replace_active:
                    raise SessionError(409, "source_busy",
                                       f"a {cur.spec.source_type} session is {cur.state}; stop it first or set "
                                       "replace_active", {"active_session_id": cur.session_id,
                                                          "active_source_type": cur.spec.source_type})
            if cur is not None:     # source switch: stop the current session (drain) before creating the new one
                self._stop(cur, "drain", "replaced_by_new_session")
            s = Session(str(uuid.uuid4()), spec, category_key, policy_id, replay_of,
                        failures=collections.deque(maxlen=self.settings.max_listed_failures))
            self.db.create_session(session_id=s.session_id, source_type=spec.source_type, category_key=category_key,
                                   policy_id=policy_id, config=spec.config, replay_of=replay_of)
            self._event(s, "session_created", {"source_type": spec.source_type, "config": spec.config,
                                               "replay_of": replay_of})
            self._active = s
            self._remember(s)
        self._notify(s)
        return self._view(s)

    def start(self, sid: str) -> dict:
        s = self._require(sid)
        with s.lock:
            if s.state != "created":
                raise SessionError(409, "invalid_transition", f"cannot start a session that is {s.state}")
            try:
                s.source = s.spec.make()
                c = s.spec.config                  # settings changed after creation (reconfigure) apply from the start
                if hasattr(s.source, "set_pacing") and "interval_ms" in c and "speed" in c:
                    s.source.set_pacing(c["interval_ms"], c["speed"])
                elif s.spec.source_type == "device_camera" and c.get("interval_ms") is not None:
                    s.source.interval_s = float(c["interval_ms"]) / 1e3
                if s.spec.mode == "pull":
                    s.source.open()
            except (CameraError, OSError, ValueError) as e:
                code = getattr(e, "code", type(e).__name__)
                s.error = {"code": code, "message": str(e)}
                self._end(s, "failed", f"source_open_failed:{code}")
                raise SessionError(503, "source_unavailable", f"source could not be opened: {e}",
                                   {"source_error": code, "session_id": sid}) from e
            s.queue = FrameQueue(s.spec.queue_capacity, s.spec.queue_policy)
            s.state = "running"
            s.started_utc, s.t_started = utc_now(), time.monotonic()
            s.t_push_ref = s.t_started
            s.resume_evt.set()
            self.db.update_session(sid, state="running", started=True)
            self._event(s, "session_started", {"queue_capacity": s.queue.capacity, "queue_policy": s.queue.policy,
                                               "inspection_workers": self.settings.inspection_workers})
            self._record_snapshot(s, force=True)       # baseline (all zero) for date-range differences
            s.supervisor = threading.Thread(target=self._supervise, args=(s,), name=f"acq-sup-{sid[:8]}", daemon=True)
            s.supervisor.start()
        self._notify(s)
        return self._view(s)

    def pause(self, sid: str) -> dict:
        s = self._require(sid)
        with s.lock:
            if s.state != "running":
                raise SessionError(409, "invalid_transition", f"cannot pause a session that is {s.state}")
            s.state, s.t_paused = "paused", time.monotonic()
            s.resume_evt.clear()
            self.db.update_session(sid, state="paused")
            self._event(s, "session_paused", {})
        self._notify(s)
        return self._view(s)

    def resume(self, sid: str) -> dict:
        s = self._require(sid)
        with s.lock:
            if s.state != "paused":
                raise SessionError(409, "invalid_transition", f"cannot resume a session that is {s.state}")
            s.paused_s += time.monotonic() - (s.t_paused or time.monotonic())
            s.t_paused, s.state = None, "running"
            s.t_push_ref = time.monotonic()
            s.resume_evt.set()
            self.db.update_session(sid, state="running")
            self._event(s, "session_resumed", {})
        self._notify(s)
        return self._view(s)

    def stop(self, sid: str, mode: str = "drain", reason: str = "user_stop", wait: bool = True) -> dict:
        if mode not in STOP_MODES:
            raise SessionError(422, "invalid_stop_mode", f"mode must be one of {STOP_MODES}")
        s = self._require(sid)
        self._stop(s, mode, reason, wait)
        return self._view(s)

    # live pacing limits per source type: (key, minimum, maximum)
    LIVE_LIMITS = {"folder": {"interval_ms": (0.0, 60000.0), "speed": (0.1, 20.0)},
                   "device_camera": {"interval_ms": (50.0, 60000.0)},
                   "browser_camera": {"interval_ms": (100.0, 60000.0)}}

    def reconfigure(self, sid: str, changes: dict) -> dict:
        """Change the pacing of a created / running / paused session without restarting it. Values are validated
        against ``LIVE_LIMITS``; the change is applied under the session lock, recorded in the session's stored
        configuration and as a ``session_reconfigured`` event, and pushed to the live-update listeners. The
        acquisition thread picks the new interval up on its next cycle (folder / device camera); a browser camera
        applies it in the browser (the server records it and returns it in the session view)."""
        s = self._require(sid)
        limits = self.LIVE_LIMITS.get(s.spec.source_type, {})
        if not isinstance(changes, dict) or not changes:
            raise SessionError(422, "invalid_config", "send at least one setting to change")
        unknown = set(changes) - set(limits)
        if unknown:
            raise SessionError(422, "invalid_config", f"cannot change {sorted(unknown)} of a {s.spec.source_type} "
                                                      f"session; live settings: {sorted(limits)}")
        new = {}
        for k, v in changes.items():
            lo, hi = limits[k]
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise SessionError(422, "invalid_config", f"{k} must be a number") from None
            if not (lo <= x <= hi) or x != x:
                raise SessionError(422, "invalid_config", f"{k} must be between {lo:g} and {hi:g}")
            new[k] = x
        with s.lock:
            if s.state not in ("created", "running", "paused"):
                raise SessionError(409, "invalid_transition", f"cannot change the settings of a session that is {s.state}")
            old = {k: s.spec.config.get(k) for k in new}
            cfg = {**s.spec.config, **new}
            if s.spec.source_type == "folder":
                cfg["effective_interval_ms"] = cfg["interval_ms"] / cfg["speed"]
                if s.source is not None:
                    s.source.set_pacing(cfg["interval_ms"], cfg["speed"])
            elif s.spec.source_type == "device_camera" and s.source is not None:
                s.source.interval_s = cfg["interval_ms"] / 1e3
            cfg["config_version"] = int(s.spec.config.get("config_version", 0)) + 1
            s.spec.config = cfg
            self.db.update_session_config(sid, cfg)
            self._event(s, "session_reconfigured", {"changed": new, "previous": old,
                                                    "config_version": cfg["config_version"]})
        self._notify(s)
        return self._view(s)

    def source_error(self, sid: str, code: str, message: str) -> dict:
        """A client-side source failure (browser camera: permission revoked, track ended / disconnected)."""
        s = self._require(sid)
        if s.spec.mode != "push":
            raise SessionError(409, "wrong_source", "only browser-camera sessions accept client source errors")
        with s.lock:
            if s.state not in ("running", "paused"):
                raise SessionError(409, "invalid_transition", f"session is {s.state}")
            s.source_failure = {"code": code, "message": message, "reported_by": "browser"}
            if s.source is not None:
                s.source.client_state = {"state": code, "message": message, "utc": utc_now()}
        self._event(s, "source_failed", s.source_failure)
        self._stop(s, "drain", f"source_failed:{code}", True, failed=True)
        return self._view(s)

    def replay_spec_of(self, sid: str) -> dict:
        row = self.db.session(sid)
        if row is None:
            raise SessionError(404, "session_not_found", "unknown session id")
        return row

    def close(self, timeout_s: float = 30.0) -> None:
        """Stop the active session (drain) and wait for every supervisor still writing its final records, so the
        database is not closed under them."""
        deadline = time.monotonic() + timeout_s
        s = self.active()
        if s is not None:
            self._stop(s, "drain", "backend_shutdown", wait=True, timeout_s=timeout_s)
        with self._lock:
            sessions = list(self._recent.values())
        for r in sessions:
            if r.supervisor is not None and r.supervisor.is_alive():
                r.supervisor.join(max(0.1, deadline - time.monotonic()))

    # ------------------------------------------------------------------ push ingest (browser camera)
    def ingest(self, sid: str, data: bytes, client: dict | None = None) -> dict:
        s = self._get(sid)
        if s is None:
            raise SessionError(404, "session_not_found", "unknown session id")
        if s.spec.mode != "push":
            raise SessionError(409, "wrong_source", "frames can be posted only to a browser-camera session")
        with s.lock:
            if s.state != "running":
                if s.state == "paused":
                    s.counters["ingest_refused"] += 1
                raise SessionError(409, "session_not_running", f"session is {s.state}", {"state": s.state})
            src, q = s.source, s.queue
        try:
            f = src.accept(data, client)
        except InvalidImage as e:
            with s.lock:
                s.counters["read_failed"] += 1
                s.failures.append({"stage": "ingest", "name": f"browser#{src.seq + 1}", "reason": e.reason,
                                   "message": str(e), "utc": utc_now()})
            raise SessionError(415, "invalid_image", str(e)) from e
        with s.lock:
            s.counters["captured"] += 1
            s.counters["frozen_frames"] = src.frozen_frames
            s.counters["client_skipped"] = src.client_skipped
        accepted = self._enqueue(s, f)
        qs = q.status()
        return {"accepted": accepted, "seq": f.seq, "item_ref": f"{sid}:{f.seq}", "queue_depth": qs["depth"],
                "queue_capacity": qs["capacity"], "dropped_total": s.counters["dropped"],
                "note": "queued for inspection; the decision is recorded asynchronously"}

    # ------------------------------------------------------------------ internals
    def _require(self, sid: str) -> Session:
        s = self._get(sid)
        if s is None:
            if self.db.session(sid) is not None:
                raise SessionError(409, "session_ended", "the session has ended (not active in this process)")
            raise SessionError(404, "session_not_found", "unknown session id")
        return s

    def _remember(self, s: Session) -> None:
        self._recent[s.session_id] = s
        while len(self._recent) > 10:
            self._recent.popitem(last=False)

    def _event(self, s: Session, kind: str, detail: dict) -> None:
        self.db.add_event(None, kind, {"session_id": s.session_id, **detail})
        log.info(kind, extra={"session_id": s.session_id, "source_type": s.spec.source_type})

    def _stop(self, s: Session, mode: str, reason: str, wait: bool = True, failed: bool = False,
              timeout_s: float | None = None) -> None:
        with s.lock:
            if s.state == "created":
                self._end(s, "stopped", reason)
                return
            if s.state in ("running", "paused"):
                s.stop_mode = mode
                s.state = "stopping"
                s.end_reason = reason
                if failed:
                    s.error = s.error or s.source_failure
                self.db.update_session(s.session_id, state="stopping")
                self._event(s, "session_stop_requested", {"mode": mode, "reason": reason})
                if s.t_paused is not None:
                    s.paused_s += time.monotonic() - s.t_paused
                    s.t_paused = None
                s.stop_evt.set()
                if mode == "cancel":
                    s.cancel_evt.set()
                    for f in s.queue.drain():
                        self._cancel(s, f)
                s.resume_evt.set()
                if s.spec.mode == "push":
                    s.acq_done.set()
            elif not s.active:
                return
        if s.state == "stopping":
            self._notify(s)
        if wait and s.supervisor is not None:
            s.ended.wait(timeout_s or self.settings.stop_timeout_s)

    def _cancel(self, s: Session, f: CapturedFrame) -> None:
        s.counters["cancelled"] += 1
        s.cancelled_names.append(f.name)

    def _enqueue(self, s: Session, f: CapturedFrame) -> bool:
        f.enqueued_monotonic = time.monotonic()
        try:
            accepted, dropped = s.queue.put(f, abort=s.cancel_evt)
        except QueueClosed:
            accepted, dropped = False, None
        with s.lock:
            if dropped is not None:              # displaced (drop_oldest) or refused (drop_newest)
                s.counters["dropped"] += 1
                s.dropped_examples.append(dropped.name)
            if not accepted and dropped is None:  # block policy aborted by a cancel-stop: the frame in hand
                self._cancel(s, f)
        return accepted

    def _acquire(self, s: Session) -> None:
        """Acquisition thread of a pull source. The next read is due ``src.interval_s`` after the previous read; the
        interval is re-read on every cycle (at most every 0.2 s), so a live pacing change (``reconfigure``) applies
        to the next image without restarting the session. Only this thread reads the source: no frame is read twice."""
        src = s.source
        last_read: float | None = None        # None: read now (start, resume)
        try:
            while not s.stop_evt.is_set():
                if not s.resume_evt.is_set():
                    s.resume_evt.wait(0.2)
                    last_read = None
                    continue
                if last_read is not None:
                    delay = last_read + src.interval_s - time.monotonic()
                    if delay > 0:
                        if s.stop_evt.wait(min(delay, 0.2)):
                            break
                        continue
                if not s.resume_evt.is_set():
                    continue
                t_read = time.monotonic()
                r = src.read(s.stop_evt) if s.spec.source_type == "device_camera" else src.read()
                last_read = t_read
                if r is None:
                    self._event(s, "source_exhausted", {"files": s.spec.total})
                    break
                if isinstance(r, FrameFailure):
                    with s.lock:
                        s.counters["read_failed"] += 1
                        s.failures.append({"stage": "read", "name": r.name, "reason": r.reason, "message": r.message,
                                           "utc": r.utc})
                    self._event(s, "frame_read_failed", {"name": r.name, "reason": r.reason, "message": r.message})
                    continue
                with s.lock:
                    s.counters["captured"] += 1
                    if s.spec.source_type == "folder":
                        if r.sha256 in s.seen_sha:
                            s.counters["duplicate_content"] += 1
                        s.seen_sha.add(r.sha256)
                    else:
                        s.counters["frozen_frames"] = getattr(src, "frozen_frames", 0)
                self._enqueue(s, r)
        except SourceFailed as e:
            if e.code != "stopped":
                s.source_failure = {"code": e.code, "message": str(e), "reported_by": "backend"}
                self._event(s, "source_failed", s.source_failure)
        except Exception as e:  # noqa: BLE001 - an unexpected source error ends the session as failed
            s.source_failure = {"code": "source_error", "message": f"{type(e).__name__}: {e}", "reported_by": "backend"}
            log.exception("acquisition thread error", extra={"session_id": s.session_id})
            self._event(s, "source_failed", s.source_failure)
        finally:
            try:
                src.close()
            except Exception:  # noqa: BLE001
                log.exception("source close failed")
            s.acq_done.set()

    def _work(self, s: Session) -> None:
        q = s.queue
        while True:
            f = q.get(timeout=self.settings.worker_poll_s)
            if f is None:
                if s.acq_done.is_set() and len(q) == 0:
                    return
                continue
            with s.lock:
                s.counters["submitted"] += 1
                s.busy_workers += 1
            try:
                res = self.pipeline(f, s)
                with s.lock:
                    s.counters["processed"] += 1
                    o = res.get("outcome")
                    if o in s.counters["outcomes"]:
                        s.counters["outcomes"][o] += 1
                    s.last_item = {**res, "seq": f.seq, "name": f.name}
            except PipelineRejected as e:
                with s.lock:
                    s.counters["submit_failed"] += 1
                    s.failures.append({"stage": "pipeline", "name": f.name, "seq": f.seq, "reason": e.reason,
                                       "message": str(e), "utc": utc_now()})
                self._event(s, "frame_pipeline_failed", {"name": f.name, "seq": f.seq, "reason": e.reason})
            except Exception as e:  # noqa: BLE001 - one bad frame must not stop the session
                log.exception("pipeline error", extra={"session_id": s.session_id})
                with s.lock:
                    s.counters["submit_failed"] += 1
                    s.failures.append({"stage": "pipeline", "name": f.name, "seq": f.seq, "reason": "error",
                                       "message": f"{type(e).__name__}: {e}", "utc": utc_now()})
                self._event(s, "frame_pipeline_failed", {"name": f.name, "seq": f.seq, "reason": "error",
                                                         "error": f"{type(e).__name__}: {e}"})
            finally:
                with s.lock:
                    s.busy_workers -= 1

    def _supervise(self, s: Session) -> None:
        workers = [threading.Thread(target=self._work, args=(s,), name=f"acq-w{i}-{s.session_id[:8]}", daemon=True)
                   for i in range(self.settings.inspection_workers)]
        for w in workers:
            w.start()
        acq = None
        if s.spec.mode == "pull":
            acq = threading.Thread(target=self._acquire, args=(s,), name=f"acq-src-{s.session_id[:8]}", daemon=True)
            acq.start()
        try:
            last_flush = 0.0
            while True:
                if acq is not None:
                    acq.join(timeout=0.1)
                    if not acq.is_alive() and not s.acq_done.is_set():
                        s.acq_done.set()
                else:
                    s.acq_done.wait(0.1)
                    self._check_idle(s)
                if s.acq_done.is_set():
                    if s.source_failure is not None and s.state in ("running", "paused"):
                        with s.lock:
                            s.state = "stopping"
                            s.end_reason = s.end_reason or f"source_failed:{s.source_failure['code']}"
                            s.error = s.error or s.source_failure
                            if s.t_paused is not None:
                                s.paused_s += time.monotonic() - s.t_paused
                                s.t_paused = None
                        self.db.update_session(s.session_id, state="stopping")
                    s.queue.close()       # no more frames; workers drain what is queued (cancel-stop emptied it)
                    for w in workers:
                        w.join()
                    break
                if time.monotonic() - last_flush >= self.settings.flush_s:
                    self._flush(s)
                    last_flush = time.monotonic()
            if s.source_failure is not None:
                final = "failed"
            elif s.stop_evt.is_set():
                final = "stopped"
            else:
                final = "completed"
            self._end(s, final, s.end_reason or ("source_exhausted" if final == "completed" else None))
        except Exception as e:  # noqa: BLE001 - never leave a session hanging
            log.exception("supervisor error", extra={"session_id": s.session_id})
            s.error = {"code": "supervisor_error", "message": f"{type(e).__name__}: {e}"}
            try:
                self._end(s, "failed", "supervisor_error")
            except Exception:  # noqa: BLE001 - e.g. the database is already closed; the thread must not crash
                log.exception("could not record the end of the session", extra={"session_id": s.session_id})
                s.ended.set()

    def _check_idle(self, s: Session) -> None:
        src = s.source
        if s.state != "running" or src is None or not getattr(src, "idle_timeout_s", 0):
            return
        if src.idle_s(s.t_push_ref) > src.idle_timeout_s:
            with s.lock:
                if s.state != "running":
                    return
                s.state, s.stop_mode, s.end_reason = "stopping", "drain", "client_idle_timeout"
            self.db.update_session(s.session_id, state="stopping")
            self._event(s, "session_stop_requested", {"mode": "drain", "reason": "client_idle_timeout",
                                                      "idle_timeout_s": src.idle_timeout_s})
            s.stop_evt.set()
            s.acq_done.set()

    def _snapshot(self, s: Session) -> dict:
        with s.lock:
            c = {**s.counters, "outcomes": dict(s.counters["outcomes"])}
            return {"counters": c, "queue": s.queue.status() if s.queue is not None else None,
                    "failures": list(s.failures), "cancelled_names": list(s.cancelled_names),
                    "dropped_examples": list(s.dropped_examples), "listing": s.spec.listing,
                    "source": self._source_status(s), "active_s": round(s.active_s(), 3),
                    "last_item": s.last_item, "error": s.error}

    @staticmethod
    def _source_status(s: Session) -> dict | None:
        try:
            return s.source.status() if s.source is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _flush(self, s: Session) -> None:
        self.db.update_session(s.session_id, counters=self._snapshot(s))
        self._record_snapshot(s)
        self._notify(s)

    def _record_snapshot(self, s: Session, force: bool = False) -> None:
        """Cumulative drop / backpressure counters as a timestamped event (``acquisition_snapshot``), written when
        they changed (checked at every counter flush, ~1 s) and at start and end. Date-range totals are differences
        of these snapshots (Phase 6.5)."""
        with s.lock:
            q = s.queue.status() if s.queue is not None else {}
            vals = {"captured": s.counters["captured"], "dropped": s.counters["dropped"],
                    "cancelled": s.counters["cancelled"], "read_failed": s.counters["read_failed"],
                    "frozen_frames": s.counters["frozen_frames"],
                    "backpressure_waits": q.get("backpressure_waits", 0),
                    "backpressure_ms": q.get("backpressure_ms", 0.0)}
        key = tuple(vals[k] for k in SNAPSHOT_FIELDS)
        if not force and key == s.last_snapshot:
            return
        s.last_snapshot = key
        self.db.add_event(None, SNAPSHOT_EVENT, {"session_id": s.session_id, "source_type": s.spec.source_type,
                                                 "queue_policy": s.spec.queue_policy, **vals})

    def _end(self, s: Session, state: str, reason: str | None) -> None:
        """Write the final records FIRST, then publish the end state: a caller that sees the session ended (and may
        shut the backend down) can rely on everything being stored (Phase 6.6 fix of a shutdown race)."""
        with s.lock:
            if s.ended.is_set() or s.ending:
                return
            s.ending = True
            s.end_reason = reason
            s.stopped_utc = utc_now()
            s.t_ended = time.monotonic()
            if s.t_paused is not None:
                s.paused_s += s.t_ended - s.t_paused
                s.t_paused = None
            if s.queue is not None:
                s.queue.close()
        try:
            if s.t_started is not None:
                self._record_snapshot(s, force=True)   # final cumulative values
            snap = self._snapshot(s)
            if self.summarize is not None and s.t_started is not None:
                try:
                    snap["summary"] = self.summarize(s.session_id)
                except Exception as e:  # noqa: BLE001
                    snap["summary"] = {"error": f"{type(e).__name__}: {e}"}
            err = s.error["message"] if s.error else None
            self.db.update_session(s.session_id, state=state, counters=snap, stopped=True, end_reason=reason or "",
                                   error=err)
            self._event(s, "session_ended", {"state": state, "end_reason": reason, "counters": snap["counters"],
                                             "error": s.error})
        finally:
            with s.lock:
                s.state = state                        # published only now (records written, or the write failed)
            s.ended.set()
        self._notify(s)

    # ------------------------------------------------------------------ views
    def _view(self, s: Session) -> dict:
        snap = self._snapshot(s)
        c = snap["counters"]
        v = {"session_id": s.session_id, "source_type": s.spec.source_type, "mode": s.spec.mode,
             "category_key": s.category_key, "policy_id": s.policy_id, "state": s.state,
             "active": s.active, "config": s.spec.config, "replay_of": s.replay_of,
             "created_utc": s.created_utc, "started_utc": s.started_utc, "stopped_utc": s.stopped_utc,
             "end_reason": s.end_reason, "error": s.error, "stop_mode": s.stop_mode,
             "active_s": snap["active_s"], "counters": c, "failed": c["read_failed"] + c["submit_failed"],
             "queue": snap["queue"], "busy_workers": s.busy_workers,
             "inspection_workers": self.settings.inspection_workers, "source": snap["source"],
             "listing": s.spec.listing, "failures": snap["failures"], "cancelled_names": snap["cancelled_names"],
             "dropped_examples": snap["dropped_examples"], "last_item": snap["last_item"],
             "throughput_per_s": (c["processed"] / snap["active_s"]) if snap["active_s"] > 0 else None,
             "accounting": self._accounting(s, c, snap["queue"])}
        if s.spec.total is not None:
            src = snap["source"] or {}
            done = c["processed"] + c["submit_failed"] + c["read_failed"] + c["dropped"] + c["cancelled"]
            v["progress"] = {"total": s.spec.total, "read": src.get("position", 0), "done": done,
                             "remaining": s.spec.total - src.get("position", 0),
                             "fraction": done / s.spec.total if s.spec.total else 1.0,
                             "current_file": src.get("current_file")}
        if s.ended.is_set():
            row = self.db.session(s.session_id)
            v["summary"] = (row or {}).get("counters", {}).get("summary")
        return v

    @staticmethod
    def _accounting(s: Session, c: dict, q: dict | None) -> dict:
        depth = q["depth"] if q else 0
        in_flight = c["submitted"] - c["processed"] - c["submit_failed"]
        balanced = c["captured"] == c["submitted"] + c["dropped"] + c["cancelled"] + depth
        return {"in_queue": depth, "in_flight": in_flight,
                "rule": "captured = submitted + dropped + cancelled + in_queue (+ 1 frame being enqueued); "
                        "submitted = processed + submit_failed + in_flight",
                "balanced_now": balanced and in_flight >= 0,
                "final": None if not s.ended.is_set() else (balanced and in_flight == 0)}

    def _stored_view(self, row: dict, brief: bool = False) -> dict:
        snap = row.get("counters") or {}
        c = snap.get("counters") or {}
        v = {"session_id": row["session_id"], "source_type": row["source_type"], "category_key": row["category_key"],
             "policy_id": row["policy_id"], "state": row["state"], "active": False, "config": row["config"],
             "replay_of": row.get("replay_of"), "created_utc": row["created_utc"], "started_utc": row["started_utc"],
             "stopped_utc": row["stopped_utc"], "end_reason": row.get("end_reason"), "error": snap.get("error"),
             "counters": c, "failed": c.get("read_failed", 0) + c.get("submit_failed", 0),
             "active_s": snap.get("active_s"), "queue": snap.get("queue"), "listing": snap.get("listing"),
             "stored": True}
        if not brief:
            v.update(failures=snap.get("failures", []), cancelled_names=snap.get("cancelled_names", []),
                     dropped_examples=snap.get("dropped_examples", []), last_item=snap.get("last_item"),
                     source=snap.get("source"), summary=snap.get("summary"))
        return v
