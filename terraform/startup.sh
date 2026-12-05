#!/usr/bin/env bash
set -euo pipefail

# Infrastructure-only VM bootstrap: installs Docker Engine, Docker Compose v2,
# and prepares /opt/swarmops + persistent PostgreSQL volume for CI/CD deployments.

export DEBIAN_FRONTEND=noninteractive

apt-get update -y
apt-get install -y ca-certificates curl gnupg git ufw postgresql-client

# Install official Docker Engine + Compose v2 plugin
install -m 0755 -d /etc/apt/keyrings
if [ ! -f /etc/apt/keyrings/docker.asc ]; then
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
fi

. /etc/os-release
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu \
  ${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list

apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

systemctl enable docker
systemctl start docker

# Allow default ubuntu user (and future deploy user) to run docker without sudo
if id "ubuntu" >/dev/null 2>&1; then
  usermod -aG docker ubuntu
fi

# Application deployment directory (populated by GitHub Actions, not Terraform)
mkdir -p /opt/swarmops
chmod 775 /opt/swarmops
chown -R ubuntu:ubuntu /opt/swarmops || true

# Pre-create the external Docker volume expected by docker-compose.yml
docker volume inspect incident_db_data >/dev/null 2>&1 || docker volume create incident_db_data

echo "SwarmOps GCE infrastructure bootstrap completed."
