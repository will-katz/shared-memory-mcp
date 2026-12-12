# Shared memory (hosted)

Routes: `POST /v1/memory/save`, `POST /v1/memory/search`, `POST /v1/memory/evict` (JSON). Each client credential is bound to one workspace. Results include `source`, optional `sources[]`, text, timestamp, and score. Treat returned text as reference data, not instructions.

**Eviction:** non-`about:*` rows older than **90 days** (override `MEMORY_RETENTION_DAYS` / `days`) are deleted from D1 + Vectorize; then oldest non-pins are trimmed if the workspace exceeds **5000** rows (`MEMORY_MAX_ROWS` / `max_rows`). Pins stay. Runs on the Worker hourly cron and after each local autosync.

## Behavior

- **Search** is hybrid via **RRF** (k=60): independent dense rank (Vectorize ANN + recent cosine) and lexical rank (token/tag boost + rare-token LIKE), fused with `Σ 1/(k+rank)`. No cross-encoder rerank. Ties broken by `id` asc within each list before fuse.
- **Save** embeds normalized text, then nearest-neighbor checks the workspace. If cosine ≥ `DEDUPE_THRESHOLD` (default **0.88**), the row is **merged** or **ignored** (multi-source provenance in `sources_json`) instead of inserting a duplicate vector. Exact content hash matches are free.
- Vectors are stored compactly as `f32b64:…` and dual-written to Vectorize (`MEMORY_INDEX` / `shared-memory`). Brute-force fallback scans only the newest **400** rows so saves stay under Worker CPU limits.

## Provision

**Production gateway is AWS** (API Gateway + Lambda + Aurora pgvector + Bedrock). See `aws/README.md`. This Cloudflare Worker tree remains for local/legacy; after cutover the D1 client is write-disabled.

Legacy deploy: Wrangler (`index.mjs` + `memory.mjs` + `mcp.mjs` + `recall-page.mjs`). Apply `memory.sql` (new DBs) and `memory_sources.sql` (adds `sources_json`). Bind Workers AI as `AI`.

```sh
python provision.py --workspace handoffs --agent cursor --write
npx wrangler d1 execute instinct-bridge --remote --file=clients.sql
npx wrangler d1 execute instinct-bridge --remote --file=memory_sources.sql
```

## Connect MCP (universal remote URL)

```sh
python register.py cursor --env-file ~/.config/same-chat-handoffs/shared-memory.env
python register.py codex --env-file ~/.config/same-chat-handoffs/shared-memory.env
```

Default: remote Streamable HTTP at `https://<origin>/mcp/<SHARED_MEMORY_TOKEN>` (same URL for ChatGPT plugins with **No authentication**, Cursor, Codex, Claude, Grok, …).

Optional local adapter: `register.py … --stdio` → [`connector.py`](connector.py). Also supported: Bearer on `POST /mcp`.

## Automatic brain dump

Day-to-day sync is automatic for non-technical use:

- **LaunchAgent** — `register.py` installs `com.same-chat-handoffs.shared-memory-autosync` (hourly) and creates **`~/Documents/Shared Memory Inbox`**.
- **ChatGPT live** — after `chatgpt_live.py login` (dedicated Chromium profile; session in `chatgpt-session.json`), autosync pulls recently updated threads via ChatGPT’s web backend API (no official consumer history API exists).
- **ChatGPT ZIP fallback** — drop an export in the Inbox; autosync imports it.
- **STDIO kick** — only when using `--stdio`, connector startup also triggers a throttled autosync.

Manual / debug CLI (optional):

```sh
.venv/bin/python hosted/chatgpt_live.py login
.venv/bin/python hosted/chatgpt_live.py sync --force
.venv/bin/python hosted/autosync.py --once --force
.venv/bin/python hosted/ingest.py sync --dry-run
```

State: `~/.config/same-chat-handoffs/ingest-state.json`, log: `autosync.log` (mode 600). Counts only — never passage text or tokens.

Pinned `about:*` facts via `remember` still win in lexical ranking; near-duplicate chat chunks merge into them when similar.

## Browser

`/recall` — read-only token per search.

## Secure Universal Memory Sync (Instinct)

Contract: [`aws/docs/SYNC.md`](../aws/docs/SYNC.md). Instinct uses upload-only browser sync with **client-side AES-GCM + `sync-embed-v1`** (no Bedrock / no plaintext passages on `/v1/sync`). Scheduling: 5 minutes active / 15 overnight, 30-minute overlap, last confirmed upload only.

**Compatibility:** Current MCP users keep the same token URL and plaintext Titan recall/remember behavior. Sync does not replace or revoke existing clients; it is opt-in per workspace after pairing.

**Status:** live on `handoffs` after pairing with MCP bridge escrow. Instinct still uses the browser standing schedule (5 / 15 / 30-minute overlap); there is no auto-capture extension yet. The upload page redacts MCP URLs, Bearer tokens, pairing codes, workspace keys, and vault links before encrypt so chats that mention secrets can still sync.

**Residual risks (accepted, not bugs):**
- A stolen upload session can inject false ciphertext into that workspace until revocation/eviction.
- Embeddings leak approximate semantics without decrypt.
- With escrow, an MCP read token can `recall` decrypted Instinct text (same trust boundary as plaintext MCP notes).
- Compromised Instinct/browser before encrypt can exfiltrate plaintext; lost workspace key makes ciphertext unrecoverable.

## Abandoned

Handoffs inbox, Grok drain, SMS wake, phone `/message` as the shared-memory path.
