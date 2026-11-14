"""Uvicorn server that tells the application when shutdown begins.

Uvicorn waits for open connections before the application's shutdown hook runs; long-lived live-update streams
(``/api/v1/events``) would hold that wait until ``timeout_graceful_shutdown``. The app's ``state.stopping`` event is
set first, so the streams end at once and shutdown proceeds (session drain, pipeline stop) without delay."""
from __future__ import annotations

import uvicorn


class AppServer(uvicorn.Server):
    def _app_stopping(self):
        return getattr(getattr(self.config.app, "state", None), "stopping", None)

    def handle_exit(self, sig, frame) -> None:
        ev = self._app_stopping()
        if ev is not None:
            ev.set()
        super().handle_exit(sig, frame)

    def request_exit(self) -> None:
        """Programmatic shutdown (tests, embedding)."""
        ev = self._app_stopping()
        if ev is not None:
            ev.set()
        self.should_exit = True
