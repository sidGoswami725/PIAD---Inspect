"""Inspection assistant (Phase 6.6): answers questions from stored inspection records, Phase 6.5 analytics and the
system status, through a fixed set of read-only query functions.

  tools.py      validated, read-only query functions (the only data access; no SQL from users or models)
  offline.py    deterministic question -> query function -> templated answer (no API key needed)
  llm.py        provider interface and the Anthropic implementation (manual tool-use loop)
  grounding.py  numeric grounding check of language-model answers against the retrieved facts
  service.py    mode selection, conversation context, timeouts, logging
The assistant never decides, never changes routing, thresholds, actuator commands or models.
"""
