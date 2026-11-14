#!/usr/bin/env bash
# Start the workstation stack: cloud inference service (PatchCore, all categories resident) + backend.
# Waits for the service to be ready before starting the backend; Ctrl-C stops both.
# Phase 6.7: prefer scripts/demo.sh (pre-start checks, readiness checks, graceful down, status; docs/RUN_SYSTEM.md).
#   scripts/run_stack.sh            (service :8001, backend :8000; same environment overrides as the two scripts)
set -euo pipefail
cd "$(dirname "$0")/.."
SVC_PORT="${PIAD_INFER_PORT:-8001}"
export PIAD_CLOUD_URL="${PIAD_CLOUD_URL:-http://127.0.0.1:${SVC_PORT}}"
scripts/run_cloud_service.sh --port "$SVC_PORT" &
SVC=$!
trap 'kill -TERM $SVC ${APP:-} 2>/dev/null; wait' INT TERM EXIT
echo "waiting for the cloud service (loading models) ..."
until curl -sf "http://127.0.0.1:${SVC_PORT}/v1/health/ready" >/dev/null; do
  kill -0 $SVC 2>/dev/null || { echo "cloud service exited"; exit 1; }
  sleep 1
done
echo "cloud service ready; starting the backend"
scripts/run_app.sh "$@" &
APP=$!
wait $APP
