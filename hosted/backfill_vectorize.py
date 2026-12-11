"""Backfill Vectorize from D1 memory_embeddings (one-shot ops helper)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INDEX = "shared-memory"
DB = "instinct-bridge"
BATCH = 50


def unpack_vector(raw: str) -> list[float]:
    if raw.startswith("f32b64:"):
        import base64
        import struct
        blob = base64.b64decode(raw[7:])
        return list(struct.unpack(f"<{len(blob) // 4}f", blob))
    parsed = json.loads(raw)
    if not isinstance(parsed, list) or len(parsed) != 384:
        raise ValueError("bad vector")
    return [float(x) for x in parsed]


def d1_query(sql: str) -> list[dict]:
    proc = subprocess.run(
        ["npx", "wrangler", "d1", "execute", DB, "--remote", "--json", "--command", sql],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout)
    payload = json.loads(proc.stdout)
    # wrangler --json shape: [{results: [...], success: true}, ...]
    if isinstance(payload, list) and payload:
        return payload[0].get("results") or []
    if isinstance(payload, dict):
        result = payload.get("result") or payload.get("results") or []
        if result and isinstance(result, list) and isinstance(result[0], dict) and "results" in result[0]:
            return result[0]["results"] or []
        return result if isinstance(result, list) else []
    return []


def upsert_ndjson(lines: list[str]) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".ndjson", delete=False) as fh:
        fh.write("\n".join(lines) + "\n")
        path = fh.name
    try:
        proc = subprocess.run(
            ["npx", "wrangler", "vectorize", "upsert", INDEX, f"--file={path}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout)
        print(proc.stdout.strip() or f"upserted {len(lines)}")
    finally:
        os.unlink(path)


def main() -> None:
    workspaces = d1_query("SELECT DISTINCT workspace FROM memory_embeddings")
    total = 0
    for row in workspaces:
        workspace = row["workspace"]
        namespace = hashlib.sha256(workspace.encode()).hexdigest()[:32]
        print(f"workspace={workspace} namespace={namespace}")
        offset = 0
        while True:
            # Keep batches small — vector blobs are large in JSON.
            sql = (
                "SELECT id, vector FROM memory_embeddings "
                f"WHERE workspace='{workspace.replace(chr(39), chr(39)+chr(39))}' "
                f"ORDER BY id LIMIT {BATCH} OFFSET {offset}"
            )
            batch = d1_query(sql)
            if not batch:
                break
            lines = []
            for item in batch:
                try:
                    values = unpack_vector(item["vector"])
                except Exception as exc:
                    print(f"skip {item.get('id')}: {exc}", file=sys.stderr)
                    continue
                lines.append(json.dumps({
                    "id": item["id"],
                    "values": values,
                    "namespace": namespace,
                }))
            if lines:
                upsert_ndjson(lines)
                total += len(lines)
            offset += len(batch)
            if len(batch) < BATCH:
                break
    print(f"done total={total}")


if __name__ == "__main__":
    main()
