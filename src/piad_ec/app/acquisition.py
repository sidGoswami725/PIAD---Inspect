"""Application glue for image acquisition: request validation -> source specs, the pipeline callable used by the
inspection workers, session summaries from stored records, and source discovery (types, devices, folders).

Every acquired frame goes through ``services.process_image`` - the same path as an API upload - so folder replay,
device camera and browser camera all use the existing coordinator, routing policy, database and actuator.
"""
from __future__ import annotations

import csv
import time
from pathlib import Path, PurePosixPath
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from piad_ec.acquisition.browser import BrowserCameraSource
from piad_ec.acquisition.camera import DeviceCameraSource, device_path, list_devices, parse_device
from piad_ec.acquisition.folder import FolderError, FolderRoots, FolderSource, dataset_category, list_images
from piad_ec.acquisition.manager import (AcquisitionManager, ManagerSettings, PipelineRejected, SessionError,
                                         SourceSpec)
from piad_ec import PROJECT_ROOT
from piad_ec.service.db import json_safe

SOURCE_TYPES = ("folder", "device_camera", "browser_camera")
API = "/api/v1"
AUTO_CATEGORY = "auto"        # folder sessions: the category of every image is taken from where it is stored


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FolderSessionConfig(_Strict):
    root: str = Field(min_length=1, max_length=64)
    path: str = Field("", max_length=1024)
    order: Literal["natural", "name", "mtime", "shuffle"] | None = None
    seed: int | None = Field(None, ge=0, le=2**31 - 1)
    recursive: bool | None = None
    interval_ms: float | None = Field(None, ge=0, le=60000)
    speed: float | None = Field(None, gt=0, le=100)
    queue_capacity: int | None = Field(None, ge=1)


class DeviceCameraSessionConfig(_Strict):
    device: int | str | None = None
    interval_ms: float | None = Field(None, ge=50, le=60000)
    width: int | None = Field(None, ge=16, le=8192)
    height: int | None = Field(None, ge=16, le=8192)
    fps: float | None = Field(None, gt=0, le=240)
    encoding: Literal["jpg", "png"] | None = None
    jpeg_quality: int | None = Field(None, ge=50, le=100)
    queue_capacity: int | None = Field(None, ge=1)
    queue_policy: Literal["drop_oldest", "drop_newest"] | None = None


class BrowserCameraSessionConfig(_Strict):
    interval_ms: float | None = Field(None, ge=100, le=60000)
    device_label: str | None = Field(None, max_length=200)    # informational (chosen in the browser)
    width: int | None = Field(None, ge=16, le=8192)          # as reported by the browser
    height: int | None = Field(None, ge=16, le=8192)
    idle_timeout_s: float | None = Field(None, ge=5, le=3600)
    queue_capacity: int | None = Field(None, ge=1)
    queue_policy: Literal["drop_oldest", "drop_newest"] | None = None


class CreateSessionRequest(_Strict):
    source_type: Literal["folder", "device_camera", "browser_camera"]
    category: str = Field(min_length=1, max_length=200)
    config: dict = Field(default_factory=dict)
    start: bool = False
    replace_active: bool = False


def _problem_from_validation(e: ValidationError, prefix: str = "config") -> SessionError:
    msg = "; ".join(f"{prefix}.{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())
    return SessionError(422, "invalid_config", msg)


class Acquisition:
    """Owns the AcquisitionManager of one application context."""

    def __init__(self, ctx, *, camera_backend_factory=None):
        from piad_ec.app import services as S
        self.ctx, self.cfg, self.S = ctx, ctx.cfg.acquisition, S
        roots = self.cfg.roots()
        for p in roots.values():       # an empty drop folder inside the application data (e.g. data/images) is created
            if not p.exists() and (PROJECT_ROOT / "data") in p.resolve().parents:
                p.mkdir(parents=True, exist_ok=True)
        self.roots = FolderRoots(roots)
        self.camera_backend_factory = camera_backend_factory     # tests inject fake capture backends
        self.manager = AcquisitionManager(
            ctx.db, self._pipeline,
            ManagerSettings(inspection_workers=self.cfg.inspection_workers, flush_s=self.cfg.status_flush_s,
                            max_listed_failures=self.cfg.max_listed_failures,
                            stop_timeout_s=self.cfg.stop_timeout_s),
            summarize=self.summary)

    # ------------------------------------------------------------------ pipeline (inspection workers)
    def _pipeline(self, frame, session) -> dict:
        queue_ms = None if frame.enqueued_monotonic is None else (time.monotonic() - frame.enqueued_monotonic) * 1e3
        category = frame.category_key or session.category_key
        try:
            item_id, created, r = self.S.process_image(
                self.ctx, frame.data, category_key=category, filename=frame.name,
                item_ref=f"{session.session_id}:{frame.seq}", source_type=session.spec.source_type,
                capture_utc=frame.capture_utc, session_id=session.session_id, frame_seq=frame.seq,
                received_monotonic=frame.capture_monotonic, queue_ms=queue_ms)
        except self.S.AppError as e:
            raise PipelineRejected(e.code, e.message) from e
        d = self.ctx.db.decision(item_id) or {}
        return {"item_id": item_id, "created": created, "outcome": d.get("outcome"), "category_key": category,
                "route_state": d.get("route_state"), "source": d.get("source"), "edge_score": d.get("edge_score"),
                "cloud_score": d.get("cloud_score"), "command": getattr(r, "command", None),
                "latency_ms": d.get("latency_ms"), "queue_ms": queue_ms,
                "links": {"self": f"{API}/inspections/{item_id}", "image": f"{API}/inspections/{item_id}/image",
                          "thumbnail": f"{API}/inspections/{item_id}/thumbnail"}}

    # ------------------------------------------------------------------ per-image categories ("auto")
    def category_resolver(self, root: str, folder: Path):
        """name (path relative to ``folder``) -> configured category or None. Sources, in order:
        1. a demo-folder manifest ``<folder>.manifest.csv`` next to the folder (column ``category_key``, or the PIAD
           path in ``source_rel_path``);
        2. the PIAD layout ``Real|Sim / <type> / <category> / ...`` anywhere in the image's path below the root.
        Only configured (inspectable) categories are returned; nothing is guessed."""
        known = set(self.ctx.policies)
        base = self.roots.roots[root]
        mapping: dict[str, str] = {}
        man = folder.parent / f"{folder.name}.manifest.csv"
        if man.is_file():
            with open(man, newline="", encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    c = r.get("category_key") or dataset_category(r.get("source_rel_path") or "")
                    if r.get("file") and c:
                        mapping[r["file"]] = c
        prefix = PurePosixPath(folder.resolve().relative_to(base).as_posix()) if folder.resolve() != base else PurePosixPath("")

        def resolve(name: str) -> str | None:
            c = mapping.get(name)
            if c is None:
                parts = (prefix / name).parts
                for i in range(len(parts) - 3):
                    if parts[i] in ("Real", "Sim"):
                        cand = "/".join(parts[i:i + 3])
                        if cand in known:
                            c = cand
                            break
            return c if c in known else None
        return resolve

    def build_spec(self, source_type: str, raw: dict, auto_category: bool = False) -> SourceSpec:
        if source_type not in SOURCE_TYPES:
            raise SessionError(422, "invalid_source_type", f"source_type must be one of {SOURCE_TYPES}")
        maxq = self.cfg.max_queue_capacity
        try:
            if source_type == "folder":
                c = FolderSessionConfig(**raw)
            elif source_type == "device_camera":
                c = DeviceCameraSessionConfig(**raw)
            else:
                c = BrowserCameraSessionConfig(**raw)
        except ValidationError as e:
            raise _problem_from_validation(e) from e
        except TypeError as e:
            raise SessionError(422, "invalid_config", str(e)) from e
        if c.queue_capacity is not None and c.queue_capacity > maxq:
            raise SessionError(422, "invalid_config", f"config.queue_capacity must be <= {maxq}")
        if source_type == "folder":
            return self._folder_spec(c, auto_category)
        if auto_category:
            raise SessionError(422, "invalid_category", "category 'auto' is available for folder sessions only")
        return getattr(self, f"_{source_type}_spec")(c)

    def _folder_spec(self, c: FolderSessionConfig, auto_category: bool = False) -> SourceSpec:
        d = self.cfg.folder
        recursive = bool(c.recursive if c.recursive is not None else d.recursive)
        try:
            folder = self.roots.resolve(c.root, c.path)
            order = c.order or d.order
            listing = list_images(folder, order=order, seed=c.seed, recursive=recursive,
                                  max_files=d.max_files, root=self.roots.roots[c.root])
        except FolderError as e:
            raise SessionError(404 if e.code in ("not_found", "unknown_root") else 422, e.code, str(e)) from e
        if not listing.files:
            shown = f"'{c.root}/{c.path.strip('/')}'" if c.path.strip("/") else f"root '{c.root}'"
            nested = 0
            if not recursive:
                try:
                    nested = len(list_images(folder, recursive=True, max_files=d.max_files,
                                             root=self.roots.roots[c.root]).files)
                except FolderError as e:      # more than max_files below: still worth saying
                    nested = d.max_files if e.code == "too_many_files" else 0
            if nested:
                msg = (f"no images directly in {shown}, but its sub-folders contain {nested}"
                       f"{'+' if nested >= d.max_files else ''}; turn on 'Include sub-folders' or open a sub-folder")
            else:
                ign = f" ({listing.ignored} other file(s) ignored)" if listing.ignored else ""
                msg = (f"{shown} contains no JPG / JPEG / PNG / BMP image{' (sub-folders included)' if recursive else ''}"
                       f"{ign}")
            raise SessionError(422, "empty_folder", msg, {"ignored_files": listing.ignored,
                                                          "images_in_subfolders": nested, "recursive": recursive})
        category_for = self.category_resolver(c.root, folder) if auto_category else None
        if category_for is not None:
            known = sum(1 for n, _ in listing.files[:200] if category_for(n))
            if known == 0:
                raise SessionError(422, "no_category", "category 'auto' needs images stored in a product-category "
                                   "folder of the PIAD dataset (Real|Sim/<type>/<category>) or in a demo folder with a "
                                   "manifest; choose a category for this folder instead")
        interval = d.interval_ms if c.interval_ms is None else c.interval_ms
        speed = d.speed if c.speed is None else c.speed
        cap = c.queue_capacity or d.queue_capacity
        public = {"root": c.root, "path": c.path.strip("/"), "order": order, "seed": listing.seed,
                  "recursive": recursive, "interval_ms": interval,
                  "speed": speed, "effective_interval_ms": interval / speed, "queue_capacity": cap,
                  "queue_policy": "block", "files": len(listing.files), "listing_sha256": listing.sha256,
                  "category_mode": "auto" if auto_category else "fixed"}
        return SourceSpec("folder", "pull", public,
                          lambda: FolderSource(folder, listing, interval_ms=interval, speed=speed,
                                               category_for=category_for),
                          "block", cap, total=len(listing.files), listing=listing.summary())

    def _device_camera_spec(self, c: DeviceCameraSessionConfig) -> SourceSpec:
        d = self.cfg.device_camera
        if not d.enabled:
            raise SessionError(409, "source_disabled", "the device-camera source is disabled in the configuration")
        try:
            dev = parse_device(d.device if c.device is None else c.device)
        except ValueError as e:
            raise SessionError(422, "invalid_config", f"config.device: {e}") from e
        v = lambda x, dflt: dflt if x is None else x  # noqa: E731
        kw = dict(interval_ms=v(c.interval_ms, d.interval_ms), width=v(c.width, d.width), height=v(c.height, d.height),
                  fps=v(c.fps, d.fps), encoding=v(c.encoding, d.encoding), jpeg_quality=v(c.jpeg_quality, d.jpeg_quality),
                  reconnect_attempts=d.reconnect_attempts, reconnect_backoff_ms=d.reconnect_backoff_ms,
                  flush_frames=d.flush_frames, queue_policy=v(c.queue_policy, d.queue_policy))
        cap = c.queue_capacity or d.queue_capacity
        public = {"device": device_path(dev),
                  **{k: kw[k] for k in ("interval_ms", "width", "height", "fps", "encoding", "jpeg_quality",
                                        "queue_policy", "reconnect_attempts", "reconnect_backoff_ms")},
                  "queue_capacity": cap}
        backend = self.camera_backend_factory

        def make():
            return DeviceCameraSource(dev, backend=backend() if backend else None, **kw)
        return SourceSpec("device_camera", "pull", public, make, kw["queue_policy"], cap)

    def _browser_camera_spec(self, c: BrowserCameraSessionConfig) -> SourceSpec:
        d = self.cfg.browser_camera
        if not d.enabled:
            raise SessionError(409, "source_disabled", "the browser-camera source is disabled in the configuration")
        cap = c.queue_capacity or d.queue_capacity
        pol = c.queue_policy or d.queue_policy
        idle = c.idle_timeout_s or d.idle_timeout_s
        public = {"interval_ms": c.interval_ms or d.interval_ms, "device_label": c.device_label, "width": c.width,
                  "height": c.height, "idle_timeout_s": idle, "queue_capacity": cap, "queue_policy": pol,
                  "capture": "browser getUserMedia on the client machine; frames posted to /api/v1/ingest/frames"}
        return SourceSpec("browser_camera", "push", public,
                          lambda: BrowserCameraSource(queue_policy=pol, idle_timeout_s=idle,
                                                      device_label=c.device_label), pol, cap)

    # ------------------------------------------------------------------ operations used by the API
    def create(self, req: dict) -> dict:
        try:
            r = CreateSessionRequest(**req)
        except ValidationError as e:
            raise _problem_from_validation(e, "body") from e
        auto = r.category == AUTO_CATEGORY
        if not auto and not self.ctx.inspectable(r.category):
            raise SessionError(422, "unknown_category", f"category {r.category!r} is not configured for inspection")
        spec = self.build_spec(r.source_type, r.config, auto_category=auto)
        policy_id = None if auto else self.ctx.policies[r.category].policy_id
        v = self.manager.create(spec, category_key=r.category, policy_id=policy_id,
                                replace_active=r.replace_active)
        if r.start:
            v = self.manager.start(v["session_id"])
        return v

    def replay(self, sid: str, start: bool = True) -> dict:
        """New session with the same source and configuration (folder replay: same files, same order)."""
        row = self.manager.replay_spec_of(sid)
        if row["source_type"] != "folder":
            raise SessionError(409, "replay_unsupported", "replay is available for folder sessions only")
        if self.manager.active() is not None:
            a = self.manager.active()
            raise SessionError(409, "source_busy", f"a {a.spec.source_type} session is {a.state}; stop it first",
                               {"active_session_id": a.session_id})
        c = row["config"]
        raw = {k: c[k] for k in ("root", "path", "order", "recursive", "interval_ms", "speed", "queue_capacity")}
        if c.get("order") == "shuffle":
            raw["seed"] = c.get("seed")
        spec = self.build_spec("folder", raw, auto_category=row["category_key"] == AUTO_CATEGORY)
        if spec.config["listing_sha256"] != c.get("listing_sha256"):
            spec.config["listing_changed_since_original"] = True
        v = self.manager.create(spec, category_key=row["category_key"], policy_id=row["policy_id"], replay_of=sid)
        return self.manager.start(v["session_id"]) if start else v

    def summary(self, sid: str) -> dict:
        """Session summary from the STORED inspections of the session (not from in-memory counters)."""
        st = self.ctx.db.session_item_stats(sid)
        rows = st["items"]
        outcomes = {o: 0 for o in ("ACCEPT", "REJECT", "REVIEW", "SYSTEM_FAILURE")}
        for r in rows:
            if r["outcome"] in outcomes:
                outcomes[r["outcome"]] += 1
        esc = [r for r in rows if r["route_state"] in ("uncertain", "no_edge_score")]

        def pct(v):
            a = np.asarray([x for x in v if x is not None], float)
            return {"n": int(a.size)} if not a.size else {
                "n": int(a.size), "p50": float(np.percentile(a, 50)), "p90": float(np.percentile(a, 90)),
                "max": float(a.max())}
        seqs = [r["frame_seq"] for r in rows]
        return json_safe({
            "from": "stored inspection records of this session",
            "inspections": len(rows), "decided": sum(r["outcome"] is not None for r in rows),
            "actuator_commands": sum(r["command"] is not None for r in rows), "outcomes": outcomes,
            "routing": {"edge_only": len(rows) - len(esc), "escalated": len(esc),
                        "decided_by_cloud": sum(r["source"] == "cloud" for r in esc),
                        "review": sum(r["outcome"] == "REVIEW" for r in esc)},
            "deadline_missed": sum(r["deadline_met"] == 0 for r in rows),
            "late_cloud_records": st["late_records"],
            "unique_frame_seq": len(set(seqs)) == len(seqs),
            "latency_ms": {
                "decision": pct([r["latency_ms"] for r in rows]),
                "acquisition_queue_wait": pct([r["queue_ms"] for r in rows]),
                "capture_to_decision": pct([r["deadline_ms"] - r["time_left_ms"] for r in rows
                                            if r["deadline_ms"] is not None and r["time_left_ms"] is not None])},
            "notes": "decision = coordinator processing (edge, routing, cloud wait); acquisition_queue_wait = time in "
                     "the session queue; capture_to_decision = from capture (folder: file read; camera: frame "
                     "capture; browser: frame receipt) to the final decision"})

    # ------------------------------------------------------------------ discovery
    def source_types(self) -> dict:
        a = self.cfg
        return json_safe({"source_types": [
            {"source_type": "folder", "available": any(r["available"] for r in self.roots.names()),
             "mode": "pull", "queue_policy": "block",
             "description": "Replay the images of a folder inside an allowed root (deterministic order).",
             "defaults": a.folder.__dict__, "roots": self.roots.names(), "pause": True, "replay": True},
            {"source_type": "device_camera", "available": a.device_camera.enabled and bool(list_devices()["devices"]),
             "enabled": a.device_camera.enabled, "mode": "pull", "queue_policy": a.device_camera.queue_policy,
             "description": "Camera attached to the machine running the backend (OpenCV / V4L2).",
             "defaults": a.device_camera.__dict__, "pause": True, "replay": False,
             "verified_on_hardware": False},
            {"source_type": "browser_camera", "available": a.browser_camera.enabled,
             "enabled": a.browser_camera.enabled, "mode": "push", "queue_policy": a.browser_camera.queue_policy,
             "description": "Camera of the machine running the browser (laptop camera or a USB webcam on it); "
                            "needs a secure context (https or http://localhost via an SSH tunnel).",
             "defaults": a.browser_camera.__dict__, "pause": True, "replay": False,
             "verified_on_hardware": False}],
            "inspectable_categories": sorted(self.ctx.policies),
            "note": "Camera scenes other than the trained PIAD objects are out of distribution for the models: camera "
                    "mode demonstrates the acquisition path, not inspection quality."})

    def devices(self) -> dict:
        d = list_devices()
        return {"backend_machine": d, "browser": "browser cameras are listed by the browser itself "
                                                 "(navigator.mediaDevices.enumerateDevices) after permission"}

    def folders(self, root: str | None, path: str) -> dict:
        if root is None:
            return {"roots": self.roots.names()}
        try:
            return self.roots.browse(root, path)
        except FolderError as e:
            raise SessionError(404 if e.code in ("not_found", "unknown_root") else 422, e.code, str(e)) from e
        except OSError as e:
            raise SessionError(403, "folder_unreadable", f"the folder cannot be listed: {e.strerror}") from e

    def close(self) -> None:
        self.manager.close(timeout_s=self.cfg.stop_timeout_s)
