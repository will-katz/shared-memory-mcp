# Shared memory onboarding

## What you get

MCP server **`shared-memory`** (same tools everywhere):

- `recall(query)` — search shared facts
- `remember(text, source)` — save one approved fact

**One universal endpoint** (remote MCP / Streamable HTTP):

`https://<api-origin>/mcp/<SHARED_MEMORY_TOKEN>`

Use that URL in Cursor, Codex, ChatGPT plugins, Claude, Grok, or any host that supports remote MCP. Auth is the path token (ChatGPT: **No authentication**).

**Automatic brain dump (Mac-side, independent of MCP transport):**

- Hourly LaunchAgent syncs local chats + ChatGPT web history (after a one-time browser login).
- Drop export ZIPs in **Documents → Shared Memory Inbox** as a fallback.

## One-time setup

```sh
# ~/.config/same-chat-handoffs/shared-memory.env  (chmod 600)
# SHARED_MEMORY_URL=https://<api-id>.execute-api.<region>.amazonaws.com
# SHARED_MEMORY_TOKEN=<64 hex>

cd ~/Developer/same-chat-handoffs
.venv/bin/python hosted/register.py cursor --env-file ~/.config/same-chat-handoffs/shared-memory.env
.venv/bin/python hosted/register.py codex --env-file ~/.config/same-chat-handoffs/shared-memory.env

# One browser window: sign in to chatgpt.com, then close when it says you’re done
.venv/bin/python hosted/chatgpt_live.py login
```

`register` writes the remote MCP URL into each client and installs the LaunchAgent. Reload MCP once. Do **not** set `SHARED_HANDOFF_TOKEN`.

Other hosts: paste the same `/mcp/<token>` URL from `~/.config/same-chat-handoffs/chatgpt-plugin-url.txt`.

**Sharing with friends (their own memory, not yours):** send the install invite link (never your `/mcp/<token>`). They open it, click **Create my memory**, and paste their new URL into ChatGPT/Cursor/Claude. Isolation is per workspace — tokens cannot see each other’s rows.

```sh
# Print the link to share (invite ≠ access to your memory)
aws secretsmanager get-secret-value \
  --secret-id "$(aws cloudformation describe-stacks --stack-name SharedMemoryStack \
    --query "Stacks[0].Outputs[?OutputKey=='SignupInviteSecretArn'].OutputValue" --output text)" \
  --query SecretString --output text \
| python3 -c 'import sys,json,os; inv=json.load(sys.stdin)["invite"]; print(os.environ["SHARED_MEMORY_URL"].rstrip("/")+"/install?invite="+inv)'
```


If a host cannot do remote MCP: `register.py … --stdio` (local adapter). Prefer remote.

If the ChatGPT session expires months later, run `chatgpt_live.py login` again.

## New tokens

```sh
python hosted/provision.py --workspace handoffs --agent cursor --write
# apply printed SQL with wrangler d1 execute …
```

## Browser

`/recall` — read-only token form for human/Instinct browser search.

## Abandoned

Handoffs, SMS wake, Instinct push. See root [README](../README.md).
