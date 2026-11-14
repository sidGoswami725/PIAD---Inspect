"""HTTP inference service (protocol ``piad_ec.inference-service/1``; client: ``piad_ec.app.remote``).

    GET  /v1/health              liveness + loaded categories (no paths)
    GET  /v1/health/ready        200 when every configured category is loaded (and passed its self-check), else 503
    GET  /v1/models              per category: registry id, status, checkpoint / entry digests, memory bank rows,
                                 search, load time, self-check
    GET  /v1/status              uptime, request counters, GPU memory, start-up time
    POST /v1/infer?category=&image_id=&request_id=   body = image bytes (JPEG / PNG / BMP)
         200 {"protocol", "record": piad_ec.inference/1, "heatmap": {dtype, shape, data_b64} | null,
              "service_timing_ms": {"read", "validate", "gpu_wait", "model", "encode", "handler_total"}}
         A model failure is a 200 with a record of status error / rejected_input (the record carries it).
         Request problems are JSON problems: 400 / 404 (category not served) / 413 / 415 / 422 / 503 (category
         failed to load). ``request_id`` (UUID4, optional) is used for the record so the client can match the reply.
Internal file paths, checkpoint locations and the registry file are never returned.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from piad_ec.app.logs import request_id_var
from piad_ec.app.remote import PROTOCOL
from piad_ec.app.storage import InvalidImage, inspect_image
from piad_ec.inference.record import utc_now
from piad_ec.inference_service.models import ModelPool, encode_heatmap

log = logging.getLogger("piad_ec.inference_service.api")
_UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def _problem(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"status": status, "code": code, "message": message,
                                                               "request_id": request_id_var.get()}})


class _Problem(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def create_service_app(pool: ModelPool, *, max_upload_mb: float = 20.0, load_on_startup: bool = True) -> FastAPI:
    counters = {"requests": 0, "ok": 0, "model_errors": 0, "rejected": 0}
    clock = {"started_utc": utc_now(), "t0": time.monotonic()}
    lock = threading.Lock()
    max_bytes = int(max_upload_mb * 1024 * 1024)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if load_on_startup:
            await run_in_threadpool(pool.load_all)
        yield
        log.info("inference service stopped")

    app = FastAPI(title=f"PIAD {pool.role} inference service", version=PROTOCOL, lifespan=lifespan,
                  description="Resident models; one image per request; piad_ec.inference/1 records.")

    @app.middleware("http")
    async def rid(request: Request, call_next):
        token = request_id_var.set((request.headers.get("x-request-id") or uuid.uuid4().hex)[:64])
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001
            log.exception("unhandled error", extra={"path": request.url.path})
            response = _problem(500, "internal_error", "internal error (see service logs with this request id)")
        response.headers["X-Request-ID"] = request_id_var.get() or ""
        log.info("request", extra={"method": request.method, "path": request.url.path,
                                   "status": response.status_code, "ms": round((time.perf_counter() - t0) * 1e3, 2)})
        request_id_var.reset(token)
        return response

    @app.exception_handler(_Problem)
    async def problem(request: Request, e: _Problem):
        with lock:
            counters["rejected"] += 1
        return _problem(e.status, e.code, e.message)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException):
        return _problem(e.status_code, {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "http_error"),
                        str(e.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, e: RequestValidationError):
        with lock:
            counters["rejected"] += 1
        return _problem(422, "validation_error",
                        "; ".join(f"{'.'.join(str(x) for x in er['loc'])}: {er['msg']}" for er in e.errors()))

    @app.get("/v1/health")
    def health():
        ready = [ck for ck, m in pool.models.items() if m.status == "ready"]
        return {"status": "ok", "role": pool.role, "protocol": PROTOCOL, "models": ready,
                "loading": any(m.status == "loading" for m in pool.models.values())}

    @app.get("/v1/health/ready")
    def ready():
        failed = {ck: m.error for ck, m in pool.models.items() if m.status != "ready"}
        body = {"status": "ready" if pool.ready() else "not_ready", "role": pool.role,
                "configured": len(pool.models), "ready": len(pool.models) - len(failed), "not_ready": failed}
        return JSONResponse(status_code=200 if pool.ready() else 503, content=body)

    @app.get("/v1/models")
    def models():
        return {"role": pool.role, "share_backbone": pool.share_backbone,
                "models": [m.public() for m in pool.models.values()]}

    @app.get("/v1/status")
    def status():
        with lock:
            c = dict(counters)
        return {"role": pool.role, "protocol": PROTOCOL, "started_utc": clock["started_utc"],
                "uptime_s": time.monotonic() - clock["t0"], "startup_load_s": pool.load_s, "requests": c,
                "ready": sum(m.status == "ready" for m in pool.models.values()), "configured": len(pool.models),
                "gpu_memory": pool.gpu_memory()}

    @app.post("/v1/infer")
    async def infer(request: Request, category: str = Query(..., min_length=1, max_length=200),
                    image_id: str = Query(..., min_length=1, max_length=200),
                    request_id: str | None = Query(None, max_length=36)):
        t0 = time.perf_counter()
        with lock:
            counters["requests"] += 1
        if request_id is not None and not _UUID4.match(request_id):
            raise _Problem(422, "invalid_request_id", "request_id must be a lowercase UUID4")
        cm = pool.models.get(category)
        if cm is None:
            raise _Problem(404, "category_not_served", f"category {category!r} is not served by this service")
        if cm.status != "ready":
            raise _Problem(503, "model_unavailable", f"model for {category!r} is not available ({cm.status})")
        cl = request.headers.get("content-length")
        if cl is not None and cl.isdigit() and int(cl) > max_bytes:
            raise _Problem(413, "too_large", f"image larger than {max_upload_mb} MB")
        data = await request.body()
        t_read = time.perf_counter()
        if len(data) > max_bytes:
            raise _Problem(413, "too_large", f"image larger than {max_upload_mb} MB")
        try:
            ext, _, _ = await run_in_threadpool(inspect_image, data)
        except InvalidImage as e:
            raise _Problem(415, "invalid_image", str(e)) from e
        t_val = time.perf_counter()
        rid = request_id or str(uuid.uuid4())
        rec, amap, tm = await run_in_threadpool(pool.predict, category, data, f".{ext}", image_id, rid,
                                                request.headers.get("x-capture-utc") or None)
        t_enc = time.perf_counter()
        hm = encode_heatmap(amap) if amap is not None else None
        with lock:
            counters["ok" if rec["status"] in ("ok", "degraded") else "model_errors"] += 1
        t_end = time.perf_counter()
        return {"protocol": PROTOCOL, "record": rec, "heatmap": hm, "service_timing_ms": {
            "read": (t_read - t0) * 1e3, "validate": (t_val - t_read) * 1e3, "gpu_wait": tm["gpu_wait"],
            "model": tm["model"], "encode": (t_end - t_enc) * 1e3, "handler_total": (t_end - t0) * 1e3}}

    return app
