#!/usr/bin/env python3
"""Export Cloudflare D1 memories and load into Aurora via the AWS shared-memory API (re-embed on save).

Usage:
  # 1) Dump D1 (JSON lines of {id,source,text,sources_json,created_at,workspace})
  npx wrangler d1 execute instinct-bridge --remote --json --command \\
    \"SELECT workspace,id,source,text,sources_json,created_at FROM memories\" \\
    > /tmp/d1-memories.json

  # 2) Re-ingest through AWS API (Bedrock re-embed happens server-side on save)
  python aws/migrate/migrate.py \\
    --d1-json /tmp/d1-memories.json \\
    --url https://xxxx.execute-api.us-east-1.amazonaws.com \\
    --token \"$SHARED_MEMORY_TOKEN\"

Pins (about:*) are migrated first. Near-dupes merge via the API dedupe path.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def load_rows(path: Path) -> list[dict]:
    raw = json.loads(path.read_text())
    # wrangler --json: [{ results: [...], success }] or nested
    if isinstance(raw, list) and raw and isinstance(raw[0], dict) and "results" in raw[0]:
        return list(raw[0]["results"] or [])
    if isinstance(raw, dict) and "results" in raw:
        inner = raw["results"]
        if isinstance(inner, list) and inner and isinstance(inner[0], dict) and "results" in inner[0]:
            return list(inner[0]["results"] or [])
        return list(inner or [])
    if isinstance(raw, list):
        return raw
    raise SystemExit("Unrecognized D1 JSON shape")


def post(url: str, token: str, path: str, body: dict) -> dict:
    req = urllib.request.Request(
        url.rstrip("/") + path,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "shared-memory-migrate/1.0",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--d1-json", type=Path, required=True)
    parser.add_argument("--url", required=True, help="API Gateway origin")
    parser.add_argument("--token", required=True, help="SHARED_MEMORY_TOKEN")
    parser.add_argument("--sleep", type=float, default=0.15)
    parser.add_argument("--limit", type=int, default=0, help="Max rows (0=all)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    rows = load_rows(args.d1_json)
    # Prefer pinned facts first.
    rows.sort(key=lambda r: (0 if str(r.get("source") or "").startswith("about:") else 1, r.get("created_at") or ""))
    if args.limit > 0:
        rows = rows[: args.limit]

    counts = {"saved": 0, "merged": 0, "ignored": 0, "errors": 0, "planned": len(rows)}
    for i, row in enumerate(rows, 1):
        source = (row.get("source") or "migrate:unknown").strip()[:350]
        text = (row.get("text") or "").strip()
        if not text or len(text) > 1500:
            # Clamp oversized passages
            text = text[:1500].rstrip()
        if not text:
            continue
        if args.dry_run:
            print(f"[{i}/{len(rows)}] dry-run {source[:40]}")
            continue
        try:
            result = post(args.url, args.token, "/v1/memory/save", {"source": source, "text": text})
            state = str(result.get("state") or "saved")
            counts[state] = counts.get(state, 0) + 1
            if i % 25 == 0 or state == "saved" and i <= 5:
                print(f"[{i}/{len(rows)}] {state} {source[:48]}")
        except Exception as exc:
            counts["errors"] += 1
            print(f"[{i}/{len(rows)}] ERR {exc}", file=sys.stderr)
            time.sleep(min(5.0, args.sleep * 4))
        time.sleep(args.sleep)

    # Spot-check
    try:
        hit = post(args.url, args.token, "/v1/memory/search", {"query": "phlange", "limit": 3})
        print("recall_phlange", json.dumps(hit, indent=2)[:500])
    except Exception as exc:
        print("recall_phlange_failed", exc, file=sys.stderr)

    print(json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    main()
