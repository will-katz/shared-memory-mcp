# Shared memory MCP — current plan

Updated December 11, 2026. **Product is a shared vector corpus** that any MCP client can `recall` against. Handoffs, SMS wake, and Instinct Messages bridging remain abandoned.

## Goal

- **`recall`** — embed the query and search via RRF (dense + lexical ranks, k=60; no cross-encoder)
- **`remember` / ingest** — store passages; **semantic near-dupe merge** (cosine ≥ 0.88 by default) keeps one row and attaches multiple sources
- **Ingest** — automatic: connector kick + hourly LaunchAgent; ChatGPT continuous sync after one `chatgpt_live.py login` (web backend session); ZIP Inbox as fallback

## Verified

- Hosted Worker memory API + Cursor/Codex STDIO connector + ChatGPT path-token `/mcp/<token>` plugin
- Compact Float32 embeddings in D1; `sources_json` multi-provenance on merge
- Tools: `recall`, `remember` (+ `save_decision` alias)

## Size guards

- Default ingest: last **90 days**, `--max-chunks 5000` (override with `--i-know`)
- **Evict** stale non-`about:*` rows (>90d and/or over 5k soft cap); hourly Worker cron + autosync
- Vectorize index `shared-memory` bound as `MEMORY_INDEX`; D1 dual-write + capped brute-force fallback (400) if ANN is cold

## Not in scope

- Peer handoffs, inboxes, `ask_codex`, specialist routing
- SMS / TFN / IBWAKE
- Live browser capture of AI sites
- LLM rewrite/summarize layer (merge keeps richer raw text only)

## Ops

```sh
# Deploy Worker + apply schema migrations when memory.mjs / SQL changes
npx wrangler d1 execute instinct-bridge --remote --file=hosted/memory_sources.sql
npx wrangler deploy

# Autosync is installed by register.py (LaunchAgent + Inbox).
# Optional manual: .venv/bin/python hosted/autosync.py --once --force
```

