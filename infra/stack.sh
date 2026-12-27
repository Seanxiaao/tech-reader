#!/bin/bash
# Preview or change AWS resources:
#   infra/stack.sh diff | deploy             the server; normally GitHub Actions does this
#   infra/stack.sh diff | deploy account     who may deploy, and the budget; once, from the Mac
. "$(dirname "$0")/common.sh"
case "${2:-}" in
  "") stack=TechReader ;;
  account) stack=TechReaderAccount; [ -n "${BUDGET_EMAIL:-}" ] || { echo "Set BUDGET_EMAIL in infra/.env" >&2; exit 1; } ;;
  *) echo "unknown stack: $2" >&2; exit 1 ;;
esac
options=()
case "${1:-}" in
  diff) options+=(--method=template) ;; # the default creates a change set in AWS; a preview must not
  deploy)
    # In CI the approval has already been given, on the "production" environment.
    if [ -n "${CI:-}" ]; then options+=(--require-approval never); else options+=(--require-approval any-change); fi
    # Create the server with a role that can do little else, whoever deploys.
    [ $stack = TechReaderAccount ] || options+=(--role-arn "arn:aws:iam::$(aws sts get-caller-identity --query Account --output text):role/tech-reader-cloudformation") ;;
  *) echo "usage: infra/stack.sh diff | deploy [account]" >&2; exit 1 ;;
esac
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
cdk=(npx --yes aws-cdk@2.1152.0 "$1" "$stack" "${options[@]}")
if [ -n "${CI:-}" ]; then "${cdk[@]}" 2>&1 | redact; else "${cdk[@]}"; fi
