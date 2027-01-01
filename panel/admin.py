import ipaddress
import os
import re
import secrets
from datetime import datetime
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from database.models import db, Node, Note, User, Vps, Setting, now
from panel import core
from panel.auth import password_problem, valid_identity
from panel.drivers import DOCKER_IMAGES, driver
from panel.vps import start_job

bp = Blueprint("admin", __name__)


def number(name, low=0, high=10**8):
    value = int(request.form.get(name, ""))
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def expiry():
    raw = request.form.get("expires_at")
    return datetime.strptime(raw, "%Y-%m-%d") if raw else None


def used(items, attr):
    return sum(getattr(v, attr) for v in items)


def check_capacity(user, node, cpu, ram, disk, skip=None):
    for owner, items, label in ((user, user.vps, "User"), (node, node.vps, "Node")):
        rest = [v for v in items if v is not skip]
        for attr, want in (("cpu", cpu), ("ram", ram), ("disk", disk)):
            if used(rest, attr) + want > getattr(owner, f"max_{attr}"):
                raise ValueError(f"{label} {attr.upper()} limit exceeded")


def available(node):
    return node.enabled and not node.maintenance and node.healthy


@bp.route("/admin/deploy", methods=["GET", "POST"])
@core.admin_required
def deploy():
    if request.method == "POST":
        f = request.form
        try:
            user = db.session.get(User, number("user_id"))
            kind = f.get("type")
            if not user or user.status != "active" or kind not in ("docker", "proxmox"):
                raise ValueError("Choose an active user and a type")
            if not (user.allow_docker if kind == "docker" else user.allow_lxc):
                raise ValueError("This user is not permitted to use that VPS type")
            host = f.get("hostname", "").lower()
            if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", host):
                raise ValueError("Invalid hostname")
            image = f.get("image" if kind == "docker" else "template", "")
            if kind == "docker" and image not in DOCKER_IMAGES:
                raise ValueError("Unknown image")
            if kind == "proxmox" and not re.fullmatch(r"[\w.-]+:vztmpl/[\w.+-]+", image):
                raise ValueError("Choose a node, then a template")
            cpu, ram, disk = number("cpu", 1, 256), number("ram", 128), number("disk", 1)
            ip, gw = f.get("ip", "").strip() or "dhcp", f.get("gateway", "").strip()
            if ip != "dhcp":
                ipaddress.ip_interface(ip)
                if "/" not in ip:
                    raise ValueError("Static IP needs a prefix, e.g. 10.0.0.5/24")
            if gw:
                ipaddress.ip_address(gw)

            with core.alloc_lock:  # check and reserve atomically
                if len(user.vps) >= user.max_vps:
                    raise ValueError("User reached the VPS limit")
                if f.get("node_id") == "auto":
                    nodes = sorted(Node.query.filter_by(type=kind).all(),
                                   key=lambda n: n.max_ram - used(n.vps, "ram"), reverse=True)
                else:
                    nodes = [db.session.get(Node, number("node_id"))]
                chosen, reason = None, "No healthy node is available"
                for n in nodes:
                    if n and n.type == kind and available(n):
                        try:
                            check_capacity(user, n, cpu, ram, disk)
                            chosen = n
                            break
                        except ValueError as e:
                            reason = str(e)
                if not chosen:
                    raise ValueError(reason)
                v = Vps(user=user, node=chosen, hostname=host, image=image, cpu=cpu, ram=ram,
                        disk=disk, swap=number("swap"), ip=ip, gateway=gw, expires_at=expiry())
                db.session.add(v)
                db.session.commit()
            core.audit(f"create VPS {host} [{v.uid}]")
            core.notify(f"VPS {host} created", user.id)
            start_job(v)
            return redirect(url_for("vps.detail", vps_id=v.id))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
    return render_template("deploy.html", users=User.query.filter_by(status="active").all(),
                           nodes=Node.query.all(), images=DOCKER_IMAGES)


@bp.post("/admin/vps/<int:vps_id>")
@core.admin_required
def edit_vps(vps_id):
    v = db.get_or_404(Vps, vps_id)
    if not core.vps_locks[v.id].acquire(blocking=False):
        flash("Another operation is running.", "error")
        return redirect(url_for("vps.detail", vps_id=v.id))
    try:
        with core.alloc_lock:
            user = db.session.get(User, number("user_id"))
            if not user:
                raise ValueError("Unknown user")
            cpu, ram = number("cpu", 1, 256), number("ram", 128)
            check_capacity(user, v.node, cpu, ram, v.disk, skip=v)
            if user.id != v.user_id:
                allowed = user.allow_docker if v.node.type == "docker" else user.allow_lxc
                if not allowed or len(user.vps) >= user.max_vps:
                    raise ValueError("New owner has no permission or free VPS slot")
            resize = (cpu, ram) != (v.cpu, v.ram)
            v.user, v.cpu, v.ram, v.expires_at, v.warned = user, cpu, ram, expiry(), False
            if resize:
                driver(v.node).resize(v)
            db.session.commit()
        core.audit(f"edit VPS [{v.uid}]")
        flash("VPS updated.", "ok")
    except Exception as e:
        db.session.rollback()
        flash(str(e)[:200], "error")
    finally:
        core.vps_locks[vps_id].release()
    return redirect(url_for("vps.detail", vps_id=vps_id))


@bp.route("/admin/users", methods=["GET", "POST"])
@core.admin_required
def users():
    if request.method == "POST":
        f = request.form
        try:
            op = f.get("op")
            if op == "create":
                name, email, pw = f["username"], f["email"].lower(), f["password"]
                if not valid_identity(name, email) or password_problem(pw):
                    raise ValueError(password_problem(pw) or "Invalid username or email")
                if User.query.filter((User.username == name) | (User.email == email)).first():
                    raise ValueError("Username or email already used")
                db.session.add(User(username=name, email=email, must_change=True,
                                    password=generate_password_hash(pw),
                                    allow_docker=core.setting("default_docker") == "1",
                                    allow_lxc=core.setting("default_lxc") == "1"))
            else:
                u = db.session.get(User, number("id"))
                if not u:
                    abort(404)
                if op == "delete":
                    if u.id == g.user.id or u.vps:
                        raise ValueError("Cannot delete yourself or a user who owns VPS")
                    Note.query.filter_by(user_id=u.id).delete()
                    db.session.delete(u)
                else:
                    role, state = f.get("role"), f.get("status")
                    if role not in ("user", "admin") or state not in ("active", "pending", "suspended"):
                        raise ValueError("Invalid role or status")
                    if u.id == g.user.id and (role, state) != ("admin", "active"):
                        raise ValueError("You cannot demote or suspend yourself")
                    u.role, u.status = role, state
                    u.allow_docker, u.allow_lxc = "allow_docker" in f, "allow_lxc" in f
                    for k in ("max_vps", "max_cpu", "max_ram", "max_disk"):
                        setattr(u, k, number(k))
                    if f.get("password"):
                        if password_problem(f["password"]):
                            raise ValueError(password_problem(f["password"]))
                        u.password = generate_password_hash(f["password"])
                        u.must_change = True
                        u.session_version += 1
            db.session.commit()
            core.audit(f"user {op}: {f.get('username') or f.get('id')}")
            flash("Saved.", "ok")
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
        return redirect(url_for("admin.users"))
    page = User.query.order_by(User.id).paginate(per_page=10, error_out=False)
    return render_template("users.html", page=page)


def clean_url(url):
    url = url.strip().rstrip("/")
    schemes = ("https://", "http://") if os.getenv("ALLOW_HTTP_AGENT") == "1" else ("https://",)
    if not url.startswith(schemes):
        raise ValueError("Node URL must start with https://")
    return url


@bp.route("/admin/nodes", methods=["GET", "POST"])
@core.admin_required
def nodes():
    new_secret = None
    if request.method == "POST":
        f = request.form
        try:
            op = f.get("op")
            if op == "create":
                kind = f.get("type")
                if kind not in ("docker", "proxmox") or not f.get("name", "").strip():
                    raise ValueError("Name and type are required")
                if Node.query.filter_by(name=f["name"].strip()).first():
                    raise ValueError("Node name already used")
                secret = secrets.token_hex(32) if kind == "docker" else f.get("token_secret", "").strip()
                options = {}
                if kind == "proxmox":
                    options = {k: f.get(k, "").strip() for k in
                               ("pve_node", "token_id", "storage", "template_storage", "bridge")}
                    if not secret or not all(options.values()) or "!" not in options["token_id"]:
                        raise ValueError("Fill in every Proxmox field")
                    options["verify_tls"] = "verify_tls" in f
                n = Node(name=f["name"].strip(), type=kind, location=f.get("location", ""),
                         description=f.get("description", ""), url=clean_url(f.get("url", "")),
                         secret=core.encrypt(secret), options=options,
                         max_cpu=number("max_cpu", 1), max_ram=number("max_ram", 128),
                         max_disk=number("max_disk", 1))
                if kind == "proxmox":  # verify before saving
                    n.stats, n.last_seen = driver(n).node_stats(), now()
                db.session.add(n)
                db.session.commit()
                if kind == "docker":
                    new_secret = (n.id, secret)
            else:
                n = db.session.get(Node, number("id"))
                if not n:
                    abort(404)
                if op == "delete":
                    if n.vps:
                        raise ValueError("Delete this node's VPS first")
                    db.session.delete(n)
                elif op == "rotate" and n.type == "docker":
                    secret = secrets.token_hex(32)
                    n.secret, n.last_seen = core.encrypt(secret), None
                    new_secret = (n.id, secret)
                elif op == "test":
                    if n.type == "docker":
                        driver(n).call("GET", "/v1/ping")
                    else:
                        driver(n).node_stats()
                    flash(f"{n.name}: connection OK", "ok")
                elif op == "save":
                    for k in ("max_cpu", "max_ram", "max_disk"):
                        setattr(n, k, number(k, 1))
                    n.url, n.location = clean_url(f.get("url", "")), f.get("location", "")
                    n.enabled, n.maintenance = "enabled" in f, "maintenance" in f
                    if n.maintenance:
                        core.notify(f"Node {n.name} is in maintenance mode")
                db.session.commit()
            core.audit(f"node {op}: {f.get('name') or f.get('id')}")
        except Exception as e:
            db.session.rollback()
            flash(str(e)[:250], "error")
    return render_template("nodes.html", nodes=Node.query.all(), new_secret=new_secret,
                           panel_url=request.url_root.rstrip("/"))


@bp.get("/admin/nodes/<int:node_id>/templates")
@core.admin_required
def templates(node_id):
    n = db.get_or_404(Node, node_id)
    if n.type != "proxmox":
        abort(400)
    try:
        return jsonify(driver(n).templates())
    except Exception as e:
        return jsonify(error=str(e)[:200]), 502


@bp.post("/api/agent/heartbeat")
def heartbeat():
    node_id = request.headers.get("X-NVM-Node", "")
    n = db.session.get(Node, int(node_id)) if node_id.isdigit() else None
    if not n or n.type != "docker" or not core.verify(core.decrypt(n.secret), request):
        abort(401)
    data = request.get_json(silent=True) or {}
    n.stats = {k: float(data.get(k, 0)) for k in ("cpu_pct", "ram_pct", "disk_pct", "containers")}
    n.error, n.last_seen = str(data.get("error", ""))[:300], now()
    db.session.commit()
    return jsonify(ok=True)


@bp.route("/admin/settings", methods=["GET", "POST"])
@core.admin_required
def settings():
    flags = ("registration_enabled", "require_approval", "default_docker", "default_lxc")
    if request.method == "POST":
        if request.form.get("op") == "announce":
            text = request.form.get("text", "").strip()[:250]
            if text:
                db.session.add_all(Note(user_id=u.id, text=text) for u in User.query)
        else:
            for key, default in core.DEFAULTS.items():
                if key in flags:
                    value = "1" if key in request.form else "0"
                else:
                    value = request.form.get(key, default).strip()[:500]
                    if default.isdigit() and not value.isdigit():
                        value = default
                    if key == "theme_color" and not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                        value = default
                db.session.merge(Setting(key=key, value=value))
        db.session.commit()
        core.audit("settings updated")
        flash("Saved.", "ok")
        return redirect(url_for("admin.settings"))
    return render_template("settings.html", keys=core.DEFAULTS, flags=flags)