import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict
from functools import wraps

from cryptography.fernet import Fernet
from flask import abort, current_app, g, has_request_context, redirect, request, url_for

from database.models import db, Audit, Note, Setting, User

DEFAULTS = {
    "panel_name": "NVM Panel", "description": "VPS management", "theme_color": "#6d5dfc",
    "announcement": "", "registration_enabled": "0", "require_approval": "1",
    "default_docker": "1", "default_lxc": "0", "default_max_vps": "1",
    "default_max_cpu": "1", "default_max_ram": "1024", "default_max_disk": "10",
    "session_minutes": "120", "login_attempts": "5", "password_min": "10",
}
vps_locks = defaultdict(threading.Lock)
alloc_lock = threading.Lock()
_hits, _nonces, _guard = defaultdict(list), {}, threading.Lock()


def setting(key):
    row = db.session.get(Setting, key)
    return row.value if row else DEFAULTS[key]


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not g.user:
            return redirect(url_for("auth.login"))
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapper(*a, **kw):
        if g.user.role != "admin":
            abort(403)
        return fn(*a, **kw)
    return wrapper


def audit(action, user_id=None):
    ip = request.remote_addr if has_request_context() else "system"
    if user_id is None and has_request_context() and g.get("user"):
        user_id = g.user.id
    db.session.add(Audit(user_id=user_id, action=action[:300], ip=ip))
    db.session.commit()


def notify(text, user_id=None):
    """Notify one user and all administrators."""
    ids = {u.id for u in User.query.filter_by(role="admin")}
    if user_id:
        ids.add(user_id)
    db.session.add_all(Note(user_id=i, text=text[:300]) for i in ids)
    db.session.commit()


def limited(key, limit, window=300):
    with _guard:
        t = time.time()
        _hits[key] = [x for x in _hits[key] if t - x < window]
        _hits[key].append(t)
        return len(_hits[key]) > limit


def _fernet():
    key = hashlib.sha256(current_app.config["SECRET_KEY"].encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(text):
    return _fernet().encrypt(text.encode()).decode()


def decrypt(text):
    return _fernet().decrypt(text.encode()).decode()


def sign(secret, method, path, ts, nonce, body):
    msg = "\n".join([method, path, ts, nonce, hashlib.sha256(body).hexdigest()])
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def signed_headers(node_id, secret, method, path, body):
    ts, nonce = str(int(time.time())), secrets.token_hex(16)
    return {"X-NVM-Node": str(node_id), "X-NVM-Time": ts, "X-NVM-Nonce": nonce,
            "X-NVM-Sign": sign(secret, method, path, ts, nonce, body),
            "Content-Type": "application/json"}


def verify(secret, req):
    ts, nonce = req.headers.get("X-NVM-Time", ""), req.headers.get("X-NVM-Nonce", "")
    if not ts.isdigit() or abs(time.time() - int(ts)) > 60 or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return False
    good = sign(secret, req.method, req.path, ts, nonce, req.get_data())
    if not hmac.compare_digest(good.encode(), req.headers.get("X-NVM-Sign", "").encode()):
        return False
    with _guard:
        for old in [n for n, t in _nonces.items() if time.time() - t > 120]:
            del _nonces[old]
        if nonce in _nonces:
            return False
        _nonces[nonce] = time.time()
    return True