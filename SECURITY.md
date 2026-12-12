# Security

## Do not commit
- Live `SHARED_MEMORY_TOKEN` values or `/mcp/<token>` URLs
- Signup invite codes
- AWS account secrets, `.env` files, `cdk.out/` (may embed generated secrets)
- ChatGPT session cookies / browser profiles under `~/.config/same-chat-handoffs/`
- Workspace data keys (`sm_sync_workspace_key_b64`) or sync upload session tokens
- Instinct pairing codes

## Secure Universal Memory Sync
- Contract and residual limits: [`aws/docs/SYNC.md`](aws/docs/SYNC.md)
- Sync path: browser AES-256-GCM + `sync-embed-v1`; **no Bedrock** on `/v1/sync` ingest
- At-rest sync rows are ciphertext + embeddings + key fingerprint; workspace key is **escrowed** for MCP bridge recall
- Authorized MCP `recall` decrypts Instinct rows server-side when escrow is present (same token trust as plaintext notes)
- Optional client-side decrypt helper: [`aws/lambda/memory/mcp-decrypt.mjs`](aws/lambda/memory/mcp-decrypt.mjs) (for ciphertext-only responses without escrow)

## Before push
```sh
./scripts/secret-scan.sh
```

## Reporting
If you find a credential in this repository’s history, open an issue privately or email the maintainer and rotate the credential immediately.
