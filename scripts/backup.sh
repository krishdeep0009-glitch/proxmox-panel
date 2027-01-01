#!/usr/bin/env bash
set -euo pipefail
umask 077
dir=/root/nvm-backups/$(date +%F-%H%M)
mkdir -p "$dir"
sqlite3 /opt/nvm-panel/database/nvm.db ".backup '$dir/nvm.db'"
cp /opt/nvm-panel/config/secret.key "$dir/"
echo "Saved to $dir (keep it private)"