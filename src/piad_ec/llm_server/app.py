"""HTTP layer of the local language-model server (OpenAI-compatible subset, loopback only).

  GET  /health          model id, readiness, counters, GPU memory of this process
  GET  /health/ready    200 when the model is loaded, 503 otherwise
  GET  /v1/models       the served model (OpenAI-compatible listing)
  POST /v1/chat/completions   messages (+ function tools) -> one completion; no streaming

Message content is never logged; only sizes, timings and outcome codes."""
from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from piad_ec.llm_server.engine import EngineError

log = logging.getLogger("piad_ec.llm_server")
MAX_BODY = 2 * 1024 * 1024


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "type": code}}, status_code=status)


def create_llm_app(engine) -> FastAPI:
    app = FastAPI(title="PIAD local language-model server", docs_url=None, redoc_url=None, openapi_url=None)
    t_start = time.monotonic()

    @app.get("/health")
    def health():
        return {"status": "ok" if engine.ready else "loading" if engine.error is None else "failed", "model": engine.model_id,
                "ready": engine.ready, "error": engine.error, "load_s": engine.load_s, "served": engine.served,
                "refused_busy": engine.refused_busy, "uptime_s": round(time.monotonic() - t_start, 1), "gpu": engine.memory()}

    @app.get("/health/ready")
    def ready():
        return JSONResponse({"ready": engine.ready, "model": engine.model_id, "error": engine.error},
                            status_code=200 if engine.ready else 503)

    @app.get("/v1/models")
    def models():
        return {"object": "list", "data": [{"id": engine.model_id, "object": "model", "owned_by": "local",
                                            "ready": engine.ready}]}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        rid = uuid.uuid4().hex[:12]
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _err(413, "body_too_large", "request body too large")
        try:
            import json
            body = json.loads(raw or b"{}")
        except ValueError:
            return _err(400, "invalid_json", "the body is not valid JSON")
        msgs, tools = body.get("messages"), body.get("tools")
        if not isinstance(msgs, list) or not msgs:
            return _err(400, "invalid_request", "messages must be a non-empty list")
        if body.get("stream"):
            return _err(400, "unsupported", "streaming is not supported")
        if body.get("model") not in (None, engine.model_id):
            return _err(404, "model_not_found", f"this server serves {engine.model_id}")
        fn_tools = None
        if tools:
            if not isinstance(tools, list) or any(not isinstance(t, dict) or t.get("type") != "function" for t in tools):
                return _err(400, "invalid_tools", "only function tools are supported")
            fn_tools = tools
        t0 = time.perf_counter()
        try:
            r = await run_in_threadpool(engine.generate, msgs, fn_tools, body.get("max_tokens"))
        except EngineError as e:
            log.warning("chat request refused", extra={"rid": rid, "code": e.code, "messages": len(msgs)})
            return _err(e.status, e.code, e.message)
        except Exception as e:  # noqa: BLE001
            log.exception("chat request failed", extra={"rid": rid})
            return _err(500, "generation_failed", f"generation failed ({type(e).__name__})")
        log.info("chat completion", extra={"rid": rid, "messages": len(msgs), "tools": len(fn_tools or []),
                                           "prompt_tokens": r["usage"]["prompt_tokens"],
                                           "completion_tokens": r["usage"]["completion_tokens"],
                                           "tool_calls": len(r["tool_calls"]), "finish": r["finish_reason"],
                                           "queue_ms": r.get("queue_ms"), "generate_ms": r["generate_ms"],
                                           "ms": round((time.perf_counter() - t0) * 1e3, 1)})
        msg = {"role": "assistant", "content": r["content"]}
        if r["tool_calls"]:
            msg["tool_calls"] = r["tool_calls"]
        return {"id": "chatcmpl-" + rid, "object": "chat.completion", "created": int(time.time()), "model": engine.model_id,
                "choices": [{"index": 0, "message": msg, "finish_reason": r["finish_reason"]}], "usage": r["usage"],
                "timing_ms": {"queue": r.get("queue_ms"), "generate": r["generate_ms"]}}

    return app
