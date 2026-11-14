#!/usr/bin/env bash
# Start the cloud inference service (PatchCore serve-v1, all configured categories resident on the GPU).
#   scripts/run_cloud_service.sh [--config configs/inference_service/cloud.yaml] [--port 8001] [--categories a,b]
set -euo pipefail
cd "$(dirname "$0")/.."
export HF_HUB_OFFLINE=1
exec .venv/bin/python -m piad_ec.inference_service "$@"
