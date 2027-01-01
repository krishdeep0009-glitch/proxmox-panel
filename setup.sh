#!/usr/bin/env bash
# Usage: sudo bash setup.sh panel.md
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash setup.sh panel.md"; exit 1; }
SRC=$(realpath "${1:-panel.md}")
DIR=/root/nvm-panel

echo "==> Creating project files in $DIR"
python3 - "$SRC" "$DIR" <<'PY'
import pathlib, re, sys

text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8-sig")
root = pathlib.Path(sys.argv[2])
pattern = re.compile(r"^### `([\w./-]+)`[ \t]*\n```\w*\n(.*?)^```[ \t]*$", re.M | re.S)
files = dict(pattern.findall(text.replace("\r\n", "\n")))
if len(files) != 27:
    sys.exit(f"Expected 27 files, found {len(files)}. Copy the whole reply with the copy button.")
for name, body in files.items():
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    print("   ", name)
PY

read -rp "Panel domain (e.g. panel.example.com, blank to skip): " DOMAIN
EMAIL=""
if [ -n "$DOMAIN" ]; then
  read -rp "Your email (for the SSL certificate): " EMAIL
fi
while true; do
  read -rsp "New admin password (10+ chars, letters and numbers): " PW; echo
  [[ ${#PW} -ge 10 && $PW =~ [A-Za-z] && $PW =~ [0-9] ]] && break
  echo "Too weak, try again."
done

echo "==> Installing the panel"
bash "$DIR/scripts/install.sh"
apt-get install -y curl ufw
systemctl restart nvm-panel
for _ in $(seq 30); do
  curl -fs http://127.0.0.1:5000/login >/dev/null && break
  sleep 1
done
curl -fs http://127.0.0.1:5000/login >/dev/null || {
  journalctl -u nvm-panel -n 40 --no-pager; exit 1; }

echo "==> Securing the admin account"
(cd /opt/nvm-panel && NEW_PW="$PW" runuser -u nvm -- venv/bin/python - <<'PY'
import os
from nvm import app
from database.models import db, User
from werkzeug.security import generate_password_hash

with app.app_context():
    u = User.query.filter_by(username="admin").first()
    if u and u.must_change:
        u.password = generate_password_hash(os.environ["NEW_PW"])
        u.must_change = False
        u.session_version += 1
        db.session.commit()
        print("Admin password set.")
    else:
        print("Admin password was already changed; keeping it.")
PY
)

echo "==> Configuring firewall"
for port in $(sshd -T | awk '/^port /{print $2}'); do ufw allow "$port/tcp"; done

if [ -n "$DOMAIN" ]; then
  echo "==> Configuring Nginx and HTTPS"
  cat > /etc/nginx/sites-available/nvm <<EOF
server {
    listen 80;
    server_name $DOMAIN;
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 180s;
    }
}
EOF
  ln -sf /etc/nginx/sites-available/nvm /etc/nginx/sites-enabled/nvm
  ufw allow 80/tcp
  ufw allow 443/tcp
  apt-get install -y certbot python3-certbot-nginx
  nginx -t
  systemctl reload nginx
  if certbot --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --non-interactive \
       --redirect --keep-until-expiring; then
    echo "COOKIE_SECURE=1" > /etc/nvm-panel.env
    systemctl restart nvm-panel
    URL="https://$DOMAIN"
  else
    rm /etc/nginx/sites-enabled/nvm
    systemctl reload nginx
    URL="not public: SSL failed. Check the DNS A record, then run this script again"
  fi
else
  URL="http://localhost:5000 (use an SSH tunnel, see README)"
fi
ufw --force enable

echo
echo "Done. Panel: $URL"
echo "Login: admin / the password you just entered"