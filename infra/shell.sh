#!/bin/bash
# A shell on the server through SSM; no SSH and no open port. Needs AWS's session-manager-plugin.
. "$(dirname "$0")/common.sh"
exec aws ssm start-session --target "$(server_id)"
