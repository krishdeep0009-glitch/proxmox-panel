#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
apt-get update && apt-get install -y python3-venv curl
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
id nvmagent >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin nvmagent
usermod -aG docker nvmagent
mkdir -p /opt/nvm-agent /etc/nvm-agent
cp node_agent.py requirements.txt /opt/nvm-agent/
python3 -m venv /opt/nvm-agent/venv
/opt/nvm-agent/venv/bin/pip install -r /opt/nvm-agent/requirements.txt
[ -f /etc/nvm-agent/config.yml ] || cp config.yml /etc/nvm-agent/
chown root:nvmagent /etc/nvm-agent/config.yml
chmod 640 /etc/nvm-agent/config.yml
cp nvm-agent.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable nvm-agent
echo "Now edit /etc/nvm-agent/config.yml, then: sudo systemctl restart nvm-agent"