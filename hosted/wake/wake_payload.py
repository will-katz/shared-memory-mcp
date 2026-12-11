"""Build and verify signed IBWAKE SMS bodies for Instinct cloud wakes."""
from __future__ import annotations

import hashlib
import hmac
import re
import time

RECALL_URL = "https://instinct-bridge.william-katz.workers.dev/recall"
MAX_HINT = 40
HMAC_HEX_LEN = 12
SKEW_SECONDS = 300  # ±5 minutes
E164 = re.compile(r"^\+[1-9]\d{7,14}$")
HINT_SAFE = re.compile(r"^[\w .,'?:/-]{1,40}$")


def require_e164(number: str) -> str:
    number = number.strip()
    if not E164.fullmatch(number):
        raise ValueError("INSTINCT_E164 must be E.164 (e.g. +15551234567).")
    return number


def normalize_hint(query_hint: str) -> str:
    hint = " ".join(query_hint.strip().split())
    if not hint or len(hint) > MAX_HINT:
        raise ValueError(f"Query hint must be 1–{MAX_HINT} characters.")
    if not HINT_SAFE.fullmatch(hint):
        raise ValueError("Query hint has unsupported characters.")
    return hint


def signing_string(ts: int, dest_e164: str, query_hint: str) -> str:
    return f"v1|{ts}|{dest_e164}|{query_hint}"


def hmac12(secret: str, ts: int, dest_e164: str, query_hint: str) -> str:
    if not secret or len(secret) < 16:
        raise ValueError("WAKE_SECRET must be at least 16 characters.")
    digest = hmac.new(
        secret.encode("utf-8"),
        signing_string(ts, dest_e164, query_hint).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:HMAC_HEX_LEN]


def build_body(secret: str, dest_e164: str, query_hint: str, *, ts: int | None = None) -> str:
    dest = require_e164(dest_e164)
    hint = normalize_hint(query_hint)
    when = int(time.time()) if ts is None else int(ts)
    if when < 1:
        raise ValueError("Timestamp must be a positive unix time.")
    code = hmac12(secret, when, dest, hint)
    return (
        f"IBWAKE v1 {when} {code}\n"
        f"Open {RECALL_URL}\n"
        f"Ask: {hint}"
    )


_BODY = re.compile(
    r"^IBWAKE v1 (?P<ts>[1-9]\d{8,11}) (?P<code>[a-f0-9]{12})\n"
    r"Open " + re.escape(RECALL_URL) + r"\n"
    r"Ask: (?P<hint>.{1,40})$"
)


def verify_body(
    secret: str,
    dest_e164: str,
    body: str,
    *,
    now: int | None = None,
    skew_seconds: int = SKEW_SECONDS,
) -> dict:
    """Return parsed fields if the body is authentic for dest_e164; else raise ValueError."""
    dest = require_e164(dest_e164)
    match = _BODY.fullmatch(body.rstrip("\n"))
    if not match:
        raise ValueError("Body is not a well-formed IBWAKE v1 message.")
    ts = int(match.group("ts"))
    hint = normalize_hint(match.group("hint"))
    expected = hmac12(secret, ts, dest, hint)
    if not hmac.compare_digest(expected, match.group("code")):
        raise ValueError("IBWAKE HMAC mismatch.")
    current = int(time.time()) if now is None else int(now)
    if abs(current - ts) > skew_seconds:
        raise ValueError("IBWAKE timestamp outside allowed window.")
    return {"ts": ts, "hint": hint, "hmac12": expected, "dest": dest}


def fingerprint_e164(number: str) -> str:
    dest = require_e164(number)
    return "****" + dest[-4:]
