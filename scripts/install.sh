#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="${VENV_DIR:-.venv}"
WITH_DEV="${WITH_DEV:-0}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

echo "[AEKB] Checking Python version..."
if ! "${PYTHON_BIN}" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "ERROR: Python 3.11+ is required." >&2
  exit 1
fi

if [ ! -d "${VENV_DIR}" ]; then
  echo "[AEKB] Creating virtual environment at ${VENV_DIR}..."
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

VENV_PY="${REPO_ROOT}/${VENV_DIR}/bin/python"
echo "[AEKB] Upgrading pip and installing AEKB..."
"${VENV_PY}" -m pip install --upgrade pip setuptools wheel
if [ "${WITH_DEV}" = "1" ]; then
  "${VENV_PY}" -m pip install -e ".[dev]"
else
  "${VENV_PY}" -m pip install -e .
fi

echo "[AEKB] Verifying environment & dependencies..."
"${VENV_PY}" -m pip check
"${VENV_PY}" "${REPO_ROOT}/scripts/doctor.py"

echo ""
echo "[AEKB] Installation complete."
echo "  Quickstart demo : ${VENV_PY} examples/quickstart.py"
echo "  Start HTTP API  : ${VENV_PY} -m aekb.cli serve-api --host 127.0.0.1 --port 8765"
echo "  Start MCP server: ${VENV_PY} -m aekb.cli serve-mcp --surface public"
echo "  Stop server     : Press Ctrl+C in the server terminal"
