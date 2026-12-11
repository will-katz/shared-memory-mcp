# SCRAPPED

**Status: abandoned 2026-12-11.** US TFN `+18442402660` released, registration deleted, budget `same-chat-handoffs-max-3usd` deleted. Do not request a new number or enable SMS sends.

# Instinct SMS wake channel (research)

Cloud-originated wake SMS to Instinct’s US number. No local Mac, no Messages app, no inbox access. **This phase scaffolds only — do not send live texts until registration is complete and `SMS_SEND_ENABLED=true` is set explicitly.**

## SES vs SNS

- **SES** sends email only. It is not an SMS path.
- **SNS Publish** (backed by AWS End User Messaging SMS) can send SMS from the cloud (CLI, Lambda, or a Worker that calls AWS). Destination is an E.164 number you configure as a secret.

## US sender identity

The United States **does not support alphanumeric Sender IDs**. The recipient sees a real origination number:

- **Toll-free (TFN)** — chosen for this prototype (~$2/mo; registration often up to ~15 business days)
- **10DLC** — more registration cost/time; better for higher volume
- **Short code** — expensive; ignore for this test

Unregistered “VoIP” numbers fail US A2P filtering. Without a completed TFN/10DLC, SNS typically errors with “no origination identity available.”

## Signed payload

See `wake_payload.py`. Body shape:

```
IBWAKE v1 <unix_ts> <hmac12>
Open https://instinct-bridge.william-katz.workers.dev/recall
Ask: <≤40 char query hint>
```

`hmac12` = first 12 hex chars of  
`HMAC-SHA256(WAKE_SECRET, "v1|" + ts + "|" + DEST_E164 + "|" + query_hint)`.

Never put the `/recall` read-only token in the SMS. Instinct is told once (in chat) to treat only valid `IBWAKE v1` messages within a ±5 minute window as authentic.

## Cost cap (≤ $3 / month)

Enforced stack for this project:

| Control | Value |
|---------|-------|
| TFN monthly lease | **$2.00** (`+18442402660`, us-east-1) |
| SNS `MonthlySpendLimit` (message fees) | **$1** (account max without Support raise) |
| AWS Budget `same-chat-handoffs-max-3usd` | Alert at **80% of $3** to `william.katz@me.com` |
| `SMS_SEND_ENABLED` | default **false** until registration + go-ahead |

Do **not** request a second phone number or raise the SNS spend limit.

## Env secrets (not in git)

| Variable | Purpose |
|----------|---------|
| `WAKE_SECRET` | HMAC key |
| `INSTINCT_E164` | Instinct account phone only (`+1…`) |
| `SNS_ORIGINATION_NUMBER` | Approved TFN/10DLC in E.164 |
| `AWS_REGION` | Region that owns the origination number |
| `SMS_SEND_ENABLED` | Must be exactly `true` to Publish; default off |
| `MAX_MONTHLY_BUDGET_USD` | Soft guard; must be ≤ 3 |

## Blockers before a live test

1. TFN (or 10DLC) registration **Complete** in the chosen region  
2. IAM permission for `sns:Publish` (or End User Messaging SMS send)  
3. Honest TFN use-case / consent wording for a single consented Instinct line  
4. Carrier filtering risk (URLs + automation tone) — keep volume to one test  
5. **Delivery ≠ action** — success is Instinct opening `/recall`, searching, and citing a source  
6. Destination must be Instinct’s number only; never read local Messages  

## First live test checklist

1. Approved toll-free (or 10DLC) in `AWS_REGION`  
2. Secrets set; dry-run shows body + `****last4` only  
3. Instinct pre-briefed on `IBWAKE` recognition and recall steps  
4. Explicit human approval → `SMS_SEND_ENABLED=true` for **one** send  
5. Record separately: SMS left AWS vs Instinct performed recall  

## Scaffold commands

```sh
# Dry-run only (default): prints body, never calls SNS
python hosted/wake/wake_publish.py --query "Atlas Room guest count"

# Live send requires SMS_SEND_ENABLED=true AND --i-understand-live-sms
# Do not run until TFN is approved and William explicitly authorizes a send.
```
