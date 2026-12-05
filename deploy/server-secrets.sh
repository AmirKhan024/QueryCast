#!/usr/bin/env bash
# On the server: put COFFEE from SSM Parameter Store into .env and restart the API.
# Prints names only. Needs the instance role to read /querycast/COFFEE.
set -euo pipefail
cd "${QC_APP_DIR:-/opt/querycast}"
key=$(aws ssm get-parameter --region ap-southeast-2 --name /querycast/COFFEE \
  --with-decryption --query Parameter.Value --output text)
[[ "$key" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "unexpected value in parameter store" >&2; exit 2; }
umask 077
tmp=$(mktemp .env.XXXXXX)
grep -v '^COFFEE=' .env > "$tmp" || true
printf 'COFFEE=%s\n' "$key" >> "$tmp"
chmod --reference=.env "$tmp"
mv "$tmp" .env
cut -d= -f1 .env | tr '\n' ' '
echo
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait api </dev/null
