"""Application configuration: YAML file + environment overrides, validated at load time.

Precedence: built-in defaults < YAML file (``--config`` or ``PIAD_APP_CONFIG``) < environment variables:

  PIAD_APP_HOST, PIAD_APP_PORT           bind address of the app backend (default 127.0.0.1:8000)
  PIAD_APP_DATA_DIR                      storage root (DB, images, heatmaps, logs)
  PIAD_APP_INSTANCE                      instance name (sub-directory of the storage root)
  PIAD_CLOUD_URL                         base URL of the cloud (PatchCore) inference service
  PIAD_CLOUD_TIMEOUT_MS                  cloud wait limit (ms; the remaining deadline still applies)
  PIAD_EDGE_DEVICE                       torch device of the in-process edge model (cuda / cpu)
  PIAD_CAMERA_DEVICE                     default device of the device-camera source (index or /dev/videoN)
  PIAD_ASSISTANT_PROVIDER                assistant language-model provider: anthropic / openai_compatible / none (offline rules only)
  PIAD_ASSISTANT_MODEL                   assistant model id (no default: without it the assistant runs offline)
  PIAD_ASSISTANT_TIMEOUT_S               overall time limit of one assistant answer
  PIAD_ASSISTANT_BASE_URL                endpoint of the openai_compatible provider (e.g. the local Qwen3 server)
  (ANTHROPIC_API_KEY is read by the provider SDK from the server environment only; never configured in files.)
  PIAD_LOG_LEVEL                         DEBUG / INFO / WARNING / ERROR

Secrets are never read from or written to configuration files. Service URLs stay on the server side: the API reports
service names and reachability, never internal URLs.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlparse

import yaml

from piad_ec import PROJECT_ROOT

DEFAULT_CONFIG = PROJECT_ROOT / "configs" / "app" / "default.yaml"
EDGE_BACKENDS = ("local", "mock")          # mock: tests only (testing.allow_mock_inference)
CLOUD_BACKENDS = ("http", "none", "mock")  # mock: tests only


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    max_upload_mb: float = 20.0
    cors_origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class StorageConfig:
    data_dir: str = "data/app"
    instance: str = "default"
    thumbnail_px: int = 160

    @property
    def root(self) -> Path:
        p = Path(self.data_dir)
        return (p if p.is_absolute() else PROJECT_ROOT / p) / self.instance


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    json: bool = True
    to_file: bool = True


@dataclass(frozen=True)
class PipelineConfig:
    deadline_ms: float | None = 1000.0
    cloud_timeout_ms: float | None = 500.0
    actuation_margin_ms: float = 20.0
    cloud_workers: int = 2
    max_cloud_backlog: int = 2


@dataclass(frozen=True)
class EdgeConfig:
    backend: str = "local"
    device: str | None = "cuda"
    timeout_ms: float | None = None


@dataclass(frozen=True)
class CloudConfig:
    backend: str = "http"
    name: str = "patchcore-cloud"
    url: str = "http://127.0.0.1:8001"
    request_timeout_s: float = 10.0
    health_timeout_s: float = 1.0
    health_cache_s: float = 5.0
    status_poll_s: float = 2.0         # live status monitor: fresh cloud check + 'system' event on change


@dataclass(frozen=True)
class CategoryConfig:
    category_key: str
    edge_model: str            # registry id (role edge-*)
    cloud_model: str           # registry id (serving entry)
    edge_eval_run: str         # 04_evaluate run with the edge model's validation-derived thresholds
    cloud_eval_run: str        # 04_evaluate run with the cloud model's validation-derived thresholds
    routing: dict              # see piad_ec.app.routing.build_policy


@dataclass(frozen=True)
class FolderSourceConfig:
    interval_ms: float = 500.0      # time between two images (divided by ``speed``); 0 = as fast as inspection allows
    speed: float = 1.0
    order: str = "natural"          # natural / name / mtime / shuffle (seeded)
    recursive: bool = False
    max_files: int = 10000
    queue_capacity: int = 8         # policy block: reading waits for space, no image is dropped


@dataclass(frozen=True)
class DeviceCameraConfig:
    enabled: bool = True
    device: str = "0"               # index or /dev/videoN on the machine running the backend
    interval_ms: float = 1000.0
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    encoding: str = "jpg"
    jpeg_quality: int = 95
    reconnect_attempts: int = 5
    reconnect_backoff_ms: float = 500.0
    flush_frames: int = 2
    queue_capacity: int = 4
    queue_policy: str = "drop_oldest"


@dataclass(frozen=True)
class BrowserCameraConfig:
    enabled: bool = True
    interval_ms: float = 1000.0     # capture interval in the browser
    max_width: int = 1280           # frames are scaled down in the browser to at most this width
    jpeg_quality: float = 0.92
    idle_timeout_s: float = 30.0    # no frame for this long while running -> the session stops (client gone)
    queue_capacity: int = 4
    queue_policy: str = "drop_oldest"


@dataclass(frozen=True)
class AcquisitionConfig:
    inspection_workers: int = 2
    max_queue_capacity: int = 64
    status_flush_s: float = 1.0
    max_listed_failures: int = 50
    stop_timeout_s: float = 60.0
    folder_roots: tuple[tuple[str, str], ...] = (("demo", "data/demo"),)   # name -> folder ("@dataset": PIAD root)
    folder: FolderSourceConfig = field(default_factory=FolderSourceConfig)
    device_camera: DeviceCameraConfig = field(default_factory=DeviceCameraConfig)
    browser_camera: BrowserCameraConfig = field(default_factory=BrowserCameraConfig)

    def roots(self) -> dict:
        """Folder roots as absolute paths ("@dataset" = the read-only PIAD root of configs/dataset/piad.yaml)."""
        out = {}
        for name, v in self.folder_roots:
            if v == "@dataset":
                from piad_ec.config import dataset_root, load_yaml
                out[name] = dataset_root(load_yaml("configs/dataset/piad.yaml"))
            else:
                p = Path(v)
                out[name] = p if p.is_absolute() else PROJECT_ROOT / p
        return out


@dataclass(frozen=True)
class AssistantConfig:
    enabled: bool = True                # language-model mode allowed (offline rules are always available)
    provider: str = "anthropic"         # anthropic / openai_compatible (Phase 6.8: local Qwen3 server) / none
    model: str | None = None            # no hard-coded model: set PIAD_ASSISTANT_MODEL (or here) to enable LLM mode
    base_url: str | None = None         # openai_compatible only: e.g. http://127.0.0.1:8002/v1 (PIAD_ASSISTANT_BASE_URL)
    request_timeout_s: float = 30.0     # one provider request
    total_timeout_s: float = 60.0       # one whole answer (all requests and query functions)
    max_tool_calls: int = 8
    max_tokens: int = 2000
    max_question_chars: int = 1000
    max_conversations: int = 200
    conversation_ttl_s: float = 3600.0
    history_turns: int = 6


@dataclass(frozen=True)
class TestingConfig:
    allow_mock_inference: bool = False


@dataclass(frozen=True)
class AppConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)
    edge: EdgeConfig = field(default_factory=EdgeConfig)
    cloud: CloudConfig = field(default_factory=CloudConfig)
    categories: tuple[CategoryConfig, ...] = ()
    acquisition: AcquisitionConfig = field(default_factory=AcquisitionConfig)
    assistant: AssistantConfig = field(default_factory=AssistantConfig)
    testing: TestingConfig = field(default_factory=TestingConfig)
    source_file: str | None = None

    def category(self, key: str) -> CategoryConfig | None:
        return next((c for c in self.categories if c.category_key == key), None)


def _section(cls, raw: dict | None, name: str):
    raw = dict(raw or {})
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"{name}: unknown keys {sorted(unknown)}")
    if "cors_origins" in raw:
        raw["cors_origins"] = tuple(raw["cors_origins"] or ())
    try:
        return cls(**raw)
    except TypeError as e:
        raise ConfigError(f"{name}: {e}") from e


def _env_overrides(data: dict, env) -> dict:
    data = {k: dict(v) if isinstance(v, dict) else v for k, v in data.items()}
    for var, (sec, key, conv) in {
            "PIAD_APP_HOST": ("server", "host", str), "PIAD_APP_PORT": ("server", "port", int),
            "PIAD_APP_DATA_DIR": ("storage", "data_dir", str), "PIAD_APP_INSTANCE": ("storage", "instance", str),
            "PIAD_CLOUD_URL": ("cloud", "url", str), "PIAD_EDGE_DEVICE": ("edge", "device", str),
            "PIAD_LOG_LEVEL": ("logging", "level", str),
            "PIAD_CAMERA_DEVICE": ("acquisition", "device_camera.device", str),
            "PIAD_ASSISTANT_PROVIDER": ("assistant", "provider", str), "PIAD_ASSISTANT_MODEL": ("assistant", "model", str),
            "PIAD_ASSISTANT_TIMEOUT_S": ("assistant", "total_timeout_s", float),
            "PIAD_ASSISTANT_BASE_URL": ("assistant", "base_url", str),
            "PIAD_CLOUD_TIMEOUT_MS": ("pipeline", "cloud_timeout_ms", float)}.items():
        if env.get(var):
            try:
                d = data.setdefault(sec, {})
                if "." in key:                      # nested: acquisition.device_camera.device
                    sub, key = key.split(".", 1)
                    nested = dict(d.get(sub) or {})
                    d[sub] = nested
                    d = nested
                d[key] = conv(env[var])
            except ValueError as e:
                raise ConfigError(f"{var}: {e}") from e
    return data


def _acquisition(raw: dict | None) -> AcquisitionConfig:
    raw = dict(raw or {})
    subs = {"folder": FolderSourceConfig, "device_camera": DeviceCameraConfig, "browser_camera": BrowserCameraConfig}
    parts = {k: _section(cls, raw.pop(k, None), f"acquisition.{k}") for k, cls in subs.items()}
    roots = raw.pop("folder_roots", None)
    if roots is not None:
        if not isinstance(roots, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in roots.items()):
            raise ConfigError("acquisition.folder_roots must map names to folders")
        raw["folder_roots"] = tuple(roots.items())
    a = _section(AcquisitionConfig, raw, "acquisition")
    return AcquisitionConfig(**{**{f.name: getattr(a, f.name) for f in fields(AcquisitionConfig)}, **parts})


def load_config(path: str | Path | None = None, env=None) -> AppConfig:
    env = os.environ if env is None else env
    path = Path(path or env.get("PIAD_APP_CONFIG") or DEFAULT_CONFIG)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    data = yaml.safe_load(path.read_text()) or {}
    unknown = set(data) - {f.name for f in fields(AppConfig)} - {"description"}
    if unknown:
        raise ConfigError(f"{path}: unknown sections {sorted(unknown)}")
    data = _env_overrides(data, env)
    cats = []
    for key, c in (data.get("categories") or {}).items():
        missing = {"edge_model", "cloud_model", "edge_eval_run", "cloud_eval_run", "routing"} - set(c)
        if missing:
            raise ConfigError(f"categories.{key}: missing {sorted(missing)}")
        cats.append(CategoryConfig(category_key=key, **{k: c[k] for k in (
            "edge_model", "cloud_model", "edge_eval_run", "cloud_eval_run", "routing")}))
    cfg = AppConfig(server=_section(ServerConfig, data.get("server"), "server"),
                    storage=_section(StorageConfig, data.get("storage"), "storage"),
                    logging=_section(LoggingConfig, data.get("logging"), "logging"),
                    pipeline=_section(PipelineConfig, data.get("pipeline"), "pipeline"),
                    edge=_section(EdgeConfig, data.get("edge"), "edge"),
                    cloud=_section(CloudConfig, data.get("cloud"), "cloud"),
                    categories=tuple(cats), acquisition=_acquisition(data.get("acquisition")),
                    assistant=_section(AssistantConfig, data.get("assistant"), "assistant"),
                    testing=_section(TestingConfig, data.get("testing"), "testing"),
                    source_file=str(path))
    validate(cfg)
    return cfg


def validate(cfg: AppConfig) -> None:
    p = []
    if not (0 < cfg.server.port < 65536):
        p.append("server.port out of range")
    if cfg.server.max_upload_mb <= 0:
        p.append("server.max_upload_mb must be > 0")
    if cfg.edge.backend not in EDGE_BACKENDS:
        p.append(f"edge.backend must be one of {EDGE_BACKENDS}")
    if cfg.cloud.backend not in CLOUD_BACKENDS:
        p.append(f"cloud.backend must be one of {CLOUD_BACKENDS}")
    if "mock" in (cfg.edge.backend, cfg.cloud.backend) and not cfg.testing.allow_mock_inference:
        p.append("mock inference is for tests only (set testing.allow_mock_inference in a test configuration)")
    if cfg.cloud.backend == "http":
        u = urlparse(cfg.cloud.url)
        if u.scheme not in ("http", "https") or not u.netloc:
            p.append("cloud.url must be an http(s) URL")
    if cfg.logging.level.upper() not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        p.append("logging.level must be DEBUG, INFO, WARNING or ERROR")
    pl = cfg.pipeline
    if pl.deadline_ms is None and pl.cloud_timeout_ms is None and cfg.cloud.backend != "none":
        p.append("pipeline: deadline_ms or cloud_timeout_ms must bound the cloud wait")
    if pl.cloud_workers < 1 or pl.max_cloud_backlog < 1:
        p.append("pipeline.cloud_workers and max_cloud_backlog must be >= 1")
    if not cfg.categories:
        p.append("at least one category must be configured")
    if len({c.category_key for c in cfg.categories}) != len(cfg.categories):
        p.append("duplicate category")
    a = cfg.acquisition
    if a.inspection_workers < 1 or a.max_queue_capacity < 1:
        p.append("acquisition.inspection_workers and max_queue_capacity must be >= 1")
    for name, q in (("folder", a.folder.queue_capacity), ("device_camera", a.device_camera.queue_capacity),
                    ("browser_camera", a.browser_camera.queue_capacity)):
        if not 1 <= q <= a.max_queue_capacity:
            p.append(f"acquisition.{name}.queue_capacity must be in 1..max_queue_capacity")
    if a.folder.order not in ("natural", "name", "mtime", "shuffle"):
        p.append("acquisition.folder.order must be natural, name, mtime or shuffle")
    if a.folder.interval_ms < 0 or a.folder.speed <= 0:
        p.append("acquisition.folder: interval_ms must be >= 0 and speed > 0")
    for name, pol in (("device_camera", a.device_camera.queue_policy), ("browser_camera", a.browser_camera.queue_policy)):
        if pol not in ("drop_oldest", "drop_newest"):
            p.append(f"acquisition.{name}.queue_policy must be drop_oldest or drop_newest (cameras never block)")
    if a.device_camera.encoding not in ("jpg", "png"):
        p.append("acquisition.device_camera.encoding must be jpg or png")
    try:
        from piad_ec.acquisition.camera import parse_device
        parse_device(a.device_camera.device)
    except ValueError as e:
        p.append(f"acquisition.device_camera.device: {e}")
    if not a.folder_roots:
        p.append("acquisition.folder_roots must name at least one folder")
    s_ = cfg.assistant
    if s_.provider not in ("anthropic", "openai_compatible", "none"):
        p.append("assistant.provider must be anthropic, openai_compatible or none")
    if s_.base_url and not re.match(r"^https?://[^\s/]+(/[^\s]*)?$", s_.base_url):
        p.append("assistant.base_url must be an http(s) URL")
    if min(s_.request_timeout_s, s_.total_timeout_s) <= 0 or s_.max_tool_calls < 1 or s_.max_question_chars < 1:
        p.append("assistant: timeouts, max_tool_calls and max_question_chars must be positive")
    if p:
        raise ConfigError("; ".join(p))
