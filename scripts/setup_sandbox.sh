#!/usr/bin/env bash
set -euo pipefail

# Bootstrap an isolated, single-directory sandbox for proofgate.
# Mirrors cleanup.sh: everything (venv, uv cache, HF weights, optional Lean 4)
# lives inside ${SANDBOX_DIR} so `bash cleanup.sh` reclaims 100% of disk usage.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SANDBOX_DIR="${SANDBOX_DIR:-${REPO_ROOT}/.sandbox-prover-v2}"
LEAN_VERSION="${LEAN_VERSION:-v4.37.1}"
WITH_LEAN=0
WITH_HYPOTHESIS=0
INSTALL_MLX=1
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: bash scripts/setup_sandbox.sh [options]

Creates an isolated proofgate sandbox containing:
  - Python virtual environment (${SANDBOX_DIR}/.venv)
  - uv cache (${SANDBOX_DIR}/.uv_cache)
  - Hugging Face cache (${SANDBOX_DIR}/.hf_cache)
  - Optional isolated Lean 4 toolchain (${SANDBOX_DIR}/.lean4)

Options:
  --sandbox-dir PATH    Target sandbox directory (default: .sandbox-prover-v2)
  --with-lean           Download and extract isolated Lean 4 into .lean4/
  --lean-version TAG    Lean 4 release tag (default: v4.37.1)
  --with-hypothesis     Install pytest + hypothesis for property-based fuzzing
  --no-mlx              Skip mlx-lm installation (useful on Linux or API-only setups)
  --dry-run             Print commands without making changes
  -h, --help            Show this help message and exit

Environment overrides:
  SANDBOX_DIR           Same as --sandbox-dir
  LEAN_VERSION          Same as --lean-version
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --sandbox-dir)
      [ $# -ge 2 ] || { echo "Error: --sandbox-dir requires a path" >&2; exit 2; }
      SANDBOX_DIR="$2"
      shift 2
      ;;
    --with-lean)
      WITH_LEAN=1
      shift
      ;;
    --lean-version)
      [ $# -ge 2 ] || { echo "Error: --lean-version requires a version tag (e.g. v4.37.1)" >&2; exit 2; }
      LEAN_VERSION="$2"
      shift 2
      ;;
    --with-hypothesis)
      WITH_HYPOTHESIS=1
      shift
      ;;
    --no-mlx)
      INSTALL_MLX=0
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

run_cmd() {
  if [ "${DRY_RUN}" -eq 1 ]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

detect_lean_asset() {
  local ver="${LEAN_VERSION#v}"
  local os arch
  os="$(uname -s)"
  arch="$(uname -m)"
  case "${os}:${arch}" in
    Darwin:arm64|Darwin:aarch64)
      echo "lean-${ver}-darwin_aarch64.zip"
      ;;
    Darwin:x86_64)
      echo "lean-${ver}-darwin.zip"
      ;;
    Linux:x86_64)
      echo "lean-${ver}-linux.zip"
      ;;
    Linux:aarch64|Linux:arm64)
      echo "lean-${ver}-linux_aarch64.zip"
      ;;
    *)
      echo "Error: Unsupported platform for automatic Lean 4 download: ${os} ${arch}" >&2
      return 1
      ;;
  esac
}

echo "Setting up isolated proofgate sandbox at: ${SANDBOX_DIR}"
run_cmd mkdir -p "${SANDBOX_DIR}/.hf_cache" "${SANDBOX_DIR}/.uv_cache"

export UV_CACHE_DIR="${SANDBOX_DIR}/.uv_cache"
export HF_HOME="${SANDBOX_DIR}/.hf_cache"
export HF_HUB_DISABLE_XET=1

VENV_PYTHON="${SANDBOX_DIR}/.venv/bin/python"
PACKAGES=()
if [ "${INSTALL_MLX}" -eq 1 ]; then
  PACKAGES+=("mlx-lm>=0.20")
fi
if [ "${WITH_HYPOTHESIS}" -eq 1 ]; then
  PACKAGES+=("pytest>=7.0" "hypothesis>=6.100")
fi

if command -v uv >/dev/null 2>&1; then
  echo "Using uv to create virtual environment..."
  run_cmd uv venv "${SANDBOX_DIR}/.venv"
  if [ ${#PACKAGES[@]} -gt 0 ]; then
    run_cmd uv pip install --python "${VENV_PYTHON}" "${PACKAGES[@]}"
  fi
else
  echo "uv not found; falling back to python3 -m venv + pip..."
  run_cmd python3 -m venv "${SANDBOX_DIR}/.venv"
  if [ ${#PACKAGES[@]} -gt 0 ]; then
    run_cmd "${VENV_PYTHON}" -m pip install --upgrade pip "${PACKAGES[@]}"
  fi
fi

if [ "${WITH_LEAN}" -eq 1 ]; then
  LEAN_VER_NO_V="${LEAN_VERSION#v}"
  LEAN_ASSET="$(detect_lean_asset)"
  LEAN_URL="https://github.com/leanprover/lean4/releases/download/${LEAN_VERSION}/${LEAN_ASSET}"
  LEAN_ROOT="${SANDBOX_DIR}/.lean4"
  LEAN_DEST="${LEAN_ROOT}/lean-${LEAN_VER_NO_V}"
  LEAN_ARCHIVE="${LEAN_ROOT}/${LEAN_ASSET}"

  echo "Installing isolated Lean 4 (${LEAN_VERSION}: ${LEAN_ASSET}) into ${LEAN_ROOT}..."
  run_cmd mkdir -p "${LEAN_ROOT}"
  if [ "${DRY_RUN}" -eq 1 ]; then
    run_cmd curl -fsSL -o "${LEAN_ARCHIVE}" "${LEAN_URL}"
    run_cmd unzip -q -o "${LEAN_ARCHIVE}" -d "${LEAN_ROOT}"
    run_cmd rm -f "${LEAN_ARCHIVE}"
  else
    EXISTING="$(find "${LEAN_ROOT}" -maxdepth 3 -path "*/lean-${LEAN_VER_NO_V}*/bin/lean" -type f 2>/dev/null | head -n 1 || true)"
    if [ -n "${EXISTING}" ]; then
      echo "Lean 4 already installed: ${EXISTING}"
    else
      curl -fsSL -o "${LEAN_ARCHIVE}" "${LEAN_URL}"
      if command -v unzip >/dev/null 2>&1; then
        unzip -q -o "${LEAN_ARCHIVE}" -d "${LEAN_ROOT}"
      else
        "${VENV_PYTHON}" -m zipfile -e "${LEAN_ARCHIVE}" "${LEAN_ROOT}"
        # zipfile -e does not preserve executable bits on Unix.
        chmod +x "${LEAN_ROOT}"/lean-"${LEAN_VER_NO_V}"*/bin/*
      fi
      rm -f "${LEAN_ARCHIVE}"
      INSTALLED_LEAN="$(find "${LEAN_ROOT}" -maxdepth 3 -path "*/lean-${LEAN_VER_NO_V}*/bin/lean" -type f 2>/dev/null | head -n 1 || true)"
      if [ -n "${INSTALLED_LEAN}" ]; then
        echo "Verified: $("${INSTALLED_LEAN}" --version)"
      else
        echo "Warning: extracted Lean archive but could not locate bin/lean under ${LEAN_DEST}" >&2
      fi
    fi
  fi
fi

cat <<EOF

Sandbox ready: ${SANDBOX_DIR}

Next steps:
  # 1. Run policy gate + inference smoke test
  "${VENV_PYTHON}" scripts/check_llm_fit.py --policy configs/policy.example.json --smoke-test --sandbox-dir "${SANDBOX_DIR}"

  # 2. Run the 3-stage email validation demo (auto-detects .lean4 if installed)
  "${VENV_PYTHON}" demo/run_demo.py --all --sandbox-dir "${SANDBOX_DIR}"

  # 3. Verify any file or git diff (with optional closed-loop proof repair)
  "${VENV_PYTHON}" scripts/verify_target.py --git-diff HEAD~1 --repair-retries 2 --sandbox-dir "${SANDBOX_DIR}"

  # 4. Remove the entire sandbox cleanly when finished
  bash cleanup.sh
EOF
