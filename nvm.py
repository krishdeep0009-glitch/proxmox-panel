from datetime import timedelta
from flask import Flask, g, redirect, request, session, url_for
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash

from config.config import Config
from database.models import db, User, Vps, Note
from panel import core, auth, vps, admin, monitor

csrf = CSRFProtect()


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    db.init_app(app)
    csrf.init_app(app)
    for bp in (auth.bp, vps.bp, admin.bp):
        app.register_blueprint(bp)
    csrf.exempt(admin.heartbeat)  # authenticated by HMAC instead of cookies

    @app.before_request
    def load_user():
        g.user = None
        if request.endpoint in ("static", "admin.heartbeat"):
            return
        app.permanent_session_lifetime = timedelta(minutes=int(core.setting("session_minutes")))
        user = db.session.get(User, session.get("uid", 0))
        if user and user.status == "active" and user.session_version == session.get("sv"):
            g.user = user
            if user.must_change and request.endpoint not in ("auth.password", "auth.logout"):
                return redirect(url_for("auth.password"))

    @app.context_processor
    def inject():
        unread = Note.query.filter_by(user_id=g.user.id, read=False).count() if g.get("user") else 0
        return {"cfg": core.setting, "me": g.get("user"), "unread": unread}

    @app.after_request
    def headers(resp):
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        return resp

    with app.app_context():
        db.create_all()
        if not User.query.first():
            db.session.add(User(username="admin", email="admin@localhost", role="admin",
                                password=generate_password_hash("admin123"), must_change=True,
                                allow_docker=True, allow_lxc=True, max_vps=1000,
                                max_cpu=10000, max_ram=10**8, max_disk=10**8))
        # Jobs do not survive a restart, so mark interrupted ones honestly.
        for v in Vps.query.filter_by(status="deploying"):
            v.status, v.log = "error", v.log + "Panel restarted during deployment.\n"
        db.session.commit()
    monitor.start(app)
    return app


app = create_app()

if __name__ == "__main__":
    app.run("127.0.0.1", 5000)