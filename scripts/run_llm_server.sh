#!/usr/bin/env bash
# Start the OPTIONAL local language-model server for the assistant (Qwen3-4B-Instruct-2507, Phase 6.8, D75).
#   scripts/run_llm_server.sh [--config configs/assistant/llm_server.yaml] [--port 8002] [--quick]
# Needs: .venv/bin/pip install --require-hashes --no-deps -r requirements-llm.lock.txt and the model in models/llm/
# (docs/MODEL_SETUP.md). The inspection application runs without it (assistant offline mode).
set -euo pipefail
cd "$(dirname "$0")/.."
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
exec .venv/bin/python -m piad_ec.llm_server "$@"
