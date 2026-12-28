#!/bin/bash
# Does this release touch AWS resources or the data disk, compared with what was last released?
# Prints "true" or "false". When it cannot tell, it says true.
set -euo pipefail
last=""
for id in $(gh api "repos/$GITHUB_REPOSITORY/deployments?environment=production&per_page=50" --jq '.[].id'); do
  worked=$(gh api "repos/$GITHUB_REPOSITORY/deployments/$id/statuses" --jq 'any(.[]; .state == "success")')
  if [ "$worked" = true ]; then
    last=$(gh api "repos/$GITHUB_REPOSITORY/deployments/$id" --jq .sha)
    break
  fi
done
if [ -z "$last" ] || ! git merge-base --is-ancestor "$last" HEAD; then echo true; exit; fi
echo "Last released: ${last:0:7}" >&2
if git diff --quiet "$last" HEAD -- infra/stack.py infra/app.py infra/stack.sh infra/cdk.json infra/requirements.txt \
  infra/server-setup.sh infra/server_watch.py infra/needs-review.sh .github/workflows; then echo false; else echo true; fi
