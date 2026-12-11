"""Dry-run or gated SNS Publish for Instinct IBWAKE SMS. Default never sends."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wake_payload import build_body, fingerprint_e164, require_e164, verify_body  # noqa: E402


def send_enabled() -> bool:
    return os.environ.get("SMS_SEND_ENABLED", "").strip() == "true"


def load_required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable {name}.")
    return value


def budget_guards() -> dict:
    """Soft caps aligned to ≤$3/mo: ~$2 TFN lease + ≤$1 SNS SMS spend."""
    max_budget = float(os.environ.get("MAX_MONTHLY_BUDGET_USD", "3") or "3")
    if max_budget > 3:
        raise RuntimeError("MAX_MONTHLY_BUDGET_USD cannot exceed 3.")
    max_sends = int(os.environ.get("MAX_SMS_SENDS_PER_MONTH", "20") or "20")
    if max_sends > 20:
        raise RuntimeError("MAX_SMS_SENDS_PER_MONTH capped at 20 under the $3 budget.")
    return {"max_monthly_budget_usd": max_budget, "max_sms_sends_per_month": max_sends}


def dry_run(query: str) -> dict:
    secret = load_required("WAKE_SECRET")
    dest = require_e164(load_required("INSTINCT_E164"))
    body = build_body(secret, dest, query)
    verify_body(secret, dest, body)  # self-check before any network
    guards = budget_guards()
    return {
        "mode": "dry-run",
        "destination_fingerprint": fingerprint_e164(dest),
        "body": body,
        "body_chars": len(body),
        "sms_send_enabled": False,
        "sns_called": False,
        **guards,
        "origination_fingerprint": fingerprint_e164(
            os.environ["SNS_ORIGINATION_NUMBER"]
        ) if os.environ.get("SNS_ORIGINATION_NUMBER", "").strip() else None,
    }


def live_publish(query: str) -> dict:
    if not send_enabled():
        raise RuntimeError(
            "Refusing SNS Publish: set SMS_SEND_ENABLED=true only after TFN approval "
            "and explicit authorization for one send."
        )
    guards = budget_guards()
    secret = load_required("WAKE_SECRET")
    dest = require_e164(load_required("INSTINCT_E164"))
    origination = require_e164(load_required("SNS_ORIGINATION_NUMBER"))
    region = load_required("AWS_REGION")
    body = build_body(secret, dest, query)
    verify_body(secret, dest, body)

    # Import boto3 only on the live path so dry-run needs no AWS SDK.
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError("boto3 is required for live SNS Publish.") from exc

    client = boto3.client("sns", region_name=region)
    response = client.publish(
        PhoneNumber=dest,
        Message=body,
        MessageAttributes={
            "AWS.MM.SMS.OriginationNumber": {
                "DataType": "String",
                "StringValue": origination,
            },
            "AWS.SNS.SMS.SMSType": {
                "DataType": "String",
                "StringValue": "Transactional",
            },
        },
    )
    return {
        "mode": "live",
        "destination_fingerprint": fingerprint_e164(dest),
        "origination_fingerprint": fingerprint_e164(origination),
        "message_id": response.get("MessageId"),
        "body_chars": len(body),
        "sns_called": True,
        **guards,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True, help="Short recall hint (≤40 chars)")
    parser.add_argument(
        "--i-understand-live-sms",
        action="store_true",
        help="Required together with SMS_SEND_ENABLED=true to call SNS Publish",
    )
    args = parser.parse_args(argv)

    try:
        if args.i_understand_live_sms:
            result = live_publish(args.query)
            print(json.dumps(result, indent=2))
        else:
            result = dry_run(args.query)
            print(json.dumps(result, indent=2))
            print(
                "\nNo SNS call made. Live send requires SMS_SEND_ENABLED=true "
                "and --i-understand-live-sms.",
                file=sys.stderr,
            )
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
