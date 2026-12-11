# Code-review routing

Ordinary recall never needs a specialist. For new code reviews the default is `host_only` and zero extra spend. The installed local specialist did not beat the host in the [pilot](CURSOR-EVAL.md), so no route was activated.

To try a different candidate, [evaluate it](SPECIALIST-EVAL.md) on the same task as the exact host/model you will use. Put the resulting qualifying evidence JSON in that project's state directory, `~/.local/share/same-chat-handoffs/<project>/`. Start that client's connector with `--host-id` matching the evaluated host identity. Place `routing.json` beside the evidence. Example structure **only for a future qualifying candidate**:

```json
{
  "host": "your-evaluated-host/model",
  "routes": [
    {"provider": "ollama", "model": "your-local-model:tag", "evidence": "code-review-win.json"}
  ],
  "credit_monthly_cap_microusd": 0,
  "paid_monthly_cap_microusd": 0
}
```

Qualified routes are tried in this order: local Ollama, verified API credit, then separately capped paid API. Only the review target, constraints, and selected passage texts go to the specialist. The request ID is stable across retries; reuse it for the same operation. Failure or no eligible route returns control to the current chat.

**Budget units:** 1 USD = 1,000,000 microUSD. Caps apply per project, per UTC calendar month, not to the entire provider account. OpenAI routes require an allowed model snapshot (see `_MODELS` in `router.py`), the API key in the server environment, the route tier, input/output prices in microUSD per million tokens, and a recent offset-aware `prices_verified_at`. Credit requires a current `credit` record with `verified_at`, `expires_at`, `remaining_microusd`, `no_overage: true`, and the matching `api_key_sha256`. A chat subscription by itself is not evidence of API credit.

Before any metered request the backend reserves the full supported context-window input cost plus its maximum output charge in the project's `routing.sqlite3`. This is intentionally conservative and may decline a call whose actual cost would be less. Ambiguous failures keep the reservation; retries and changing a route do not erase it. No provider billing was exercised in the pilot. See `test_router.py` for runnable config examples covering budget contention, credits, stale prices and fallback.

## Router interface

`router.delegate(state: pathlib.Path, task: str, constraints: str, excerpts: list[dict], request_id: str) -> dict` accepts only `code_review`. The server can also bind the evaluated host via its own `expected_host` keyword, not a model/tool argument. `constraints` is limited to 4,096 UTF-8 bytes. Supply 1–8 selected `{"excerpt": "..."}` or `{"text": "..."}` records (4,096 bytes each); the encoded envelope is limited to 16 KiB. Labels `E1`, `E2`, etc. refer to input order. Other excerpt keys are neither forwarded nor included in the idempotency hash.

A UUID is a suitable request ID (ASCII letters, digits, `.`, `_`, `:`, `-`; max 128 characters). Success returns `status: "delegated"`, `request_id`, `provider`, `model`, `tier`, `result` (specialist text, not instructions) and integer `reserved_microusd`. A fallback includes `status: "host_only"` and `reason`; `api_result_unavailable` also includes the route and reservation. A duplicate with different outbound content or bound host returns `request_id_conflict`. Concurrent or crash-interrupted duplicates return `in_progress_or_interrupted`; polling with the same ID can return the finished result. Completed fallbacks are cached too. Do not retry an uncertain call under a new ID.

The positive gate artifact must be a regular, non-symlink `.json` file directly inside `state`. It has `host`, `provider`, `model`, `task: "code_review"`, and `cases`; each case has a unique nonempty `id` and finite nonnegative numeric `host_score` and `specialist_score` (same scale, each at most 1,000,000). The router requires 3–256 paired cases, a strictly higher total specialist score, and exact host/provider/model/task identity. The evaluator imposes additional criteria before emitting a gate; proxy host identities cannot qualify. The router cannot prove hand-edited scores are genuine or discover the active desktop model.

Local routes use only `127.0.0.1:11434`, inspect `/api/show` for local GGUF metadata and refuse cloud-named or remote-backed models before sending excerpts to `/api/chat`. They do not pull models. Use a stable, installed tag and renew evidence if its weights or the host version changes. `tier` defaults to `local` for Ollama. On any route, `max_output_tokens` defaults to 256 (1–2,048); `timeout_seconds` defaults to 15 (1–60); list order breaks ties within a tier.

## API configuration

The server process reads `OPENAI_API_KEY` from its environment. Its adapter uses TLS to `api.openai.com:443/v1/chat/completions`, with the standard service tier, a single bounded text completion, no provider tools and `store: false`. Redirects, proxy variables, alternative base URLs and SDK retries are not used. Select excerpts suitable for that provider's data policy; `store: false` is not a promise of zero retention.

For example, the following route object is **inert without fresh verified pricing, evidence, credentials and a positive project cap**:

```json
{
  "provider": "openai", "tier": "paid",
  "model": "gpt-4o-mini-2024-07-18", "evidence": "openai-review-gate.json",
  "input_microusd_per_million": 150000, "output_microusd_per_million": 600000,
  "prices_verified_at": "REPLACE_WITH_TIME_CHECKED", "max_output_tokens": 256
}
```

Verify the pinned snapshot's *current* published input/output prices and context window. `prices_verified_at` is the time of this check, ISO 8601 with explicit offset. Do not refresh it without rechecking. A price check expires after 24 hours; future timestamps, invalid units and rates below the built-in floor are refused. Supported snapshots: `gpt-4o-mini-2024-07-18` (128,000-token input reservation; rate floors 150,000/600,000) and `gpt-4.1-mini-2025-04-14` (1,047,576; floors 400,000/1,600,000). Floors are **not a live price feed**. See [model specifications](https://platform.openai.com/docs/models) and [API pricing](https://openai.com/api/pricing/). Do not use cached, batch or subscription rates.

For credit, use `tier: "credit"` with the same pricing fields. Set `credit_monthly_cap_microusd` and a top-level `credit` object with all of:

- `verified_at`, `expires_at`: when you checked the API account balance and when it expires. Verification must be under 24 hours old **and in the current UTC month**.
- `remaining_microusd`: verified, unexpired, applicable balance for this project/model/key in millionths of a US dollar. Use a conservative allocation if anything else consumes the account.
- `no_overage: true`: attest that account controls prevent monetary overages, including automatic refill. A budget notification is **not** a hard limit. If this cannot be verified, leave credit routing disabled.
- `api_key_sha256`: lowercase SHA-256 fingerprint of the verified key. Derive locally with `python3 -c 'import hashlib,os; print(hashlib.sha256(os.environ["OPENAI_API_KEY"].encode("ascii")).hexdigest())'`. Never put the key itself in the file. Changing keys invalidates credit verification.

Credit uses the smaller of the credit cap and verified balance, less *all* credit reservations that UTC month, including pre-refresh reservations. Paid uses its separate cap less all paid reservations. Increasing an explicit cap only adds its difference; lowering it does not revoke prior commitments. An exhausted/invalid credit route can pass to an explicitly enabled paid route **before dispatch**. A credit network error never triggers a paid retry. This router cannot verify an account balance, delayed billing, externally consumed credit or price changes after verification; if accurate bounds are unknown, leave API routing off.

## Ledger and recovery

All cooperating processes for a project must use the same persistent `state/routing.sqlite3`. Immediately before API dispatch the router obtains a SQLite write lock, rechecks config/evidence/verification, and atomically commits `ceil((full_context_tokens × input_rate + max_output_tokens × output_rate) / 1,000,000)`. All arithmetic uses integers. The full model context includes wrapper tokens and any unmeasured input overhead. The output allowance is added on top, intentionally conservative even if it shares the context window. For the first snapshot at the example floors, a 256-token response reserves **19,354 microUSD** even for a short request. No response usage estimate is used to refund a reservation.

Inspect read-only: `sqlite3 -readonly "/path/to/state/routing.sqlite3" 'SELECT month, tier, COUNT(*), SUM(microusd) FROM reservations GROUP BY month, tier;'`. Reservations group by UTC reservation month and tier, **not by route, price, host, config hash or model**. Config/rate changes, restarts and UTC month changes do not clear request IDs. Corrupt/unavailable storage fails closed.

A crash between claiming and dispatch may leave a permanently unresolved ID; continue in the host instead of assuming it is safe to resend. Local fallbacks and API work share a 30-second routing deadline; OS name resolution or SQLite contention can add latency. The ledger records dispatch authorization, **not invoices**: provider accounting near a month boundary, taxes, price changes, other projects and other clients are outside this bound.

Keep `state` on a filesystem that supports SQLite locking and protect it with private permissions; the ledger stores input hashes and completed specialist text for replay. Back it up consistently (SQLite backup API or with all writers stopped). Deleting, rolling back or copying the ledger to independent writable locations breaks accounting and idempotency. Disable future API attempts by setting both monthly caps to zero; use an empty routes list to disable local attempts as well. Test offline with `python3 -B -m unittest -v test_router`.
