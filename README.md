# NVM Panel

Manage Docker containers and Proxmox LXC containers from one web panel.

## 1. Requirements

### Servers
| Server | Needed? | Operating system | Minimum | Recommended |
|---|---|---|---|---|
| Panel | Yes | Ubuntu 22.04 / 24.04 | 1 CPU, 1 GB RAM, 10 GB disk | 2 CPU, 2 GB RAM, 20 GB disk |
| Docker node | For Docker VPS | Ubuntu 22.04 / 24.04 | 2 CPU, 2 GB RAM, 20 GB disk | 4+ CPU, 8+ GB RAM, 80+ GB SSD |
| Proxmox node | For LXC VPS | Proxmox VE 8 or newer | 64-bit CPU, 4 GB RAM, 32 GB disk | 8+ CPU, 16+ GB RAM, SSD |

You need at least one node. The panel does not create VPS on its own server.
Node size depends on how many VPS you plan to run.

### Accounts and access
- Root access (SSH) to every server
- A domain name, such as `example.com`
- A free Cloudflare account (only if you use Cloudflare Tunnel)
- An email address for the SSL certificate

### Your computer
- A terminal with `ssh` and `scp` (Windows PowerShell, macOS or Linux)
- A modern web browser

### Network ports
| Server | Incoming ports |
|---|---|
| Panel | SSH (usually 22), 80, 443 |
| Docker node with tunnel | SSH only |
| Proxmox node | SSH, and 8006 from the panel or your admin IP only |

Nodes need outgoing internet access. Cloudflare Tunnel uses port 7844.

### Software (installed automatically)
| Where | System packages | Python packages |
|---|---|---|
| Panel | python3, venv, pip, nginx, sqlite3, curl, ufw, certbot (with a domain) | Flask, Flask-SQLAlchemy, Flask-WTF, gunicorn, requests, proxmoxer, cryptography |
| Docker node | Docker Engine, python3-venv, curl | Flask, waitress, docker, psutil, PyYAML, requests |

`cloudflared` is not installed automatically. Install it with the command
Cloudflare shows when you create a tunnel.

### Files you need
- `setup.sh` (the installer)
- `panel.md` (the panel source code)

## 2. Install the panel

1. Point a DNS `A` record, such as `panel.example.com`, to the panel server IP.
2. From your computer:

```bash
scp setup.sh panel.md root@PANEL_IP:/root/
ssh root@PANEL_IP
```

3. On the server:

```bash
bash /root/setup.sh /root/panel.md
```

4. Enter your domain, email and a new admin password.
5. Open `https://panel.example.com` and log in as `admin`.

## 3. Add a Docker node

1. On the panel server:

```bash
scp -r /root/nvm-panel/agents root@NODE_IP:/root/nvm-agent
```

2. On the node:

```bash
bash /root/nvm-agent/install.sh
```

3. In Cloudflare, create a tunnel, run its install command on the node, and
   point `node1.example.com` to `http://localhost:8700`.
4. In the panel, open **Nodes > Add node** and enter `https://node1.example.com`.
5. On the node, paste the config shown by the panel, then restart:

```bash
nano /etc/nvm-agent/config.yml
systemctl restart nvm-agent
```

## 4. Add a Proxmox node

1. In the Proxmox shell, create an API token:

```bash
pveum user add nvm@pve
pveum role add NVMPanel -privs "VM.Allocate VM.Audit VM.Config.CPU VM.Config.Memory VM.Config.Disk VM.Config.Network VM.Config.Options VM.PowerMgmt Datastore.AllocateSpace Datastore.Audit Sys.Audit SDN.Use"
pveum aclmod / -user nvm@pve -role NVMPanel
pveum user token add nvm@pve panel --privsep 0
```

2. Download a template:

```bash
pveam update
pveam available --section system
pveam download local TEMPLATE_NAME
```

3. In the panel, open **Nodes > Add node**, choose Proxmox, and enter the URL,
   node name, token ID (`nvm@pve!panel`) and token secret.

The panel needs a trusted certificate on the Proxmox URL, unless you untick
**Verify TLS** (safe only on a private network you trust).

## 5. Useful commands

```bash
systemctl status nvm-panel             # check the panel
journalctl -u nvm-panel -f             # panel logs
systemctl restart nvm-panel            # restart the panel
journalctl -u nvm-agent -f             # node logs
bash /opt/nvm-panel/scripts/backup.sh  # back up the database and key
```

## 6. Current limitations

Not included yet: browser console, SSH management, VPS backups and snapshots,
usage graphs, email password reset and API keys. Docker disk limits are not
enforced.
