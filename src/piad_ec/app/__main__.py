"""Start the inspection backend with Uvicorn: ``python -m piad_ec.app [--config PATH] [--host H] [--port P]``."""
from __future__ import annotations

import argparse
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None, help="YAML file (default: PIAD_APP_CONFIG or configs/app/default.yaml)")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    env = dict(os.environ)
    if args.host:
        env["PIAD_APP_HOST"] = args.host
    if args.port:
        env["PIAD_APP_PORT"] = str(args.port)
    import uvicorn

    from piad_ec.app.api import create_app
    from piad_ec.app.config import load_config
    from piad_ec.app.logs import configure_logging
    cfg = load_config(args.config, env)
    log_file = cfg.storage.root / "logs" / "app.jsonl" if cfg.logging.to_file else None
    configure_logging(cfg.logging.level, cfg.logging.json, log_file)
    from piad_ec.app.server import AppServer
    AppServer(uvicorn.Config(create_app(cfg=cfg), host=cfg.server.host, port=cfg.server.port, log_config=None,
                             access_log=False, lifespan="on", timeout_graceful_shutdown=10)).run()


if __name__ == "__main__":
    main()
