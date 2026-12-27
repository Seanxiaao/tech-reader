#!/bin/bash
# Run a version on the server; GitHub Actions does this after every merge.
#   infra/deploy.sh [commit]     (default: the newest on main)
# To roll back, name an older commit.
. "$(dirname "$0")/common.sh"
git fetch -q origin main
version=$(git rev-parse --verify "${1:-origin/main}^{commit}")
server=$(server_id)
echo "Deploying ${version:0:7}"

online() {
  [ "$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$server" \
    --query 'InstanceInformationList[0].PingStatus' --output text)" = Online ]
}
for _ in $(seq 60); do online && break; sleep 5; done # a new server takes a few minutes
online || { echo "The server does not answer." >&2; exit 1; }

remote=$(sed "s/@VERSION@/$version/; s|@COMPOSE@|$(base64 < compose.yaml | tr -d '\n')|" server-deploy.sh | base64 | tr -d '\n')
command=$(aws ssm send-command --instance-ids "$server" --document-name AWS-RunShellScript --timeout-seconds 120 \
  --parameters "commands=[\"echo $remote | base64 -d | bash\"],executionTimeout=[\"1200\"]" --query Command.CommandId --output text)
status=Pending
while [[ $status =~ ^(Pending|InProgress|Delayed)$ ]]; do
  sleep 3
  status=$(aws ssm get-command-invocation --command-id "$command" --instance-id "$server" --query Status --output text 2>/dev/null || echo Pending)
done
aws ssm get-command-invocation --command-id "$command" --instance-id "$server" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text | tail -40 | redact
[ "$status" = Success ] || { echo "Failed: $status" >&2; exit 1; }
