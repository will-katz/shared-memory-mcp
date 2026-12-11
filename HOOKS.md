# Return an existing Codex agent’s answer

When a local Codex turn uses this project’s `recall`, its final answer can appear as a `codex` reply in bridge task 4. In the other connected chat, use `handoff_result` without an ID to read the latest completed reply (including its source and request ID); pass that ID to read the same reply again. Reading a result does **not** arm a return. This is separate from `ask_codex`, which explicitly starts a fresh turn.

## Installed on this Mac

Standalone `.codex/hooks.json` files are installed in these two project roots:

- `~/Developer/same-chat-handoffs`
- `~/Documents/Codex/2026-12-10/new-chat`

Both point to the backend’s `.venv/bin/python` and `reply_hook.py` via absolute paths. Each names its own root. There is no global hook, `notify` change, watcher or background service. A different checkout or Mac needs its own correct paths and verified binding.

Open the relevant root as a **trusted project** in local Codex. In the CLI, open `/hooks`; in the desktop app use **Review hooks** or **Settings → Hooks**. Look for this project file’s `PostToolUse` and `Stop` commands. If either is marked for review, review and trust it to enable delivery. Hook definitions are installed, not pre-approved; installation did not read or modify trust settings. On the bundled CLI (`0.176.0-alpha.10`), hooks are enabled by default and project hooks are non-managed. If an already-open session doesn’t list the new project file, restart the local client and resume the same chat in that root. No restart is needed solely because the two handlers are already listed and active.

To turn returns off, disable both handlers for that project in `/hooks`, or remove that project’s `.codex/hooks.json` and reload the client. A process launched with `SAME_CHAT_HANDOFFS_DISABLE_REPLY_HOOK=1` also skips both handlers. No changes to the MCP registration are needed.

## Exactly what gets returned

1. `PostToolUse` matches only `^mcp__same_chat_handoffs__recall$`. Both the JSON matcher and the script check the exact canonical name. The call must return a successful `found` or `no_evidence` response with this connector’s expected payload. A failed MCP call, tool search, an outer `exec` script mentioning recall, a subagent call, or another tool’s result does not qualify.
2. The script checks the event’s resolved project directory and the `handoffs` state’s `peer-task.json` against the pinned `~/.instinct-bridge/tasks.db`, task 4. It records a private marker keyed by project state, project root, `session_id` and `turn_id`. The `0600` SQLite file stores only a hash, expiry and consumed flag—no raw IDs, prompts, tool arguments, excerpts, transcripts or answers.
3. `Stop` rechecks the directory and binding. Only an unexpired marker for that exact turn lets it select `last_assistant_message` and call `replies.publish(..., author="codex")`. It does not open a transcript, inspect user messages, call any MCP tool, start another agent or request that Codex continue. The intended copy of the exact answer is in the bound task journal. If Codex never emits `Stop` with a nonempty answer, nothing is recovered from history.

Markers expire 24 hours after arming and are pruned on subsequent eligible events. An immediate SQLite lock failure gets one bounded retry. A failed publish leaves the turn retryable on another matching `Stop` before expiry; the hook does not queue the answer or promise redelivery if no event arrives. Repeated recall in the window does not extend it or re-arm a consumed turn. Concurrent or replayed stops, including a crash after the journal write, reuse the same idempotent journal request ID. `replies.publish` enforces its 128 KiB limit; the hook never truncates an answer.

`Stop` is the available final-message signal, not a notification after all other hooks have finished. If another `Stop` hook independently asks Codex to continue, this hook cannot see that decision in advance; it publishes at most the first nonempty matching `Stop` for that turn.

The [Codex hook reference](https://developers.openai.com/codex/hooks/) describes project discovery, trust and event inputs. For the installed build, the [name sanitizer](https://github.com/openai/codex/blob/rust-v0.176.0-alpha.10/codex-rs/codex-mcp/src/mcp/mod.rs) converts the server name’s hyphens to underscores, and the [MCP handler](https://github.com/openai/codex/blob/rust-v0.176.0-alpha.10/codex-rs/core/src/tools/handlers/mcp.rs) emits the `mcp__…__…` name with the MCP result. [Code Mode](https://github.com/openai/codex/blob/rust-v0.176.0-alpha.10/codex-rs/core/src/tools/code_mode/mod.rs) dispatches the nested child through the same tool runtime. No JavaScript, textual alias or bare `recall` matcher is needed.

## Offline verification

Run `.venv/bin/python -B -m unittest -v test_reply_hook` from the backend. The tests use synthetic hook input and a temporary journal, including actual separate hook processes and retries after a simulated post-commit crash. They do not prove that a running Codex session has loaded/trusted the hooks, and do not send a live request.
