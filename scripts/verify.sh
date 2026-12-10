#!/usr/bin/env sh
set -eu

REPO_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "${REPO_ROOT}"

echo "[1/4] POSIX shell syntax check..."
sh -n install.sh
sh -n scripts/verify.sh

echo "[2/4] Python bytecode compilation check..."
python3 -m py_compile scripts/gateway_setup.py tests/test_gateway_setup.py

echo "[3/4] Running T0/T1/T2 test & security negative-control suite..."
python3 -m unittest discover -s tests -v

echo "[4/4] Installer dry-run smoke check..."
sh install.sh --dry-run --agent claude,opencode >/dev/null

echo "ALL CHECKS PASSED"
