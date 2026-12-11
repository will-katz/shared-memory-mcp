"""Validate or submit a US toll-free SMS registration for IBWAKE (no SMS send)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REQUIRED_PATHS = [
    "companyInfo.companyName",
    "companyInfo.businessType",
    "companyInfo.website",
    "companyInfo.address1",
    "companyInfo.city",
    "companyInfo.state",
    "companyInfo.zipCode",
    "companyInfo.isoCountryCode",
    "contactInfo.firstName",
    "contactInfo.lastName",
    "contactInfo.supportEmail",
    "contactInfo.supportPhoneNumber",
    "messagingUseCase.monthlyMessageVolume",
    "messagingUseCase.useCaseCategory",
    "messagingUseCase.useCaseDetails",
    "messagingUseCase.privacyPolicyUrl",
    "messagingUseCase.termsAndConditionsUrl",
    "messagingUseCase.optInType",
    "messagingUseCase.optInDescription",
    "messageSamples.messageSample1",
]


def dig(data: dict, path: str):
    cur = data
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def validate(cfg: dict) -> list[str]:
    errors = []
    for path in REQUIRED_PATHS:
        value = dig(cfg, path)
        if value is None or value == "" or value == "REPLACE" or (
            isinstance(value, str) and value.startswith("https://REPLACE")
        ) or (isinstance(value, str) and "REPLACE" in value):
            errors.append(f"missing/placeholder: {path}")
    image = cfg.get("optInImagePath")
    if not image or image.startswith("/absolute/path"):
        errors.append("missing/placeholder: optInImagePath (PNG/JPEG/PDF ≤500KB)")
    elif not Path(image).expanduser().is_file():
        errors.append(f"optInImagePath not found: {image}")
    return errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Create registration + request TFN via boto3 (starts ~$2/mo billing). Default validates only.",
    )
    args = parser.parse_args(argv)
    cfg = json.loads(args.config.expanduser().read_text())
    errors = validate(cfg)
    if errors:
        print("Validation failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        print(
            "\nCopy hosted/wake/tfn_registration.example.json to a private file, "
            "fill real company/opt-in values, then re-run. Do not commit secrets.",
            file=sys.stderr,
        )
        return 1
    if not args.submit:
        print(json.dumps({"ok": True, "mode": "validate-only", "region": cfg.get("region")}, indent=2))
        print("Ready to submit. Re-run with --submit to create TFN registration (bills monthly).", file=sys.stderr)
        return 0

    # Live AWS mutations only with --submit after validation passes.
    import boto3

    region = cfg.get("region", "us-east-1")
    client = boto3.client("pinpoint-sms-voice-v2", region_name=region)
    created = client.create_registration(
        RegistrationType=cfg.get("registration_type", "US_TOLL_FREE_REGISTRATION"),
        Tags=cfg.get("tags") or [],
    )
    reg_id = created["RegistrationId"]
    print(json.dumps({"registration_id": reg_id, "status": "created_pending_fields"}, indent=2))
    print(
        "Registration shell created. Fill fields / attach opt-in image in AWS console "
        f"or extend this script, then SubmitRegistrationVersion. id={reg_id}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
