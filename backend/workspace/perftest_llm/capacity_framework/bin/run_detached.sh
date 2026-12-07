#!/usr/bin/env bash
# Requires an explicitly authorized load-generator and an existing plan.
# The API key must already be in this process's environment; do not write it here.
set -euo pipefail
if [[ $# -ne 1 ]]; then
  printf 'Usage: %s /absolute/path/to/<scenario>/<run>/plan.json\n' "$0" >&2
  exit 2
fi
PLAN="$1"
if [[ ! -f "$PLAN" || "$PLAN" != /* || "$(basename "$PLAN")" != plan.json ]]; then
  printf 'An absolute immutable plan.json path is required.\n' >&2
  exit 2
fi
if [[ "${MODEL_GATEWAY_API_KEY:-}" == "" ]]; then
  printf 'MODEL_GATEWAY_API_KEY is absent; no connection was attempted.\n' >&2
  exit 2
fi
DEPLOY_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_NAME="$(basename -- "$(dirname -- "$PLAN")")"
SCENARIO_NAME="$(basename -- "$(dirname -- "$(dirname -- "$PLAN")")")"
UNIT="llm-capacity-${SCENARIO_NAME}-${RUN_NAME//[^a-zA-Z0-9_.-]/-}"
if ! command -v systemd-run >/dev/null || ! command -v python3 >/dev/null; then
  printf 'Linux systemd-run and python3 are required; no queue was launched.\n' >&2
  exit 2
fi
# Preserve the secret in systemd's in-memory process environment only. Do not
# record its value in the unit, output files or shell command line.
systemd-run --unit="$UNIT" --collect --quiet \
  --setenv=MODEL_GATEWAY_API_KEY \
  "$(command -v python3)" "$DEPLOY_ROOT/capacity.py" run --plan "$PLAN"
printf 'Submitted transient unit %s. Verify identity and heartbeats before reporting load.\n' "$UNIT"
