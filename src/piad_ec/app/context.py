"""Application context: configuration, registry checks, storage, database, inference ports, coordinator.

Built once at start-up (``build_context``) and closed at shutdown. Model-specific code stays behind the ``Inference``
port: the edge model runs in-process (``local``), the cloud model behind the HTTP boundary (``http``); ``mock``
backends exist for automated tests only (refused by configuration validation otherwise).
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from piad_ec.app.config import AppConfig, ConfigError
from piad_ec.app.remote import RemoteInference, probe_health
from piad_ec.app.routing import build_policy
from piad_ec.app.storage import FileStore
from piad_ec.inference.record import utc_now
from piad_ec.model_registry import checkpoint_for, load_registry, verify_entry
from piad_ec.service.coordinator import DecisionCoordinator
from piad_ec.service.db import InspectionDB
from piad_ec.service.sources import SimulatedActuator

log = logging.getLogger("piad_ec.app")


def model_status(role: str) -> str:
    return {"edge-experimental": "EXPERIMENTAL", "cloud-serving": "REGISTERED_SERVING"}.get(role, role.upper())


@dataclass
class AppContext:
    cfg: AppConfig
    registry: dict
    store: FileStore
    db: InspectionDB
    coordinator: DecisionCoordinator
    policies: dict
    provenance: dict
    edge_models: dict              # category -> {registry_id, role, status, checkpoint_sha256, loaded, error, device}
    cloud_models: dict             # category -> {registry_id, role, status, checkpoint_sha256}
    acquisition: object = None     # piad_ec.app.acquisition.Acquisition (sessions, sources)
    events: object = None          # piad_ec.app.events.EventBus (dashboard live updates)
    assistant: object = None       # piad_ec.assistant.service.Assistant (read-only inspection assistant)
    monitor: object = None         # piad_ec.app.monitor.StatusMonitor (live system status)
    recovered: list = field(default_factory=list)   # inspections finalised by start-up recovery
    started_utc: str = field(default_factory=utc_now)
    started_monotonic: float = field(default_factory=time.monotonic)
    _probe: dict | None = None
    _probe_t: float = 0.0
    _probe_lock: threading.Lock = field(default_factory=threading.Lock)
    _status: dict | None = None
    _status_t: float = 0.0

    def cloud_probe(self, force: bool = False) -> dict:
        """Reachability of the cloud service (cached ``health_cache_s``); URL never leaves the server."""
        c = self.cfg.cloud
        if c.backend == "none":
            return {"configured": False, "reachable": False, "status": "not_configured", "error": None,
                    "latency_ms": None, "detail": {}}
        if c.backend == "mock":
            return {"configured": True, "reachable": True, "status": "mock (tests only)", "error": None,
                    "latency_ms": None, "detail": {}}
        with self._probe_lock:
            if force or self._probe is None or time.monotonic() - self._probe_t > c.health_cache_s:
                self._probe = {"configured": True, **probe_health(c.url, c.health_timeout_s)}
                self._probe_t = time.monotonic()
            return dict(self._probe)

    def cloud_service_status(self) -> dict:
        """The cloud service's own status (counters, its GPU memory), cached like the health probe."""
        c = self.cfg.cloud
        if c.backend != "http":
            return {"available": False, "error": f"cloud backend '{c.backend}' has no service status"}
        from piad_ec.app.remote import probe_status
        with self._probe_lock:
            if self._status is None or time.monotonic() - self._status_t > max(c.health_cache_s, 2.0):
                self._status = probe_status(c.url, c.health_timeout_s)
                self._status_t = time.monotonic()
            return dict(self._status)

    def inspectable(self, category_key: str) -> bool:
        return category_key in self.policies

    def close(self) -> None:
        if self.monitor is not None:
            self.monitor.stop()
        if self.events is not None:
            self.events.close()
        if self.acquisition is not None:     # stop the active session first (drain), then the pipeline
            self.acquisition.close()
        self.coordinator.close(wait_for_late=True)
        self.db.close()


def _brightness_score(frame) -> float:
    """Test backend score: mean grey level of the image in [0, 1] (lets tests choose routing by image content)."""
    from PIL import Image
    with Image.open(frame.image_path) as im:
        g = im.convert("L")
        return sum(i * n for i, n in enumerate(g.histogram())) / (255.0 * g.width * g.height)


def build_context(cfg: AppConfig, *, edge=None, cloud=None, actuator=None, registry: dict | None = None,
                  camera_backend_factory=None, assistant_clock=None) -> AppContext:
    """Assemble the application. ``edge`` / ``cloud`` / ``actuator`` / ``camera_backend_factory`` override the
    configured ones (tests)."""
    reg = registry or load_registry()
    store = FileStore(cfg.storage.root, cfg.storage.thumbnail_px)
    db = InspectionDB(store.db_path)
    policies, prov, edge_models, cloud_models = {}, {}, {}, {}
    for cat in cfg.categories:
        pol, pv = build_policy(cat, reg)
        policies[cat.category_key], prov[cat.category_key] = pol, pv
        for mid, kind in ((cat.edge_model, "edge"), (cat.cloud_model, "cloud")):
            if mid is None:                       # PatchCore-only category: no edge model
                continue
            e = reg["models"][mid]
            if not str(e.get("role", "")).startswith(kind):
                raise ConfigError(f"{cat.category_key}: {mid} has role {e.get('role')}, expected a {kind} role")
            if cat.category_key not in {f["category_key"] for f in e["files"]}:
                raise ConfigError(f"{cat.category_key}: {mid} has no checkpoint for this category")
        ce = reg["models"][cat.cloud_model]
        _, csha = checkpoint_for(cat.cloud_model, cat.category_key, reg)
        if not cat.cloud_only:
            ee = reg["models"][cat.edge_model]
            _, esha = checkpoint_for(cat.edge_model, cat.category_key, reg)
            edge_models[cat.category_key] = {"registry_id": cat.edge_model, "role": ee["role"],
                                             "status": model_status(ee["role"]), "note": ee.get("note", ""),
                                             "checkpoint_sha256": esha, "loaded": False, "error": None,
                                             "device": None, "threshold_set_id": pol.threshold_set_id}
        cloud_models[cat.category_key] = {"registry_id": cat.cloud_model, "role": ce["role"],
                                          "status": model_status(ce["role"]), "checkpoint_sha256": csha,
                                          "threshold_set_id": pol.threshold_set_id}
    if edge is None:
        edge = _build_edge(cfg, reg, store, policies, edge_models)
    else:
        for m in edge_models.values():
            m.update(loaded=True, device="injected")
    if cloud is None:
        cloud = _build_cloud(cfg, store)
    actuator = actuator or SimulatedActuator()
    from piad_ec.app.recovery import recover_undecided
    recovered = recover_undecided(db, policies, getattr(actuator, "name", type(actuator).__name__))
    coord = DecisionCoordinator(edge, cloud, policies, db, actuator,
                                cloud_timeout_ms=cfg.pipeline.cloud_timeout_ms,
                                actuation_margin_ms=cfg.pipeline.actuation_margin_ms,
                                cloud_workers=cfg.pipeline.cloud_workers,
                                max_cloud_backlog=cfg.pipeline.max_cloud_backlog)
    db.add_event(None, "app_started", {"categories": sorted(policies), "edge_backend": cfg.edge.backend,
                                       "cloud_backend": cfg.cloud.backend,
                                       "edge_errors": {k: v["error"] for k, v in edge_models.items() if v["error"]}})
    ctx = AppContext(cfg, reg, store, db, coord, policies, prov, edge_models, cloud_models)
    ctx.recovered = recovered
    from piad_ec.app.acquisition import Acquisition
    from piad_ec.app.events import EventBus
    ctx.events = EventBus()
    # live updates are published in decision order, starting after the decisions already stored (services.py)
    from collections import OrderedDict
    ctx.__dict__["_published"] = {"seq": db.latest_decision_seq(), "recent": OrderedDict()}
    ctx.acquisition = Acquisition(ctx, camera_backend_factory=camera_backend_factory)
    ctx.acquisition.manager.listeners.append(lambda view: ctx.events.publish("session", view))
    from piad_ec.assistant.service import Assistant
    ctx.assistant = Assistant(ctx, cfg.assistant, clock=assistant_clock)
    from piad_ec.app.monitor import StatusMonitor
    ctx.monitor = StatusMonitor(ctx, cfg.cloud.status_poll_s).start()
    return ctx


def _build_edge(cfg: AppConfig, reg: dict, store: FileStore, policies: dict, edge_models: dict):
    from piad_ec.service.inference import MockInference, PredictorInference
    if cfg.edge.backend == "mock":
        for m in edge_models.values():
            m.update(loaded=True, device="mock")
        return MockInference("edge", _brightness_score, name="mock-edge (tests only)", heatmaps=store.heatmaps)
    from piad_ec.service.inference import edge_efficientad
    preds = {}
    for ck, info in edge_models.items():
        try:
            probs = verify_entry(info["registry_id"], reg, check_files=True)
            if probs:
                raise RuntimeError(f"registry check failed: {probs[:2]}")
            path, sha = checkpoint_for(info["registry_id"], ck, reg)
            p = edge_efficientad(path, sha, ck, store.heatmaps, model_version=info["registry_id"],
                                 timeout_ms=cfg.edge.timeout_ms, device=cfg.edge.device,
                                 threshold_set_id=policies[ck].threshold_set_id)
            info["warmup_ms"] = _warm_up(p.adapter, store)
            preds[ck] = p
            info.update(loaded=True, device=p.device)
            log.info("edge model loaded", extra={"category_key": ck, "registry_id": info["registry_id"]})
        except Exception as e:  # noqa: BLE001 - reported by /health/ready and /models; items get no edge score
            info.update(loaded=False, error=f"{type(e).__name__}: {e}")
            log.error("edge model failed to load", extra={"category_key": ck, "error": info["error"]})
    return PredictorInference("edge", preds)


def _warm_up(adapter, store: FileStore) -> float:
    """One untimed-for-decisions forward pass on a synthetic grey image so the first real item does not pay the
    CUDA initialisation cost. Not an inspection: nothing is recorded in the database."""
    from PIL import Image
    p = store.root / "renders" / "_warmup.png"
    Image.new("RGB", (256, 256), (128, 128, 128)).save(p)
    from piad_ec.inference.gpu_thread import gpu_thread
    t0 = time.perf_counter()
    gpu_thread().run(adapter.timed_single, p)      # warms the long-lived GPU thread that runs every edge call
    p.unlink(missing_ok=True)
    return (time.perf_counter() - t0) * 1e3


def _build_cloud(cfg: AppConfig, store: FileStore):
    c = cfg.cloud
    if c.backend == "none":
        return None
    if c.backend == "mock":
        from piad_ec.service.inference import MockInference
        return MockInference("cloud", lambda f: 2.0 * _brightness_score(f), name="mock-cloud (tests only)",
                             heatmaps=store.heatmaps)
    return RemoteInference("cloud", c.url, request_timeout_s=c.request_timeout_s, heatmaps=store.heatmaps,
                           name=c.name)
