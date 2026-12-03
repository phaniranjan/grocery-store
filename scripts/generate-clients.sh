#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -n "${PYTHON_BIN:-}" ]]; then
  PYTHON="${PYTHON_BIN}"
elif [[ -x "${REPO_ROOT}/backend/.venv/bin/python" ]]; then
  PYTHON="${REPO_ROOT}/backend/.venv/bin/python"
elif [[ -x "${REPO_ROOT}/backend/.venv/Scripts/python.exe" ]]; then
  PYTHON="${REPO_ROOT}/backend/.venv/Scripts/python.exe"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON="python3"
else
  PYTHON="python"
fi

TMP_SPEC="$(mktemp -t grocery-openapi-XXXXXX.json)"
cleanup() {
  rm -f "${TMP_SPEC}"
}
trap cleanup EXIT

"${PYTHON}" "${REPO_ROOT}/scripts/export_openapi.py" --output "${TMP_SPEC}"
npm --prefix "${REPO_ROOT}/web" run generate:api -- --spec "${TMP_SPEC}"

# Cycle 1.5.4 will append Dart/Flutter client generation here.
