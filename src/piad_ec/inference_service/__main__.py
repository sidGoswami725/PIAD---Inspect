"""Start an inference service: ``python -m piad_ec.inference_service [--config PATH] [--host H] [--port P]
[--categories a,b]``. Environment: PIAD_INFER_HOST, PIAD_INFER_PORT, PIAD_INFER_DEVICE, PIAD_INFER_CATEGORIES."""
from __future__ import annotations

import argparse
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")

DEFAULT = "configs/inference_service/cloud.yaml"


def load_service_config(path: str | None, env=None) -> dict:
    import yaml

    from piad_ec import PROJECT_ROOT
    env = os.environ if env is None else env
    p = PROJECT_ROOT / (path or env.get("PIAD_INFER_CONFIG") or DEFAULT)
    c = yaml.safe_load(p.read_text())
    unknown = set(c) - {"description", "role", "server", "device", "models", "categories", "share_backbone",
                        "self_check", "timeout_ms", "logging"}
    if unknown:
        raise ValueError(f"{p}: unknown keys {sorted(unknown)}")
    if env.get("PIAD_INFER_HOST"):
        c["server"]["host"] = env["PIAD_INFER_HOST"]
    if env.get("PIAD_INFER_PORT"):
        c["server"]["port"] = int(env["PIAD_INFER_PORT"])
    if env.get("PIAD_INFER_DEVICE"):
        c["device"] = env["PIAD_INFER_DEVICE"]
    if env.get("PIAD_INFER_CATEGORIES"):
        c["categories"] = env["PIAD_INFER_CATEGORIES"].split(",")
    if c.get("role") not in ("cloud", "edge"):
        raise ValueError("role must be cloud or edge")
    return c


def wanted_models(c: dict, registry: dict) -> list[tuple[str, str]]:
    """[(registry_id, category_key)] for the configured entries and categories; unknown ids / categories fail."""
    out = []
    for rid in c["models"]:
        e = registry["models"].get(rid)
        if e is None:
            raise ValueError(f"{rid} is not a registered model")
        for f in e["files"]:
            if c["categories"] == "all" or f["category_key"] in c["categories"]:
                out.append((rid, f["category_key"]))
    if c["categories"] != "all":
        missing = set(c["categories"]) - {ck for _, ck in out}
        if missing:
            raise ValueError(f"categories not in the configured entries: {sorted(missing)}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--categories", default=None, help="comma-separated subset (default: config)")
    args = ap.parse_args()
    env = dict(os.environ)
    if args.host:
        env["PIAD_INFER_HOST"] = args.host
    if args.port:
        env["PIAD_INFER_PORT"] = str(args.port)
    if args.categories:
        env["PIAD_INFER_CATEGORIES"] = args.categories
    c = load_service_config(args.config, env)
    import uvicorn

    from piad_ec import PROJECT_ROOT
    from piad_ec.app.logs import configure_logging
    from piad_ec.inference_service.app import create_service_app
    from piad_ec.inference_service.models import ModelPool, default_loader
    from piad_ec.model_registry import load_registry
    lg = c.get("logging") or {}
    configure_logging(lg.get("level", "INFO"), lg.get("json", True),
                      PROJECT_ROOT / lg["file"] if lg.get("file") else None)
    reg = load_registry()
    pool = ModelPool(c["role"], wanted_models(c, reg), reg, loader=default_loader(c.get("device")),
                     share_backbone=bool(c.get("share_backbone", True)), self_check=bool(c.get("self_check", True)),
                     timeout_ms=c.get("timeout_ms"))
    uvicorn.run(create_service_app(pool, max_upload_mb=float(c["server"].get("max_upload_mb", 20))),
                host=c["server"]["host"], port=int(c["server"]["port"]), log_config=None, access_log=False,
                lifespan="on", timeout_graceful_shutdown=10)


if __name__ == "__main__":
    main()
