"""Image sources and actuators that need no hardware. A webcam source is a placeholder until a camera is attached."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from piad_ec.inference.record import utc_now
from piad_ec.service.ports import ActuationResult, Frame, SourceUnavailable


class FolderReplaySource:
    """Replays existing image files in the given order (read-only; e.g. PIAD test images as a simulated line)."""

    def __init__(self, paths: list[str | Path], category_key: str, deadline_ms: float | None = None,
                 run_tag: str | None = None):
        self._paths = [Path(p) for p in paths]
        self.category_key, self.deadline_ms = category_key, deadline_ms
        self.run_tag = run_tag or utc_now()  # item_ref = <run_tag>:<index>: one physical item per replayed frame
        self._i = 0
        self._lock = threading.Lock()

    def next_frame(self) -> Frame | None:
        with self._lock:
            if self._i >= len(self._paths):
                return None
            i, p = self._i, self._paths[self._i]
            self._i += 1
        return Frame(p, utc_now(), self.category_key, p.name, self.deadline_ms, item_ref=f"{self.run_tag}:{i}",
                     capture_monotonic=time.monotonic())


class WebcamSource:
    """Placeholder for the Logitech webcam. No camera is assumed: constructing it raises SourceUnavailable until a
    capture backend is implemented and a device is attached."""

    def __init__(self, device_index: int = 0, **_):
        raise SourceUnavailable(f"webcam {device_index}: no capture backend implemented / no camera attached")


class LoggingActuator:
    """Simulated actuator: records commands in memory (no physical actuator). ``fail_for``: commands that report a
    simulated failure."""

    name = "logging-actuator"
    simulated = True

    def __init__(self, fail_for: set[str] | None = None):
        self.commands: list[tuple[str, str]] = []
        self._fail_for = fail_for or set()
        self._lock = threading.Lock()

    def actuate(self, item_id: str, command: str) -> ActuationResult:
        with self._lock:
            self.commands.append((item_id, command))
        if command in self._fail_for:
            return ActuationResult(False, "simulated actuator failure")
        return ActuationResult(True, "logged")


class SimulatedActuator:
    """Software simulation of the reject gate: logs each command (structured log) and reports success. Nothing
    physical is driven. The coordinator stores every command in the inspection DB (``actuations``). ``fail_for``:
    commands that report a simulated failure (fault demonstrations / tests). A physical driver (LED, relay, PLC)
    implements the same ``Actuator`` port with ``simulated = False``."""

    simulated = True

    def __init__(self, name: str = "simulated-reject-gate", fail_for: set[str] | None = None):
        self.name = name
        self._fail_for = set(fail_for or ())
        self._log = logging.getLogger("piad_ec.actuator")

    def actuate(self, item_id: str, command: str) -> ActuationResult:
        ok = command not in self._fail_for
        self._log.info("actuator command", extra={"actuator": self.name, "inspection_id": item_id, "command": command,
                                                   "simulated": True, "ok": ok})
        return ActuationResult(ok, "simulated" if ok else "simulated failure")
