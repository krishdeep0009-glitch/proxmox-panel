#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
apt-get update && apt-get install -y python3-venv python3-pip nginx sqlite3
id nvm >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin nvm
mkdir -p /opt/nvm-panel
cp -r nvm.py requirements.txt config database panel templates static scripts /opt/nvm-panel/
python3 -m venv /opt/nvm-panel/venv
/opt/nvm-panel/venv/bin/pip install -r /opt/nvm-panel/requirements.txt
chown -R root:root /opt/nvm-panel
chown -R nvm:nvm /opt/nvm-panel/config /opt/nvm-panel/database
chmod 750 /opt/nvm-panel/config /opt/nvm-panel/database
[ -f /etc/nvm-panel.env ] || echo "COOKIE_SECURE=0" > /etc/nvm-panel.env

cat > /etc/systemd/system/nvm-panel.service <<'EOF'
[Unit]
Description=NVM Panel
After=network-online.target

[Service]
User=nvm
WorkingDirectory=/opt/nvm-panel
EnvironmentFile=/etc/nvm-panel.env
# Keep ONE worker: locks, monitor and replay protection live in memory.
ExecStart=/opt/nvm-panel/venv/bin/gunicorn -w 1 --threads 16 --timeout 180 -b 127.0.0.1:5000 nvm:app
Restart=always
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now nvm-panel
echo "Panel is listening on 127.0.0.1:5000"