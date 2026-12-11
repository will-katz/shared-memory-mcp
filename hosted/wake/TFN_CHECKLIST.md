# SCRAPPED

**Status: abandoned 2026-12-11.** US TFN `+18442402660` released, registration deleted, budget `same-chat-handoffs-max-3usd` deleted. Do not request a new number or enable SMS sends.

# AWS toll-free registration checklist (live SMS still gated)

Wake secrets live in `~/.config/same-chat-handoffs/wake.env` with `SMS_SEND_ENABLED=false`.
**Do not send** until this checklist is done and William explicitly authorizes one send.

## Provisioned (cost-capped)

- TFN: `+18442402660` (PENDING registration) — **$2.00/mo** lease
- Registration id: `registration-5b5e8810811b4df7b03b8d723b5b8a68` (CREATED, needs form fields)
- SNS SMS monthly spend limit: **$1**
- AWS Budget: `same-chat-handoffs-max-3usd` ($3, email at 80%)

## Blockers right now

1. Complete/submit the TFN registration form (company, privacy/terms URLs, opt-in mockup).
2. `INSTINCT_E164` not set (Instinct account number only — never commit it).
3. Number Status must become ACTIVE before any live send.

## Register a US toll-free number

1. Re-auth: `aws login` (or Console sign-in for account `a723fe274c1f6db52293116baea6e364`).
2. Open **AWS End User Messaging SMS** → Phone numbers → Request → **Toll-free**, region **us-east-1**.
3. Complete TFN registration (use case: transactional wake SMS to a single consented Instinct line you control; include sample `IBWAKE` body from dry-run).
4. Wait until status is **Complete** (often up to ~15 business days).
5. Put the approved number in `wake.env` as `SNS_ORIGINATION_NUMBER=+18…`.
6. Set `INSTINCT_E164=+1…` (Instinct’s number only).
7. Dry-run:  
   `set -a; source ~/.config/same-chat-handoffs/wake.env; set +a`  
   `python hosted/wake/wake_publish.py --query "Atlas Room guests"`
8. Live (only with explicit approval):  
   `SMS_SEND_ENABLED=true python hosted/wake/wake_publish.py --query "…" --i-understand-live-sms`

## Success criteria for the experiment

- SMS delivered from the TFN to Instinct’s number  
- Instinct opens `/recall`, searches, cites a real source  
Record those two outcomes separately.

## Registration helper

1. Copy `tfn_registration.example.json` to a private path (e.g. `~/.config/same-chat-handoffs/tfn.json`).
2. Fill company, contact, privacy/terms URLs, and an opt-in mockup image path.
3. Validate: `python hosted/wake/tfn_register.py --config ~/.config/same-chat-handoffs/tfn.json`
4. Submit only when ready (starts TFN monthly billing): add `--submit`
5. Finish field attachment + SubmitRegistrationVersion in console if the script only creates the shell.

Required AWS fields include companyInfo.*, contactInfo.*, messagingUseCase.* (privacy/terms/opt-in image), and messageSamples.messageSample1.
