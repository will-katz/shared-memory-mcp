#!/usr/bin/env bash
# Flip local SHARED_MEMORY_URL to API Gateway; keep token; re-register MCP clients.
set -euo pipefail
ORIGIN="${1:?usage: cutover.sh https://<api-id>.execute-api.<region>.amazonaws.com}"
ENV_FILE="${HOME}/.config/same-chat-handoffs/shared-memory.env"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

mkdir -p "$(dirname "$ENV_FILE")"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "missing $ENV_FILE" >&2
  exit 1
fi

# shellcheck disable=SC1090
set -a && . "$ENV_FILE" && set +a
TOKEN="${SHARED_MEMORY_TOKEN:?}"
umask 077
cat > "$ENV_FILE" <<EOF
SHARED_MEMORY_URL=$ORIGIN
SHARED_MEMORY_TOKEN=$TOKEN
EOF
chmod 600 "$ENV_FILE"
echo "updated $ENV_FILE -> $ORIGIN"

# Smoke
curl -sS -X POST "$ORIGIN/v1/memory/search" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"query":"phlange","limit":2}' | python3 -c 'import sys,json; d=json.load(sys.stdin); print("recall_ok", len(d.get("results") or []))'

if [[ -x "$ROOT/.venv/bin/python" ]]; then
  "$ROOT/.venv/bin/python" "$ROOT/hosted/register.py" cursor --env-file "$ENV_FILE" || true
  "$ROOT/.venv/bin/python" "$ROOT/hosted/register.py" codex --env-file "$ENV_FILE" || true
fi

echo "ChatGPT plugin URL: $ORIGIN/mcp/$TOKEN"
echo "cutover complete"
