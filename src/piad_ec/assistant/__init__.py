"""Inspection assistant (Phase 6.6): answers questions from stored inspection records, Phase 6.5 analytics and the
system status, through a fixed set of read-only query functions.

  tools.py      validated, read-only query functions (the only data access; no SQL from users or models)
  scope.py      which categories and sources a question names
  offline.py    deterministic rules: question -> query function -> templated answer (no language model)
  service.py    conversation context, logging
The assistant never decides, never changes routing, thresholds, actuator commands or models.
"""
