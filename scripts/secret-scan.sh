#!/usr/bin/env bash
# Fail if high-risk secret patterns appear in tracked files.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PATTERN='(AKIA[0-9A-Z]{16}|sk-[a-zA-Z0-9]{20,}|ghp_[a-zA-Z0-9]{36}|github_pat_[a-zA-Z0-9_]{20,}|xox[baprs]-[0-9a-zA-Z-]{10,}|-----BEGIN (RSA |OPENSSH )?PRIVATE KEY-----|SHARED_MEMORY_TOKEN=[a-f0-9]{64})'
if git grep -nE "$PATTERN" -- . ':(exclude)*.lock' ':(exclude)*.pdf' 2>/dev/null | head -50; then
  echo "secret-scan: possible secrets in tracked files" >&2
  exit 1
fi
echo "secret-scan: ok"
