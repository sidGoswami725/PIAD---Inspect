"""Optional local language-model server for the assistant (Phase 6.8, D75): Qwen3-4B-Instruct-2507 through Transformers
in its own process, exposing an OpenAI-compatible ``/v1/chat/completions`` (with function tools) on loopback.

Not part of the inspection pipeline: the backend and the PatchCore service never import this package, and the
assistant falls back to its offline rules whenever this server is absent, busy, slow or failing."""
