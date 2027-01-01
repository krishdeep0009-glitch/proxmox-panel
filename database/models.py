import uuid
from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(32), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(10), default="user")
    status = db.Column(db.String(10), default="active")  # active|pending|suspended
    must_change = db.Column(db.Boolean, default=False)
    session_version = db.Column(db.Integer, default=1)
    allow_docker = db.Column(db.Boolean, default=False)
    allow_lxc = db.Column(db.Boolean, default=False)
    max_vps = db.Column(db.Integer, default=1)
    max_cpu = db.Column(db.Integer, default=1)
    max_ram = db.Column(db.Integer, default=1024)
    max_disk = db.Column(db.Integer, default=10)


class Node(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), unique=True, nullable=False)
    description = db.Column(db.String(200), default="")
    type = db.Column(db.String(10), nullable=False)  # docker|proxmox
    location = db.Column(db.String(60), default="")
    url = db.Column(db.String(200), nullable=False)
    secret = db.Column(db.Text, nullable=False)  # encrypted
    options = db.Column(db.JSON, default=dict)
    max_cpu = db.Column(db.Integer, nullable=False)
    max_ram = db.Column(db.Integer, nullable=False)
    max_disk = db.Column(db.Integer, nullable=False)
    enabled = db.Column(db.Boolean, default=True)
    maintenance = db.Column(db.Boolean, default=False)
    last_seen = db.Column(db.DateTime)
    was_online = db.Column(db.Boolean, default=False)
    stats = db.Column(db.JSON, default=dict)
    error = db.Column(db.String(300), default="")

    @property
    def online(self):
        return bool(self.last_seen and (now() - self.last_seen).total_seconds() < 90)

    @property
    def healthy(self):
        s = self.stats or {}
        return self.online and not self.error and s.get("ram_pct", 0) < 90 and s.get("disk_pct", 0) < 90


class Vps(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    uid = db.Column(db.String(12), unique=True, default=lambda: uuid.uuid4().hex[:12])
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    node_id = db.Column(db.Integer, db.ForeignKey("node.id"), nullable=False)
    hostname = db.Column(db.String(63), nullable=False)
    image = db.Column(db.String(200), nullable=False)
    cpu = db.Column(db.Integer, nullable=False)
    ram = db.Column(db.Integer, nullable=False)
    swap = db.Column(db.Integer, default=0)
    disk = db.Column(db.Integer, nullable=False)
    ip = db.Column(db.String(50), default="dhcp")
    gateway = db.Column(db.String(50), default="")
    ref = db.Column(db.String(64), default="")  # container name or VMID
    root_password = db.Column(db.Text, default="")  # encrypted, LXC only
    status = db.Column(db.String(12), default="deploying")
    suspended = db.Column(db.Boolean, default=False)
    progress = db.Column(db.Integer, default=0)
    log = db.Column(db.Text, default="")
    expires_at = db.Column(db.DateTime)
    warned = db.Column(db.Boolean, default=False)
    user = db.relationship("User", backref="vps")
    node = db.relationship("Node", backref="vps")


class Setting(db.Model):
    key = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.Text, default="")


class Audit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, default=now)
    user_id = db.Column(db.Integer, index=True)
    action = db.Column(db.String(300))
    ip = db.Column(db.String(50))


class Note(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, default=now)
    user_id = db.Column(db.Integer, index=True)
    text = db.Column(db.String(300))
    read = db.Column(db.Boolean, default=False)