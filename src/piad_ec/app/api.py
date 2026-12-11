"""FastAPI application of the inspection backend (``/api/v1``). Routes only translate HTTP <-> services.

Errors are JSON problems: ``{"error": {"status", "code", "message", "request_id"}}``. Every response carries an
``X-Request-ID`` header (taken from the request or generated) that also appears in the structured logs.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from piad_ec.app import datamgmt as DM
from piad_ec.app import services as S
from piad_ec.app.config import AppConfig
from piad_ec.app.context import AppContext, build_context
from piad_ec.app.logs import request_id_var
from piad_ec.acquisition.manager import SessionError
from piad_ec.app.storage import MEDIA_TYPES
from piad_ec.service.policy import OUTCOMES

log = logging.getLogger("piad_ec.app.api")
API_VERSION = "piad_ec.app/1"
_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def _problem(status: int, code: str, message: str, detail: dict | None = None) -> JSONResponse:
    err = {"status": status, "code": code, "message": message, "request_id": request_id_var.get()}
    if detail:
        err["detail"] = detail
    return JSONResponse(status_code=status, content={"error": err})


def _version() -> dict:
    try:
        from piad_ec.repro.run import git_state
        g = git_state()
        return {"api": API_VERSION, "git_commit": g.get("commit"), "git_dirty": g.get("dirty")}
    except Exception:  # noqa: BLE001
        return {"api": API_VERSION, "git_commit": None, "git_dirty": None}


def create_app(ctx: AppContext | None = None, cfg: AppConfig | None = None) -> FastAPI:
    """``ctx``: a prebuilt context (tests; not closed by the app). Otherwise built from ``cfg`` at start-up."""
    if ctx is None and cfg is None:
        raise ValueError("create_app needs a context or a configuration")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.stopping.clear()                    # a restarted server serves live updates again
        if ctx is None:
            app.state.ctx = await run_in_threadpool(build_context, cfg)
            log.info("application ready", extra={"categories": sorted(app.state.ctx.policies)})
        app.state.version = _version()
        yield
        if ctx is None:
            await run_in_threadpool(app.state.ctx.close)
            log.info("application stopped")

    app = FastAPI(title="PIAD edge-cloud inspection backend", version=API_VERSION, lifespan=lifespan,
                  description="Edge (EfficientAD-S, EXPERIMENTAL pilot) and cloud (PatchCore serve-v1) inspection. "
                              "Routing thresholds are a DEMO configuration, not a calibrated production policy.")
    if ctx is not None:
        app.state.ctx = ctx
        app.state.version = _version()
    conf = (ctx.cfg if ctx is not None else cfg)
    app.state.stopping = threading.Event()        # set when the server starts shutting down (AppServer)
    max_bytes = int(conf.server.max_upload_mb * 1024 * 1024)
    if conf.server.cors_origins:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=list(conf.server.cors_origins), allow_methods=["GET", "POST"],
                           allow_headers=["Content-Type", "X-Request-ID"])

    def C(request: Request) -> AppContext:  # noqa: N802
        return request.app.state.ctx

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = re.sub(r"[^A-Za-z0-9._:-]", "", request.headers.get("x-request-id") or "")[:64] or uuid.uuid4().hex
        token = request_id_var.set(rid)
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001 - unhandled errors: logged with traceback, JSON 500 to the client
            log.exception("unhandled error", extra={"path": request.url.path})
            response = _problem(500, "internal_error", "internal server error (see server logs with this request id)")
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")     # Phase 6.7 security review
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        log.info("request", extra={"method": request.method, "path": request.url.path,
                                   "status": response.status_code, "ms": round((time.perf_counter() - t0) * 1e3, 2)})
        request_id_var.reset(token)
        return response

    @app.exception_handler(S.AppError)
    async def app_error(request: Request, e: S.AppError):
        return _problem(e.status, e.code, e.message)

    @app.exception_handler(DM.DataError)
    async def data_error(request: Request, e: DM.DataError):
        return _problem(e.status, e.code, e.message, e.detail)

    @app.exception_handler(SessionError)
    async def session_error(request: Request, e: SessionError):
        return _problem(e.status, e.code, e.message, e.detail)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "http_error")
        return _problem(e.status_code, code, str(e.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, e: RequestValidationError):
        msg = "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())
        return _problem(422, "validation_error", msg)

    # ------------------------------------------------------------------ root, health, system, models
    @app.get("/")
    def root(request: Request):
        if "text/html" in request.headers.get("accept", ""):       # a browser: open the dashboard
            return RedirectResponse("/app/", status_code=307)
        return {"name": "PIAD edge-cloud inspection backend", "api": "/api/v1", "docs": "/docs",
                "dashboard": "/app/", "version": API_VERSION}

    @app.get("/api/v1/health")
    def health():
        return {"status": "alive", "api": API_VERSION}

    @app.get("/api/v1/health/ready")
    def ready(request: Request):
        status, body = S.readiness(C(request))
        return JSONResponse(status_code=status, content=body)

    @app.get("/api/v1/system/status")
    def system_status(request: Request):
        return S.system_status(C(request), request.app.state.version)

    @app.get("/api/v1/system/errors")
    def system_errors(request: Request, limit: int = Query(20, ge=1, le=200)):
        return S.stats_failures(C(request), limit=limit)

    @app.get("/api/v1/models")
    def models(request: Request):
        return S.models_view(C(request))

    @app.get("/api/v1/categories")
    def categories(request: Request):
        ctx = C(request)
        none = {"registry_id": None, "status": None, "loaded": None}       # PatchCore-only category: no edge model
        return {"categories": [{"category_key": ck, "edge_model": ctx.edge_models.get(ck, none)["registry_id"],
                                "edge_status": ctx.edge_models.get(ck, none)["status"],
                                "edge_loaded": ctx.edge_models.get(ck, none)["loaded"], "cloud_only": p.cloud_only,
                                "cloud_model": ctx.cloud_models[ck]["registry_id"], "policy_id": p.policy_id,
                                "policy_status": p.status} for ck, p in ctx.policies.items()]}

    # ------------------------------------------------------------------ inspections
    @app.post("/api/v1/inspections", status_code=201)
    async def submit(request: Request, category: str = Query(..., min_length=1, max_length=200),
                     filename: str | None = Query(None, max_length=255),
                     item_ref: str | None = Query(None, max_length=200),
                     source_type: str = Query("api_upload"), capture_utc: str | None = Query(None, max_length=64)):
        t_recv = time.monotonic()
        cl = request.headers.get("content-length")
        if cl is not None and cl.isdigit() and int(cl) > max_bytes:
            raise S.AppError(413, "too_large", f"image larger than {conf.server.max_upload_mb} MB")
        body = await request.body()
        if len(body) > max_bytes:
            raise S.AppError(413, "too_large", f"image larger than {conf.server.max_upload_mb} MB")
        if not body:
            raise S.AppError(400, "empty_body", "request body must contain the image bytes")
        view, created = await run_in_threadpool(
            S.submit_image, C(request), body, category_key=category, filename=filename, item_ref=item_ref,
            source_type=source_type, capture_utc=capture_utc, received_monotonic=t_recv)
        return JSONResponse(status_code=201 if created else 200, content={"created": created, "duplicate": not created,
                                                                          "inspection": view})

    @app.get("/api/v1/inspections")
    def list_inspections(request: Request, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                         outcome: str | None = None, category: str | None = None, source: str | None = None,
                         source_type: str | None = None, session_id: str | None = None,
                         escalated: bool | None = None, since: str | None = None, until: str | None = None,
                         q: str | None = Query(None, max_length=100), min_edge_score: float | None = None,
                         max_edge_score: float | None = None):
        if outcome is not None and outcome not in OUTCOMES:
            raise S.AppError(422, "invalid_outcome", f"outcome must be one of {OUTCOMES}")
        f = dict(outcome=outcome, category_key=category, source=source, source_type=source_type,
                 session_id=session_id, escalated=escalated, since=_utc(since, "since"), until=_utc(until, "until"), q=q,
                 min_edge_score=min_edge_score, max_edge_score=max_edge_score)
        ctx = C(request)
        return {"total": ctx.db.count_items(**f), "limit": limit, "offset": offset,
                "items": [S.summary_row(r) for r in ctx.db.items(limit=limit, offset=offset, **f)]}

    @app.get("/api/v1/inspections/{item_id}")
    def get_inspection(request: Request, item_id: str):
        _check_uuid(item_id)
        return S.inspection_view(C(request), item_id)

    @app.get("/api/v1/inspections/{item_id}/image")
    def get_image(request: Request, item_id: str, download: bool = False):
        _check_uuid(item_id)
        p = S.image_file(C(request), item_id, "image")
        kw = {}
        if download:                                  # "save image": original bytes with a readable file name
            it = C(request).db.item_row(item_id) or {}
            stem = re.sub(r"[^A-Za-z0-9._-]+", "_", (it.get("filename") or "image").rsplit(".", 1)[0])[:80] or "image"
            kw["filename"] = f"{stem}_{item_id[:8]}{p.suffix}"
        return FileResponse(p, media_type=MEDIA_TYPES.get(p.suffix.lstrip("."), "application/octet-stream"), **kw)

    @app.get("/api/v1/inspections/{item_id}/thumbnail")
    def get_thumbnail(request: Request, item_id: str):
        _check_uuid(item_id)
        return FileResponse(S.image_file(C(request), item_id, "thumbnail"), media_type="image/jpeg")

    @app.get("/api/v1/inspections/{item_id}/heatmap/{request_id}")
    def get_heatmap(request: Request, item_id: str, request_id: str, overlay: bool = False):
        _check_uuid(item_id)
        _check_uuid(request_id)
        return FileResponse(S.heatmap_file(C(request), item_id, request_id, overlay), media_type="image/png")

    # ------------------------------------------------------------------ statistics
    @app.get("/api/v1/stats/overview")
    def overview(request: Request, category: str | None = None, session_id: str | None = None,
                 since: str | None = None, until: str | None = None):
        return S.stats_overview(C(request), category_key=category, session_id=session_id, since=_utc(since, "since"),
                                until=_utc(until, "until"))

    @app.get("/api/v1/stats/categories")
    def stats_categories(request: Request, since: str | None = None):
        return S.stats_categories(C(request), since=_utc(since, "since"))

    @app.get("/api/v1/stats/latency")
    def stats_latency(request: Request, category: str | None = None, since: str | None = None,
                      until: str | None = None):
        return S.stats_latency(C(request), category_key=category, since=_utc(since, "since"), until=_utc(until, "until"))

    @app.get("/api/v1/stats/failures")
    def stats_failures(request: Request, limit: int = Query(20, ge=1, le=200)):
        return S.stats_failures(C(request), limit=limit)

    @app.get("/api/v1/stats/timeseries")
    def stats_timeseries(request: Request, bucket: str = "minute", category: str | None = None,
                         since: str | None = None):
        return S.stats_timeseries(C(request), bucket, category_key=category, since=_utc(since, "since"))

    # ------------------------------------------------------------------ acquisition: sources and sessions
    def A(request: Request):  # noqa: N802
        return C(request).acquisition

    async def _json(request: Request) -> dict:
        raw = await request.body()
        if not raw:
            return {}
        try:
            import json
            v = json.loads(raw)
        except ValueError:
            raise S.AppError(400, "invalid_json", "the request body must be JSON") from None
        if not isinstance(v, dict):
            raise S.AppError(400, "invalid_json", "the request body must be a JSON object")
        return v

    @app.get("/api/v1/sources/types")
    def source_types(request: Request):
        return A(request).source_types()

    @app.get("/api/v1/sources/devices")
    def source_devices(request: Request):
        return A(request).devices()

    @app.get("/api/v1/sources/folders")
    def source_folders(request: Request, root: str | None = Query(None, max_length=64),
                       path: str = Query("", max_length=1024)):
        return A(request).folders(root, path)

    @app.get("/api/v1/acquisition/status")
    def acquisition_status(request: Request):
        return S.json_safe(A(request).manager.overview())

    @app.post("/api/v1/sessions", status_code=201)
    async def create_session(request: Request):
        body = await _json(request)
        return S.json_safe(await run_in_threadpool(A(request).create, body))

    @app.get("/api/v1/sessions")
    def list_sessions(request: Request, limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0)):
        return S.json_safe(A(request).manager.list(limit, offset))

    @app.get("/api/v1/sessions/current")
    def current_session(request: Request):
        return {"session": S.json_safe(A(request).manager.current())}

    @app.get("/api/v1/sessions/{session_id}")
    def get_session(request: Request, session_id: str):
        _check_uuid(session_id)
        return S.json_safe(A(request).manager.view(session_id))

    @app.post("/api/v1/sessions/{session_id}/start")
    def start_session(request: Request, session_id: str):
        _check_uuid(session_id)
        return S.json_safe(A(request).manager.start(session_id))

    @app.post("/api/v1/sessions/{session_id}/pause")
    def pause_session(request: Request, session_id: str):
        _check_uuid(session_id)
        return S.json_safe(A(request).manager.pause(session_id))

    @app.post("/api/v1/sessions/{session_id}/resume")
    def resume_session(request: Request, session_id: str):
        _check_uuid(session_id)
        return S.json_safe(A(request).manager.resume(session_id))

    @app.post("/api/v1/sessions/{session_id}/stop")
    def stop_session(request: Request, session_id: str, mode: str = Query("drain", max_length=16)):
        _check_uuid(session_id)
        return S.json_safe(A(request).manager.stop(session_id, mode=mode, reason="user_stop"))

    @app.post("/api/v1/sessions/{session_id}/config")
    async def reconfigure_session(request: Request, session_id: str):
        """Live pacing change of a created / running / paused session (folder: interval_ms, speed; cameras:
        interval_ms). Applied at the next acquisition cycle; returns the session view with the active settings."""
        _check_uuid(session_id)
        body = await _json(request)
        return S.json_safe(await run_in_threadpool(A(request).manager.reconfigure, session_id, body))

    @app.post("/api/v1/sessions/{session_id}/replay", status_code=201)
    def replay_session(request: Request, session_id: str, start: bool = True):
        _check_uuid(session_id)
        return S.json_safe(A(request).replay(session_id, start=start))

    @app.post("/api/v1/sessions/{session_id}/source-error")
    async def session_source_error(request: Request, session_id: str):
        _check_uuid(session_id)
        body = await _json(request)
        code = str(body.get("code") or "client_error")[:64]
        message = str(body.get("message") or "")[:500]
        return S.json_safe(await run_in_threadpool(A(request).manager.source_error, session_id, code, message))

    @app.post("/api/v1/ingest/frames", status_code=202)
    async def ingest_frame(request: Request, session_id: str = Query(..., max_length=36),
                           client_seq: int | None = Query(None, ge=0), client_capture_utc: str | None = Query(None, max_length=64),
                           client_skipped: int | None = Query(None, ge=0)):
        _check_uuid(session_id)
        cl = request.headers.get("content-length")
        if cl is not None and cl.isdigit() and int(cl) > max_bytes:
            raise S.AppError(413, "too_large", f"image larger than {conf.server.max_upload_mb} MB")
        body = await request.body()
        if len(body) > max_bytes:
            raise S.AppError(413, "too_large", f"image larger than {conf.server.max_upload_mb} MB")
        client = {k: v for k, v in (("seq", client_seq), ("capture_utc", client_capture_utc),
                                    ("skipped", client_skipped)) if v is not None}
        return await run_in_threadpool(A(request).manager.ingest, session_id, body, client)

    # ------------------------------------------------------------------ analytics and exports (Phase 6.5)
    def _analytics_args(since, until, category, source_type, session_id):
        if source_type is not None and source_type not in S.SOURCE_TYPES:
            raise S.AppError(422, "invalid_source_type", f"source_type must be one of {S.SOURCE_TYPES}")
        return dict(since=_utc(since, "since"), until=_utc(until, "until"), category_key=category or None,
                    source_type=source_type or None, session_id=session_id or None)

    def _analytics(ctx_, args, bucket):
        from piad_ec.app.analytics import compute
        try:
            return compute(ctx_, **args, bucket=bucket)
        except ValueError as e:
            raise S.AppError(422, "invalid_range", str(e)) from e

    @app.get("/api/v1/analytics")
    def analytics(request: Request, since: str | None = None, until: str | None = None, category: str | None = None,
                  source_type: str | None = None, session_id: str | None = None,
                  bucket: str | None = Query(None, pattern="^(hour|day)$")):
        return _analytics(C(request), _analytics_args(since, until, category, source_type, session_id), bucket)

    def _csv(text: str, name: str):
        from fastapi.responses import Response
        return Response(text, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    def _stamp(args) -> str:
        """File-name part saying what an export holds: a session, a selection, or a time range."""
        part = lambda v: (v or "").replace(":", "").replace("+0000", "Z")[:17]  # noqa: E731
        if args.get("item_ids"):
            return f"selected_{len(args['item_ids'])}"
        if args.get("session_id"):
            return f"session_{str(args['session_id'])[:8]}"
        return f"{part(args.get('since')) or 'all'}_{part(args.get('until')) or 'now'}"

    @app.get("/api/v1/exports/analytics.csv")
    def export_analytics(request: Request, since: str | None = None, until: str | None = None,
                         category: str | None = None, source_type: str | None = None, session_id: str | None = None,
                         bucket: str | None = Query(None, pattern="^(hour|day)$")):
        from piad_ec.app.analytics import analytics_csv
        args = _analytics_args(since, until, category, source_type, session_id)
        return _csv(analytics_csv(_analytics(C(request), args, bucket)), f"piad_analytics_{_stamp(args)}.csv")

    def _export_filters(outcome, category, source_type, session_id, escalated, since, until, q, ids):
        if outcome is not None and outcome not in OUTCOMES:
            raise S.AppError(422, "invalid_outcome", f"outcome must be one of {OUTCOMES}")
        f = dict(outcome=outcome, category_key=category, source_type=source_type, session_id=session_id,
                 escalated=escalated, since=_utc(since, "since"), until=_utc(until, "until"), q=q)
        if ids:                                        # explicit selection: comma-separated inspection ids
            sel = [x for x in ids.split(",") if x]
            for x in sel:
                _check_uuid(x)
            f["item_ids"] = sel
        return f

    @app.get("/api/v1/exports/inspections.csv")
    def export_inspections(request: Request, outcome: str | None = None, category: str | None = None,
                           source_type: str | None = None, session_id: str | None = None,
                           escalated: bool | None = None, since: str | None = None, until: str | None = None,
                           q: str | None = Query(None, max_length=100), preamble: bool = True,
                           limit: int = Query(100000, ge=1, le=100000), ids: str | None = Query(None, max_length=200000)):
        from piad_ec.app.analytics import inspections_csv
        f = _export_filters(outcome, category, source_type, session_id, escalated, since, until, q, ids)
        ctx_ = C(request)
        rows = ctx_.db.export_rows(limit=limit, **f)
        return _csv(inspections_csv(rows, filters=f, total=ctx_.db.count_items(**f), preamble=preamble),
                    f"piad_inspections_{_stamp(f)}.csv")

    @app.get("/api/v1/exports/inspections.zip")
    def export_inspections_zip(request: Request, outcome: str | None = None, category: str | None = None,
                               source_type: str | None = None, session_id: str | None = None,
                               escalated: bool | None = None, since: str | None = None, until: str | None = None,
                               q: str | None = Query(None, max_length=100), heatmaps: bool = False,
                               ids: str | None = Query(None, max_length=200000)):
        """ZIP with inspections.csv, the original images and (``heatmaps=true``) the heatmap overlays."""
        from starlette.background import BackgroundTask
        f = _export_filters(outcome, category, source_type, session_id, escalated, since, until, q, ids)
        ctx_ = C(request)
        DM.cleanup_exports(ctx_)
        path = DM.export_zip(ctx_, f, heatmaps=heatmaps)
        return FileResponse(path, media_type="application/zip", filename=f"piad_inspections_{_stamp(f)}.zip",
                            headers={"Cache-Control": "no-store"},
                            background=BackgroundTask(lambda: path.unlink(missing_ok=True)))

    # ------------------------------------------------------------------ data management (storage, deletion)
    @app.get("/api/v1/data/storage")
    def data_storage(request: Request):
        return DM.storage_report(C(request))

    @app.post("/api/v1/data/delete")
    async def data_delete(request: Request):
        """Delete selected inspections and/or whole sessions with their files. Body: ``{"item_ids": [...],
        "session_ids": [...], "confirm": "delete"}``. Refused (nothing deleted) for active or in-flight data."""
        body = await _json(request)
        return await run_in_threadpool(DM.delete, C(request), body)

    @app.post("/api/v1/data/cleanup")
    async def data_cleanup(request: Request):
        """Remove stored files that no inspection refers to (older than 10 minutes). Body: ``{"confirm": "delete"}``."""
        body = await _json(request)
        return await run_in_threadpool(DM.cleanup_orphans, C(request), body)

    @app.get("/api/v1/sessions/{session_id}/summary")
    def session_summary(request: Request, session_id: str):
        from piad_ec.app.analytics import session_summary as summ
        _check_uuid(session_id)
        return summ(C(request), session_id)

    @app.get("/api/v1/sessions/{session_id}/summary.csv")
    def session_summary_csv(request: Request, session_id: str):
        from piad_ec.app.analytics import session_summary as summ
        from piad_ec.app.analytics import session_summary_csv as to_csv
        _check_uuid(session_id)
        return _csv(to_csv(summ(C(request), session_id)), f"piad_session_{session_id[:8]}.csv")

    # ------------------------------------------------------------------ assistant (rule-based, read-only)
    @app.get("/api/v1/assistant/status")
    def assistant_status(request: Request):
        return C(request).assistant.status()

    @app.post("/api/v1/assistant/query")
    async def assistant_query(request: Request):
        from piad_ec.assistant.tools import ToolError
        body = await _json(request)
        unknown = set(body) - {"question", "conversation_id"}
        if unknown:
            raise S.AppError(422, "invalid_request", f"unknown field(s) {sorted(unknown)}")
        q, cid = body.get("question"), body.get("conversation_id")
        if not isinstance(q, str):
            raise S.AppError(422, "invalid_question", "question must be a string")
        if cid is not None:
            if not isinstance(cid, str):
                raise S.AppError(422, "invalid_conversation", "conversation_id must be a string")
            _check_uuid(cid)
        try:
            return await run_in_threadpool(C(request).assistant.ask, q, cid)
        except ToolError as e:
            raise S.AppError(422, e.code, e.message) from e

    @app.delete("/api/v1/assistant/conversations/{conversation_id}")
    def assistant_forget(request: Request, conversation_id: str):
        _check_uuid(conversation_id)
        return {"forgotten": C(request).assistant.forget(conversation_id)}

    # ------------------------------------------------------------------ live updates (Server-Sent Events)
    @app.get("/api/v1/events")
    async def events(request: Request, since: int | None = Query(None, ge=0)):
        from piad_ec.app.events import stream
        ctx_ = C(request)
        last = request.headers.get("last-event-id")
        last_id = int(last) if last and last.isdigit() else since
        gen = stream(ctx_.events, replay=lambda a, n: [S.summary_row(r) for r in ctx_.db.decided_after(a, n)],
                     last_id=last_id, latest_seq=ctx_.db.latest_decision_seq,
                     stopping=lambda: request.app.state.stopping.is_set(),
                     hello={"utc": S.utc_now(), "api": API_VERSION})
        return StreamingResponse(gen, media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ dashboard (static single-page application)
    static_dir = Path(__file__).parent / "static"
    media = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2",
             ".png": "image/png", ".ico": "image/x-icon"}
    static_files = {p.relative_to(static_dir).as_posix(): media[p.suffix] for p in static_dir.rglob("*")
                    if p.is_file() and p.suffix in media}
    csp = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob: mediastream:; "
           "connect-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; "
           "frame-ancestors 'none'")

    @app.get("/app", include_in_schema=False)
    def app_no_slash():
        return RedirectResponse("/app/", status_code=307)

    @app.get("/app/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard():
        return HTMLResponse((static_dir / "index.html").read_text(encoding="utf-8"),
                            headers={"Content-Security-Policy": csp, "Cache-Control": "no-store"})

    @app.get("/acquisition", include_in_schema=False)
    def acquisition_page():                     # the 6.3 page is now the dashboard's Live page
        return RedirectResponse("/app/#/live", status_code=307)

    @app.get("/static/{name:path}", include_in_schema=False)
    def static_file(name: str):
        if name not in static_files:
            raise S.AppError(404, "not_found", "unknown static file")
        return FileResponse(static_dir / name, media_type=static_files[name], headers={"Cache-Control": "no-store"})

    return app


def _utc(v: str | None, name: str) -> str | None:
    """A time-range parameter as stored UTC text; 422 for anything that is not ISO 8601."""
    from piad_ec.service.db import normalize_utc
    try:
        return normalize_utc(v)
    except ValueError as e:
        raise S.AppError(422, "invalid_time", f"{name}: {e}") from e


def _check_uuid(v: str) -> None:
    import re
    if not re.match(_UUID, v):
        raise S.AppError(400, "invalid_id", "ids must be UUIDs")
