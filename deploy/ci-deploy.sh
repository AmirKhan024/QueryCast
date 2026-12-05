#!/usr/bin/env bash
# Run by the CI deploy job (AWS credentials come from GitHub OIDC). Needs INSTANCE_ID and SHA.
set -euo pipefail

state=$(aws ec2 describe-instances --instance-ids "$INSTANCE_ID" \
  --query 'Reservations[0].Instances[0].State.Name' --output text)
if [ "$state" != "running" ]; then
  echo "::notice::Server is $state, nothing deployed. The next deploy after it starts catches up."
  exit 0
fi

command="cd /opt/querycast && git fetch -q origin main && git show $SHA:deploy/server-deploy.sh | bash -s $SHA"
id=$(aws ssm send-command --instance-ids "$INSTANCE_ID" --document-name AWS-RunShellScript \
  --parameters "{\"commands\":[\"$command\"],\"executionTimeout\":[\"1500\"]}" \
  --query Command.CommandId --output text)
echo "SSM command $id"

status=Pending
for _ in $(seq 1 180); do
  sleep 10
  status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$INSTANCE_ID" \
    --query Status --output text 2>/dev/null || echo Pending)
  case $status in Pending | InProgress | Delayed) ;; *) break ;; esac
done
aws ssm get-command-invocation --command-id "$id" --instance-id "$INSTANCE_ID" \
  --query '[StandardOutputContent,StandardErrorContent]' --output text
echo "status: $status"
[ "$status" = "Success" ]
