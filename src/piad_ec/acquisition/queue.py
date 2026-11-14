"""Bounded frame queue between acquisition and the inspection workers.

Policies (per session):
  block        the producer waits for free space (backpressure). Used by folder replay: no image is ever dropped;
               reading pauses while the queue is full and continues when the workers free a slot.
  drop_oldest  a full queue discards its oldest frame to admit the new one (cameras: the freshest frame matters).
  drop_newest  a full queue refuses the new frame.
Dropped frames are counted (``dropped``) and returned to the caller, so the session can record them. The queue never
holds more than ``capacity`` frames, so memory is bounded by capacity x maximum frame size.
"""
from __future__ import annotations

import collections
import threading
import time

POLICIES = ("block", "drop_oldest", "drop_newest")


class QueueClosed(RuntimeError):
    pass


class FrameQueue:
    def __init__(self, capacity: int, policy: str = "block"):
        if capacity < 1:
            raise ValueError("queue capacity must be >= 1")
        if policy not in POLICIES:
            raise ValueError(f"queue policy must be one of {POLICIES}")
        self.capacity, self.policy = int(capacity), policy
        self._q: collections.deque = collections.deque()
        self._cv = threading.Condition()
        self._closed = False
        self.put_count = 0
        self.get_count = 0
        self.dropped = 0
        self.high_water = 0
        self.blocked_puts = 0          # puts that had to wait for space (backpressure events)
        self.blocked_ms = 0.0          # total producer wait

    # ------------------------------------------------------------------ producer
    def put(self, item, *, abort: threading.Event | None = None, poll_s: float = 0.05):
        """Add ``item``. Returns (accepted, dropped_item_or_None).

        block: waits for space; returns (False, None) if ``abort`` is set or the queue is closed while waiting.
        drop_oldest: always accepted; a displaced item is returned. drop_newest: (False, item) when full."""
        with self._cv:
            if self._closed:
                raise QueueClosed("queue closed")
            dropped = None
            if len(self._q) >= self.capacity:
                if self.policy == "drop_oldest":
                    dropped = self._q.popleft()
                    self.dropped += 1
                elif self.policy == "drop_newest":
                    self.dropped += 1
                    return False, item
                else:
                    t0 = time.monotonic()
                    self.blocked_puts += 1
                    while len(self._q) >= self.capacity and not self._closed and not (abort and abort.is_set()):
                        self._cv.wait(poll_s)
                    self.blocked_ms += (time.monotonic() - t0) * 1e3
                    if self._closed or len(self._q) >= self.capacity:
                        return False, None
            self._q.append(item)
            self.put_count += 1
            self.high_water = max(self.high_water, len(self._q))
            self._cv.notify_all()
            return True, dropped

    # ------------------------------------------------------------------ consumer
    def get(self, timeout: float | None = None):
        """Next item, or None after ``timeout`` / when closed and empty."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cv:
            while not self._q:
                if self._closed:
                    return None
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return None
                self._cv.wait(left if left is not None else 0.5)
            item = self._q.popleft()
            self.get_count += 1
            self._cv.notify_all()
            return item

    def drain(self) -> list:
        """Remove and return every queued item (stop with cancel)."""
        with self._cv:
            items = list(self._q)
            self._q.clear()
            self._cv.notify_all()
            return items

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    def wait_empty(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._cv:
            while self._q:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(min(left, 0.1))
            return True

    def __len__(self) -> int:
        with self._cv:
            return len(self._q)

    def status(self) -> dict:
        with self._cv:
            return {"capacity": self.capacity, "policy": self.policy, "depth": len(self._q),
                    "high_water": self.high_water, "put": self.put_count, "taken": self.get_count,
                    "dropped": self.dropped, "backpressure_waits": self.blocked_puts,
                    "backpressure_ms": round(self.blocked_ms, 1), "closed": self._closed}
