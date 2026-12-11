#!/usr/bin/env bash
# Print the non-technical install link to share (creates OTHER people's private memories).
set -euo pipefail
ORIGIN="${SHARED_MEMORY_URL:?Set SHARED_MEMORY_URL to your API Gateway origin}"
ORIGIN="${ORIGIN%/}"
ARN=$(aws cloudformation describe-stacks --stack-name SharedMemoryStack \
  --query "Stacks[0].Outputs[?OutputKey=='SignupInviteSecretArn'].OutputValue" --output text)
INVITE=$(aws secretsmanager get-secret-value --secret-id "$ARN" --query SecretString --output text \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["invite"])')
echo "${ORIGIN}/install?invite=${INVITE}"
echo "(This invite creates a NEW private workspace. It does not grant access to your memory.)" >&2
