#!/bin/bash
# Create or change the AWS resources:  infra/stack.sh diff | deploy
. "$(dirname "$0")/common.sh"
case "${1:-}" in diff|deploy) ;; *) echo "usage: infra/stack.sh diff | deploy" >&2; exit 1 ;; esac
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
npx --yes aws-cdk@2 "$1" TechReader --require-approval any-change
