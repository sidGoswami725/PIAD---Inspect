"""Edge–cloud inspection service skeleton (Phase 5): orchestration only.

Layers (each replaceable):
  * ``ports``        – interfaces: image source, inference (edge / cloud), actuator;
  * ``sources``      – folder replay (PIAD images, read-only), webcam placeholder, logging / null actuators;
  * ``inference``    – adapters from the model-side ``SingleImagePredictor`` (real models, lazy imports) and mocks;
  * ``policy``       – routing policy with explicit states (confident normal / confident anomaly / uncertain);
                       thresholds are inputs, never chosen here; 'demo' vs 'approved' status;
  * ``db``           – SQLite inspection database (unique item ids and item refs, one final decision per item with
                       its full routing trace, late results, system failures kept apart from model rejects);
  * ``coordinator``  – edge first, escalation to cloud within the remaining deadline, cloud backlog limit, edge
                       fallback, system-failure disposition, duplicate handling, finalize-once;
  * ``history_api``  – read-only inspection history (framework-agnostic handlers + stdlib WSGI adapter);
  * ``api``          – FastAPI adapter over the same handlers (imports fastapi; nothing else here does).
No module here imports torch or model code at import time.
"""
