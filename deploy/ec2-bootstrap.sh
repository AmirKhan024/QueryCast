#!/bin/bash
# First-boot setup for the QueryCast server (Ubuntu 24.04 LTS on EC2), passed as "user data".
# Contains no secrets: database passwords are generated on the server and never leave it.
# Log: /var/log/querycast-bootstrap.log (the last line is BOOTSTRAP-DONE when it finished).
set -euo pipefail
exec > /var/log/querycast-bootstrap.log 2>&1
export DEBIAN_FRONTEND=noninteractive

# Docker Engine + Compose plugin from Docker's own apt repository (Ubuntu's package is older,
# and the prod overlay needs Compose >= 2.24 for `!reset`).
apt-get update
apt-get install -y ca-certificates curl git
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

# 2 GB swap: on the 2 GB serving instance a memory spike slows down instead of killing processes.
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# The code (public repo) and freshly generated secrets, readable by root only.
git clone https://github.com/AmirKhan024/QueryCast.git /opt/querycast
cd /opt/querycast
umask 077
{
  echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
  echo "QC_READER_PASSWORD=$(openssl rand -hex 24)"
  echo "QC_API_PASSWORD=$(openssl rand -hex 24)"
  echo "QC_ADVISOR_PASSWORD=$(openssl rand -hex 24)"
} > .env
umask 022

# The containers run as uid 10001 and write datasets/models here.
mkdir -p data artifacts/models
chown -R 10001:10001 data artifacts

echo BOOTSTRAP-DONE
