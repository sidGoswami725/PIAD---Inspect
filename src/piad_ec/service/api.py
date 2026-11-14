"""FastAPI adapter for the read-only inspection history (thin layer: no business logic here).

All validation and data access live in ``piad_ec.service.history_api.HistoryAPI``; this module only maps HTTP
requests to those handlers and their (status, body) results to JSON responses. Serving it needs an ASGI server
(e.g. uvicorn), which is not a project dependency yet; tests drive the ASGI app directly.

    from piad_ec.service.api import create_app
    app = create_app(HistoryAPI(InspectionDB("data/cache/service/<run>/inspections.sqlite")))
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from piad_ec.service.history_api import API_VERSION, HistoryAPI


def create_app(api: HistoryAPI) -> FastAPI:
    app = FastAPI(title="PIAD edge-cloud inspection history", version=API_VERSION,
                  description="Read-only: items, final decisions with their routing trace, prediction records, events.")

    def respond(result: tuple[int, dict]) -> JSONResponse:
        status, body = result
        return JSONResponse(status_code=status, content=body)

    @app.get("/health")
    def health() -> JSONResponse:
        return respond(api.health())

    @app.get("/items")
    def list_items(limit: int = 50, offset: int = 0, decision: str | None = None, source: str | None = None,
                   basis: str | None = None, category_key: str | None = None) -> JSONResponse:
        return respond(api.list_items(limit, offset, decision, source, category_key, basis=basis))

    @app.get("/items/{item_id}")
    def get_item(item_id: str) -> JSONResponse:
        return respond(api.get_item(item_id))

    @app.get("/stats")
    def stats() -> JSONResponse:
        return respond(api.stats())

    return app
