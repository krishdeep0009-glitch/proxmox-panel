import re
from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from database.models import db, User
from panel import core

bp = Blueprint("auth", __name__)


def password_problem(pw):
    minimum = max(8, int(core.setting("password_min")))
    if len(pw) < minimum or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return f"Password needs {minimum}+ characters with letters and numbers."


def valid_identity(name, email):
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", name) and
                re.fullmatch(r"[^@\s]+@[^@\s]+", email) and len(email) <= 120)


def start_session(user):
    session.clear()
    session.permanent = True
    session["uid"], session["sv"] = user.id, user.session_version


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        name = request.form.get("username", "")
        if core.limited(f"login:{request.remote_addr}", int(core.setting("login_attempts"))):
            flash("Too many attempts. Wait five minutes.", "error")
        else:
            user = User.query.filter_by(username=name).first()
            if user and check_password_hash(user.password, request.form.get("password", "")):
                if user.status == "active":
                    start_session(user)
                    core.audit("login", user.id)
                    return redirect(url_for("vps.dashboard"))
                flash(f"Account is {user.status}.", "error")
            else:
                core.audit(f"failed login: {name[:32]}")
                flash("Wrong username or password.", "error")
    return render_template("auth.html", mode="login")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if core.setting("registration_enabled") != "1":
        abort(403)
    if request.method == "POST":
        f = request.form
        name, email, pw = f.get("username", ""), f.get("email", "").lower(), f.get("password", "")
        problem = password_problem(pw)
        if core.limited(f"register:{request.remote_addr}", 5, 3600):
            problem = "Too many registrations from this address."
        elif not valid_identity(name, email):
            problem = "Invalid username or email."
        elif User.query.filter((User.username == name) | (User.email == email)).first():
            problem = "Username or email already used."
        if problem:
            flash(problem, "error")
        else:
            pending = core.setting("require_approval") == "1"
            user = User(username=name, email=email, password=generate_password_hash(pw),
                        status="pending" if pending else "active",
                        allow_docker=core.setting("default_docker") == "1",
                        allow_lxc=core.setting("default_lxc") == "1",
                        **{k: int(core.setting(f"default_{k}"))
                           for k in ("max_vps", "max_cpu", "max_ram", "max_disk")})
            db.session.add(user)
            db.session.commit()
            core.notify(f"New registration: {name}")
            flash("Account created. " + ("Wait for admin approval." if pending else "Sign in."), "ok")
            return redirect(url_for("auth.login"))
    return render_template("auth.html", mode="register")


@bp.route("/password", methods=["GET", "POST"])
@core.login_required
def password():
    if request.method == "POST":
        old, new = request.form.get("old", ""), request.form.get("password", "")
        problem = password_problem(new)
        if not check_password_hash(g.user.password, old):
            problem = "Current password is wrong."
        elif old == new:
            problem = "Choose a different password."
        if problem:
            flash(problem, "error")
        else:
            g.user.password = generate_password_hash(new)
            g.user.must_change = False
            g.user.session_version += 1  # signs out other sessions
            db.session.commit()
            start_session(g.user)
            core.audit("password changed")
            flash("Password changed.", "ok")
            return redirect(url_for("vps.dashboard"))
    return render_template("auth.html", mode="password")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))