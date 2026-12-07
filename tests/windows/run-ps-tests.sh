#!/usr/bin/env bash
# Runs tests/windows/ps-tests.ps1 under PowerShell 7: locally if pwsh is installed, else in Docker.
# Its plan.json and filled-*.json land in $1 (default: a temporary folder) for tests/test_portable.py.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${1:-$(mktemp -d)}
mkdir -p "$OUT"
if command -v pwsh >/dev/null; then
  pwsh -NoProfile -File "$ROOT/tests/windows/ps-tests.ps1" -Out "$OUT"
else
  docker build -q -t splitnet-pwsh-test "$ROOT/tests/windows" >/dev/null
  docker run --rm -v "$ROOT:/src:ro" -v "$OUT:/out" splitnet-pwsh-test \
    pwsh -NoProfile -File /src/tests/windows/ps-tests.ps1 -Out /out
fi
