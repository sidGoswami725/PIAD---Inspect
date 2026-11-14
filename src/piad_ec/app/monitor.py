"""Live system status (Phase 6.7): a background thread re-checks the cloud service every ``cloud.status_poll_s`` seconds
(default 2 s, a fresh probe that also refreshes the readiness cache) and publishes a ``system`` live-update event when
the cloud reachability or the readiness status changes. The dashboard updates its status bar on that event instead
of waiting for its 10 s poll (Phase 6.4 showed a stale cloud state for up to about 15 s)."""
from __future__ import annotations

import logging
import threading

from piad_ec.inference.record import utc_now

log = logging.getLogger("piad_ec.app.monitor")


class StatusMonitor:
    def __init__(self, ctx, interval_s: float = 2.0):
        self.ctx, self.interval_s = ctx, float(interval_s)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="status-monitor", daemon=True)
        self.last: dict | None = None
        self.changes = 0

    def start(self) -> "StatusMonitor":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self.interval_s + 5)

    def snapshot(self) -> dict:
        from piad_ec.app.services import readiness
        p = self.ctx.cloud_probe(force=True)
        rd = readiness(self.ctx)[1]
        return {"readiness": rd["status"], "cloud": {"configured": p["configured"], "reachable": p["reachable"], "status": p["status"]},
                "utc": utc_now()}

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                s = self.snapshot()
                key = (s["readiness"], s["cloud"]["reachable"], s["cloud"]["status"])
                if self.last is None or key != (self.last["readiness"], self.last["cloud"]["reachable"], self.last["cloud"]["status"]):
                    if self.last is not None:
                        self.changes += 1
                        self.ctx.db.add_event(None, "system_status_changed", {"readiness": s["readiness"], "cloud": s["cloud"]})
                        log.info("system status changed", extra={"readiness": s["readiness"], "cloud_reachable": s["cloud"]["reachable"]})
                    self.last = s
                    if self.ctx.events is not None:
                        self.ctx.events.publish("system", s)
            except Exception:  # noqa: BLE001 - the monitor must never stop the application
                log.exception("status monitor check failed")
            self._stop.wait(self.interval_s)
