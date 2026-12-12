# Secure Universal Memory Sync — contract v1

Instinct (and similar) push **ciphertext + client embeddings** through a browser upload page. The server never receives plaintext passages on the sync path and does **not** call Bedrock Titan for sync ingest.

**Existing MCP clients keep the same `/mcp/<token>` URLs.** After Instinct is paired onto the **same** workspace with MCP bridge escrow, `recall` returns decrypted Instinct rows alongside plaintext MCP notes (hybrid Titan + `sync-embed-v1` search). ANN queries are **split by row type** (Titan only on plaintext, sync-embed only on encrypted) so the two vector spaces never compete; escrow also unlocks lexical scoring on decrypted Instinct text and a one-slot sync coverage floor when ANN finds a hit. Sync is default-off until pairing. A sync-schema migrate failure is logged and deferred — it must not take down MCP.

**MCP bridge residual:** the workspace key is escrowed server-side so ChatGPT/Claude/Cursor/Gemini/etc. can read Instinct ciphertext. At-rest rows stay encrypted; authorized recall can decrypt.

**Status:** live on the unified `handoffs` workspace (pairing + escrow + hybrid recall). Security pilot gates in the table below remain the regression bar for `/v1/sync` — they are covered by `aws/lambda/memory/test/sync.test.mjs`.

## Envelope

| Field | Rule |
|-------|------|
| `contract_version` | `"1"` |
| `batch_id` | Opaque string, 8–128 chars, unique per logical batch |
| `digest` | `sha256` hex of canonical JSONL payload (see below) |
| `connection_id` | Stable id for this Instinct↔workspace link |
| `cutoff` | ISO-8601; advance only after full batch receipt |
| `expected_counts` | `{ messages, notes, chunks }` |
| `chunks[]` | Bounded list of encrypted chunks |

### Chunk object

```json
{
  "id": "sync:<connection>:<conversation>:<message>:<chunk_index>",
  "conversation_id": "…",
  "message_id": "…",
  "chunk_index": 0,
  "note_key": null,
  "revision": 1,
  "content_hash": "<sha256 of plaintext>",
  "iv": "<base64 12 bytes>",
  "ciphertext": "<base64 AES-256-GCM>",
  "embedding": [<1024 floats>],
  "embed_model": "sync-embed-v1",
  "created_at": "2026-12-11T00:00:00.000Z"
}
```

- **Crypto:** AES-256-GCM, 12-byte IV, workspace data key (never sent to server).
- **Embed:** `sync-embed-v1` (local feature-hashing, 1024-d, L2-normalized). Same algorithm used for MCP query vectors on sync-enabled workspaces so Titan is unused on that path.
- **Reject** any chunk/field named `text`, `passage`, or `plaintext`.

### Canonical digest

UTF-8 JSON array of chunks sorted by `id`, each object with keys in alphabetical order, then `sha256` hex. Server recomputes from accepted chunks.

## Limits

| Limit | Value |
|-------|-------|
| Max batch body | 256 KiB |
| Max chunks / batch | 50 |
| Max requests / connection / min | 12 |
| Max batches / workspace / hour | 60 |
| Max ciphertext (b64) / chunk | 4096 |
| Pairing code TTL | 15 minutes, single use |
| Upload session TTL | 24 hours (revocable) |

## Checkpoints

- Instinct: 5 minutes active / 15 overnight; single flier; 30 minutes overlap.
- Server stores last confirmed cutoff per `(workspace, connection_id)`.
- Replay: same `batch_id` + `digest` → same metadata receipt. Same `batch_id` + different digest → 409, no mutation.
- Note replace: atomic by `note_key` + `revision`; missing file alone never deletes.

## Residual limits (not bugs)

- Compromised Instinct/browser before encrypt can exfiltrate plaintext.
- Embeddings leak approximate semantics without decrypt.
- Last confirmed upload ≠ live freshness.
- Lost workspace key → ciphertext unrecoverable.
- MCP read token + escrowed workspace: authorized `recall` returns decrypted Instinct text (same trust boundary as plaintext MCP notes).
- Stolen upload session can inject false ciphertext until revocation/eviction (also noted in `hosted/MEMORY.md`).
- Instinct freshness still depends on the browser standing schedule (no auto-capture extension yet).
- Redaction is pattern-based (MCP URLs, Bearer tokens, pairing codes, keys, vault links). Novel secret shapes can still slip through — prefer omitting them in the change set.

## Security pilot gates (must pass before live Instinct)

| Gate | Expected |
|------|----------|
| Pairing TTL / one-time use | Expired and reused codes → `403` |
| Revocation mid-upload | Subsequent batches → `401`; fail closed |
| Forged / disallowed `Origin` | `403`, no write |
| Missing / bad CSRF | `403` |
| Rate-limit exceed | `429` |
| Cross-workspace / wrong `connection_id` | `403`/`401` |
| Replay same `batch_id`+digest | Metadata receipt, no double write |
| Conflicting digest | `409`, no mutation |
| No cleartext at rest | DB holds ciphertext only for sync rows |
| No Bedrock on sync | Sync ingest never calls Titan |

Also covered in `aws/lambda/memory/test/sync.test.mjs`: short/long messages, note-only + atomic rewrite, empty batch rejection (idle = no upload).

## Instinct scheduling (standing instructions)

1. Check message IDs + note hashes every 5 minutes (15 overnight).
2. If no changes and no pending retry, do not open the browser.
3. Otherwise open the sync upload page, attach the JSONL change set, confirm receipt metadata.
4. Omit secrets when building the change set (MCP URLs, Bearer tokens, pairing codes, workspace keys, vault links). The upload page also redacts those patterns before encrypt/embed — **do not pause the standing schedule** just because a chat mentioned a secret; upload the rest.
5. Keep checkpoints outside monitored notes; never store the MCP URL.

## Operator API (pilot)

| Route | Auth | Purpose |
|-------|------|---------|
| `POST /v1/sync/admin/issue` | MCP write Bearer | Issue one-time pairing code (`pilot-*` or own workspace) |
| `POST /v1/sync/admin/revoke` | MCP write Bearer | Revoke `connection_id` (in-flight uploads fail closed) |
| `POST /v1/sync/admin/readonly-token` | MCP write Bearer | Mint `can_write=false` MCP URL for reviewers |
| `POST /v1/sync/pair` | Same-origin | Redeem code + key fingerprint → upload session + CSRF |
| `POST /v1/sync` | Session + CSRF | Encrypted batch ingest (metadata receipt only) |
| `GET /sync/recall` | Browser | On-demand recall page (decrypts locally) |
| `POST /v1/sync/search` | Session + CSRF | Search paired workspace; returns ciphertext for local decrypt |

**Pilot scope:** unified personal `handoffs` workspace is live; no production multi-tenant rollout yet.

## Local decrypt

```js
import { decryptRecallResults } from "../../hosted/sync_decrypt.mjs";
// SHARED_MEMORY_WORKSPACE_KEY_B64 from Keychain / user store (never committed)
```
