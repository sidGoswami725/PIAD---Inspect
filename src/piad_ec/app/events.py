"""Live updates for the dashboard: an in-process event bus and its Server-Sent-Events stream (``GET /api/v1/events``).

Events (``event:`` field / JSON ``data:``):
  inspection  one row per FINAL decision (the history row of the inspection). ``id:`` = the decision's sequence
              number in the database (``decisions`` rowid, increasing in decision order), so a reconnecting browser
              (``Last-Event-ID`` header, or ``?since=`` for a fresh connection) gets exactly the decisions it missed,
              replayed from the database before live events; the stream never sends one inspection twice;
  session     the acquisition session view, on every state change and once per counter flush while active;
  resync      the client must reload its state (replay truncated, or the client fell too far behind);
  hello       first event of every connection (server time, latest decision sequence).
A comment line is sent every 15 s as a heartbeat. Streams end as soon as the server starts shutting down.

Publishers run in worker threads; every subscriber owns an asyncio queue fed with ``call_soon_threadsafe``. A slow
subscriber's queue is bounded: overflow drops events for that subscriber only and triggers ``resync``.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field

REPLAY_LIMIT = 500
HEARTBEAT_S = 15.0


@dataclass
class Event:
    kind: str
    data: dict
    id: int | None = None

    def encode(self) -> str:
        head = f"id: {self.id}\n" if self.id is not None else ""
        return f"{head}event: {self.kind}\ndata: {json.dumps(self.data, separators=(',', ':'), default=str)}\n\n"


@dataclass(eq=False)
class Subscription:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    overflow: bool = False

    def offer(self, ev: Event) -> None:          # runs in the subscriber's event loop
        if self.queue.full():
            self.overflow = True
            return
        self.queue.put_nowait(ev)


@dataclass
class EventBus:
    max_queue: int = 1000
    _subs: set = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    closed: threading.Event = field(default_factory=threading.Event)
    published: int = 0

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> Subscription:
        s = Subscription(loop, asyncio.Queue(self.max_queue))
        with self._lock:
            self._subs.add(s)
        return s

    def unsubscribe(self, s: Subscription) -> None:
        with self._lock:
            self._subs.discard(s)

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, kind: str, data: dict, id: int | None = None) -> None:
        """Thread-safe; never raises (a closed event loop just loses its subscriber)."""
        ev = Event(kind, data, id)
        with self._lock:
            subs = list(self._subs)
            self.published += 1
        for s in subs:
            try:
                s.loop.call_soon_threadsafe(s.offer, ev)
            except RuntimeError:                  # loop closed
                self.unsubscribe(s)

    def close(self) -> None:
        self.closed.set()


async def stream(bus: EventBus, *, replay, last_id: int | None, latest_seq, stopping, hello: dict):
    """Async generator of SSE text. ``replay(last_id, limit)`` -> rows (dicts with decision_seq, item_id) decided
    after ``last_id``; ``latest_seq()`` -> newest decision sequence; ``stopping()`` -> True when shutting down."""
    sub = bus.subscribe(asyncio.get_running_loop())
    try:
        yield "retry: 3000\n\n"
        yield Event("hello", {**hello, "latest_decision_seq": await asyncio.to_thread(latest_seq),
                              "replay_from": last_id}).encode()
        sent: set[str] = set()
        if last_id is not None:
            rows = await asyncio.to_thread(replay, last_id, REPLAY_LIMIT)
            if len(rows) >= REPLAY_LIMIT:
                yield Event("resync", {"reason": "replay_truncated", "limit": REPLAY_LIMIT}).encode()
            for r in rows:
                sent.add(r["item_id"])
                yield Event("inspection", r, r.get("decision_seq")).encode()
        last_beat = time.monotonic()
        while not (bus.closed.is_set() or stopping()):
            try:
                ev = await asyncio.wait_for(sub.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                if sub.overflow:
                    sub.overflow = False
                    yield Event("resync", {"reason": "client_too_slow"}).encode()
                if time.monotonic() - last_beat >= HEARTBEAT_S:
                    last_beat = time.monotonic()
                    yield ": heartbeat\n\n"
                continue
            if ev.kind == "inspection" and ev.data.get("item_id") in sent:
                continue                          # already replayed from the database
            yield ev.encode()
    finally:
        bus.unsubscribe(sub)
