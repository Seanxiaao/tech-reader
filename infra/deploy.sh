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

volume=$(aws ec2 describe-instances --instance-ids "$server" --output text \
  --query "Reservations[0].Instances[0].BlockDeviceMappings[?DeviceName=='/dev/sdf'].Ebs.VolumeId | [0]")
[[ $volume =~ ^vol-[0-9a-f]+$ ]] || { echo "The data disk is not attached." >&2; exit 1; }
remote=$({
  sed "s/@VOLUME_ID@/$volume/; s|@WATCH@|$(base64 < server_watch.py | tr -d '\n')|" server-setup.sh
  sed "s/@VERSION@/$version/; s|@COMPOSE@|$(base64 < compose.yaml | tr -d '\n')|" server-deploy.sh
} | gzip -9 | base64 | tr -d '\n')
# From a file, not a pipe: docker would read the rest of the script as its input.
run="echo $remote | base64 -d | gunzip > /run/reader-deploy.sh && bash /run/reader-deploy.sh < /dev/null"
command=$(aws ssm send-command --instance-ids "$server" --document-name AWS-RunShellScript --timeout-seconds 600 \
  --parameters "commands=[\"$run\"],executionTimeout=[\"1200\"]" --query Command.CommandId --output text)
status=Pending
while [[ $status =~ ^(Pending|InProgress|Delayed)$ ]]; do
  sleep 3
  status=$(aws ssm get-command-invocation --command-id "$command" --instance-id "$server" --query Status --output text 2>/dev/null || echo Pending)
done
aws ssm get-command-invocation --command-id "$command" --instance-id "$server" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text | tail -40 | redact
[ "$status" = Success ] || { echo "Failed: $status" >&2; exit 1; }
