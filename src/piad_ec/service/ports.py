"""Replaceable interfaces between the coordinator and the outside world (camera, models, actuator)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Frame:
    """One captured image of one item. ``image_path`` is a local file (the camera service writes frames to disk)."""
    image_path: Path
    capture_utc: str
    category_key: str
    source_ref: str            # e.g. replayed file name or camera frame counter
    deadline_ms: float | None  # time from capture until the decision must be final (conveyor: D / V − actuation)
    item_ref: str | None = None  # external identity of the physical item (conveyor tracking id); idempotency key
    capture_monotonic: float | None = None  # time.monotonic() at capture: the deadline is counted from here
    meta: dict | None = None  # stored with the inspection: session_id, source_type, filename, frame_seq,
    #                           submitted_utc, image_ref, image_sha256, thumb_ref (piad_ec.service.db.ITEM_META_FIELDS)


class SourceUnavailable(RuntimeError):
    """The image source cannot deliver frames (e.g. no webcam connected)."""


@runtime_checkable
class ImageSource(Protocol):
    def next_frame(self) -> Frame | None:
        """Next frame, or None when the source is exhausted."""


@runtime_checkable
class Inference(Protocol):
    role: str  # "edge" or "cloud"

    def predict(self, frame: Frame, image_id: str, queue_ms: float | None = None) -> dict:
        """Return one ``piad_ec.inference/1`` record. Failures are records with status error/timeout/rejected_input;
        implementations may still raise (e.g. connection loss) - the coordinator treats that as unavailable.
        Optional extension for remote adapters: ``pop_transport(request_id) -> dict | None`` returns the call's
        transport timings (HTTP round trip, service time), which the coordinator stores with the record."""


@dataclass(frozen=True)
class ActuationResult:
    ok: bool
    detail: str = ""


@runtime_checkable
class Actuator(Protocol):
    name: str          # recorded with every command
    simulated: bool    # True for software actuators (recorded; a physical driver sets False)

    def actuate(self, item_id: str, command: str) -> ActuationResult:
        """Execute the final command, called at most once per item: PASS (accept), REJECT (divert as defective),
        HOLD_FOR_REVIEW (uncertain, hold for a human) or SAFE_HOLD (system failure: no verdict; safe operational
        hold). The coordinator stores every command and its result."""
