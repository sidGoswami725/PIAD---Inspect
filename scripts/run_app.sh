#!/usr/bin/env bash
# Start the inspection backend (FastAPI + Uvicorn) on the workstation.
#   scripts/run_app.sh [--config configs/app/default.yaml] [--host 127.0.0.1] [--port 8000]
# Environment overrides: PIAD_APP_HOST, PIAD_APP_PORT, PIAD_APP_DATA_DIR, PIAD_APP_INSTANCE, PIAD_CLOUD_URL,
# PIAD_EDGE_DEVICE, PIAD_LOG_LEVEL (see src/piad_ec/app/config.py).
# Phase 6.1: backend only. The cloud inference service (PatchCore) is added in Phase 6.2; until it runs, the backend
# reports the cloud as unreachable ("degraded") and uncertain items go to REVIEW.
set -euo pipefail
cd "$(dirname "$0")/.."
export HF_HUB_OFFLINE=1
exec .venv/bin/python -m piad_ec.app "$@"
