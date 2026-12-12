# Shared memory on AWS (Lambda + Aurora)

Private Aurora PostgreSQL (pgvector) + API Gateway HTTP API + Lambda + Bedrock embeddings.

## Stack

- **API:** API Gateway HTTP → Lambda (`save` / `search` / `evict` + `/mcp/<token>` + Secure Sync)
- **DB:** Aurora PostgreSQL Serverless v2, encrypted, private subnets, **RDS Data API** (no public SQL)
- **Vectors:** `pgvector` HNSW, Titan Text Embeddings V2 (1024-d) for plaintext MCP notes; **`sync-embed-v1`** for encrypted sync rows (no Bedrock on `/v1/sync`)
- **Retrieval:** dense ANN + lexical → RRF (k=60); sync hits return ciphertext for local decrypt
- **Eviction:** hourly EventBridge → Lambda (`about:*` pins kept)
- **Secure sync:** contract + gates in [`docs/SYNC.md`](docs/SYNC.md); pages `/sync/pair`, `/sync/upload`; tests `cd lambda/memory && npm test`

## After deploy

Stack outputs include `ApiOrigin`, `InstallPage`, `SignupInviteSecretArn`, and `MemoryTokenSecretArn`.

Client env: `~/.config/same-chat-handoffs/shared-memory.env` (`SHARED_MEMORY_URL` + `SHARED_MEMORY_TOKEN`, mode 600).

### Share with others (isolated)

- **Never** share your `/mcp/<token>` URL — that is *your* memory.
- Share **`/install?invite=…`** instead. Each signup mints a **new empty workspace** + private MCP URL.
- Invite code: Secrets Manager (`SignupInviteSecretArn`). Helper: `aws/scripts/share-invite.sh`.
- End-user PDF: [`docs/Shared-Memory-Install.pdf`](docs/Shared-Memory-Install.pdf).

## Deploy

```bash
# AWS credentials (CLI 2.32+)
aws login
aws sts get-caller-identity

cd aws/infra
npm install
# Prefer existing SHARED_MEMORY_TOKEN so cutover only flips URL:
set -a && . ~/.config/same-chat-handoffs/shared-memory.env && set +a
npx cdk bootstrap   # once per account/region
npm run deploy      # bundles Lambda (esbuild CJS) then cdk deploy

# Outputs: ApiOrigin, MemoryTokenSecretArn
ORIGIN=$(aws cloudformation describe-stacks --stack-name SharedMemoryStack \
  --query "Stacks[0].Outputs[?OutputKey=='ApiOrigin'].OutputValue" --output text)

# Local client env (chmod 600) — keep existing TOKEN when present
mkdir -p ~/.config/same-chat-handoffs
# see aws/scripts/cutover.sh
```

Re-register MCP clients:

```bash
cd ../..
.venv/bin/python hosted/register.py cursor --env-file ~/.config/same-chat-handoffs/shared-memory.env
.venv/bin/python hosted/register.py codex --env-file ~/.config/same-chat-handoffs/shared-memory.env
```

ChatGPT plugin URL: `$ORIGIN/mcp/$TOKEN` (No authentication).

## Migrate from Cloudflare D1

```bash
cd hosted
npx wrangler d1 execute instinct-bridge --remote --json \
  --command "SELECT workspace,id,source,text,sources_json,created_at FROM memories" \
  > /tmp/d1-memories.json

cd ..
python3 aws/migrate/migrate.py --d1-json /tmp/d1-memories.json --url "$ORIGIN" --token "$TOKEN"
```

## Smoke

```bash
curl -sS -X POST "$ORIGIN/v1/memory/search" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"query":"phlange","limit":3}'
```
