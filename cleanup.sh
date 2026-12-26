#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SANDBOX="${SCRIPT_DIR}/.sandbox-prover-v2"

if [ -d "${SANDBOX}" ]; then
  echo "Removing isolated sandbox: ${SANDBOX}"
  du -sh "${SANDBOX}" || true
  rm -rf "${SANDBOX}"
  echo "Cleanup complete. Zero leftover venv, uv cache, or HF model files."
else
  echo "No sandbox found at ${SANDBOX}."
fi
