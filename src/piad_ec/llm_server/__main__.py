"""Start the local language-model server: ``scripts/run_llm_server.sh [--config ...] [--port 8002] [--quick]``.
The HTTP port opens at once (health reports "loading"); /health/ready turns 200 when the model is loaded and warmed up."""
from __future__ import annotations

import argparse
import logging
import threading

import uvicorn

from piad_ec.config import load_yaml
from piad_ec.llm_server.app import create_llm_app
from piad_ec.llm_server.engine import EngineError, QwenEngine

DEFAULT = "configs/assistant/llm_server.yaml"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=DEFAULT)
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--quick", action="store_true", help="skip the SHA-256 check of the model files")
    a = ap.parse_args()
    cfg = load_yaml(a.config)
    logging.basicConfig(level=cfg.get("logging", {}).get("level", "INFO"),
                        format='{"utc": "%(asctime)s", "level": "%(levelname)s", "logger": "%(name)s", "msg": "%(message)s"}')
    engine = QwenEngine(cfg, verify=not a.quick)

    def load():
        try:
            engine.load()
        except EngineError as e:
            engine.error = f"{e.code}: {e.message}"
            logging.getLogger("piad_ec.llm_server").error("model load failed: %s", engine.error)
        except Exception as e:  # noqa: BLE001 - e.g. CUDA out of memory: report, keep serving health
            engine.error = f"load_failed: {type(e).__name__}: {str(e)[:200]}"
            logging.getLogger("piad_ec.llm_server").error("model load failed: %s", engine.error)
    threading.Thread(target=load, name="llm-load", daemon=True).start()
    host = a.host or cfg["server"]["host"]
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("the language-model server binds to loopback only (no authentication)")
    uvicorn.run(create_llm_app(engine), host=host, port=a.port or cfg["server"]["port"], log_config=None, access_log=False)


if __name__ == "__main__":
    main()
