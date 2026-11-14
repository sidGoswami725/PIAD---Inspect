#!/usr/bin/env bash
# Operator entry point (Phase 6.7): check | reset | up | down | status | validate-session  (docs/RUN_SYSTEM.md)
set -euo pipefail
cd "$(dirname "$0")/.."
export HF_HUB_OFFLINE=1
exec .venv/bin/python -m piad_ec.ops "$@"
