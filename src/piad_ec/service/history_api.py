"""Read-only inspection history API.

``HistoryAPI`` holds the framework-agnostic handlers (all validation and data access) returning (status, strict
JSON-able body). Two thin adapters expose them: ``piad_ec.service.api.create_app`` (FastAPI) and ``make_wsgi_app``
(standard library, no dependency).

Routes:  GET /health
         GET /items?limit=&offset=&decision=&source=&basis=&category_key=
         GET /items/<item_id>      item, final decision with its routing trace, prediction records, events
         GET /stats                counts by decision / basis / source, routing states, late records, duplicates,
                                   system-failure dispositions vs model rejects, missed deadlines
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs

from piad_ec.service.db import InspectionDB, json_safe
from piad_ec.service.policy import DECISIONS

API_VERSION = "piad_ec.history/1"
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class HistoryAPI:
    def __init__(self, db: InspectionDB, max_limit: int = 500):
        self.db, self.max_limit = db, max_limit

    def health(self) -> tuple[int, dict]:
        return 200, {"api": API_VERSION, "status": "ok"}

    def list_items(self, limit: int = 50, offset: int = 0, decision: str | None = None, source: str | None = None,
                   category_key: str | None = None, basis: str | None = None) -> tuple[int, dict]:
        if not (1 <= limit <= self.max_limit) or offset < 0:
            return 400, {"error": f"limit must be 1..{self.max_limit}, offset >= 0"}
        if decision not in (None, *DECISIONS):
            return 400, {"error": f"decision must be one of {DECISIONS}"}
        if basis not in (None, "model", "model_fallback", "system_failure"):
            return 400, {"error": "basis must be model, model_fallback or system_failure"}
        rows = self.db.items(limit=limit, offset=offset, decision=decision, source=source, basis=basis,
                             category_key=category_key)
        return 200, json_safe({"api": API_VERSION, "items": rows, "limit": limit, "offset": offset})

    def get_item(self, item_id: str) -> tuple[int, dict]:
        if not _UUID.match(item_id):
            return 400, {"error": "item id must be a UUID"}
        it = self.db.item(item_id)
        return (404, {"error": "unknown item"}) if it is None else (200, json_safe({"api": API_VERSION, "item": it}))

    def stats(self) -> tuple[int, dict]:
        return 200, json_safe({"api": API_VERSION, **self.db.stats()})


def make_wsgi_app(api: HistoryAPI):
    def app(environ, start_response):
        method, path = environ.get("REQUEST_METHOD", "GET"), environ.get("PATH_INFO", "/")
        q = {k: v[-1] for k, v in parse_qs(environ.get("QUERY_STRING", "")).items()}
        if method != "GET":
            status, body = 405, {"error": "read-only API: GET only"}
        elif path == "/health":
            status, body = api.health()
        elif path == "/stats":
            status, body = api.stats()
        elif path == "/items":
            try:
                status, body = api.list_items(int(q.get("limit", 50)), int(q.get("offset", 0)), q.get("decision"),
                                              q.get("source"), q.get("category_key"), basis=q.get("basis"))
            except ValueError:
                status, body = 400, {"error": "limit and offset must be integers"}
        elif path.startswith("/items/"):
            status, body = api.get_item(path[len("/items/"):])
        else:
            status, body = 404, {"error": "unknown route"}
        data = json.dumps(body, default=str).encode()
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed"}[status]
        start_response(f"{status} {reason}", [("Content-Type", "application/json"), ("Content-Length", str(len(data)))])
        return [data]
    return app
