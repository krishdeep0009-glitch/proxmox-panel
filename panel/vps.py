import threading
from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from database.models import db, Audit, Node, Note, Vps
from panel import core
from panel.drivers import driver

bp = Blueprint("vps", __name__)


def owned(vps_id):
    v = db.get_or_404(Vps, vps_id)
    if g.user.role != "admin" and v.user_id != g.user.id:
        abort(404)
    return v


def run_job(app, vps_id, reinstall):
    """Background create/reinstall. Caller must already hold the VPS lock."""
    with app.app_context():
        try:
            v = db.session.get(Vps, vps_id)

            def log(pct, text):
                v.progress, v.log = pct, v.log + text + "\n"
                db.session.commit()

            try:
                d = driver(v.node)
                if reinstall:
                    log(10, "Removing old system")
                    d.destroy(v)
                d.create(v, log)
                v.status = "running"
                log(100, "Deployment complete")
                core.notify(f"VPS {v.hostname} {'reinstalled' if reinstall else 'deployed'}", v.user_id)
            except Exception as e:
                db.session.rollback()
                app.logger.exception("deployment failed")
                v.status = "error"
                log(v.progress, f"ERROR: {str(e)[:500]}")
                core.notify(f"Deployment of {v.hostname} failed", v.user_id)
        finally:
            core.vps_locks[vps_id].release()


def start_job(v, reinstall=False):
    if not core.vps_locks[v.id].acquire(blocking=False):
        return False
    v.status, v.progress, v.log = "deploying", 5, "Queued\n"
    db.session.commit()
    threading.Thread(target=run_job, daemon=True,
                     args=(current_app._get_current_object(), v.id, reinstall)).start()
    return True


@bp.get("/")
@core.login_required
def dashboard():
    is_admin = g.user.role == "admin"
    query = Vps.query if is_admin else Vps.query.filter_by(user_id=g.user.id)
    items = query.all()
    term = request.args.get("q", "").strip()
    listing = query.filter(Vps.hostname.contains(term)) if term else query
    page = listing.order_by(Vps.id.desc()).paginate(per_page=15, error_out=False)
    counts = {"Total VPS": len(items),
              "Running": sum(v.status == "running" and not v.suspended for v in items),
              "Stopped": sum(v.status == "stopped" and not v.suspended for v in items),
              "Suspended": sum(v.suspended for v in items),
              "CPU cores allocated": sum(v.cpu for v in items),
              "RAM MB allocated": sum(v.ram for v in items),
              "Disk GB allocated": sum(v.disk for v in items)}
    if is_admin:
        nodes = Node.query.all()
        counts.update({"Nodes": len(nodes), "Online nodes": sum(n.online for n in nodes),
                       "Offline nodes": sum(not n.online for n in nodes)})
        for label, attr in (("CPU free", "cpu"), ("RAM MB free", "ram"), ("Disk GB free", "disk")):
            counts[label] = (sum(getattr(n, f"max_{attr}") for n in nodes)
                             - sum(getattr(v, attr) for v in items))
    activity = Audit.query if is_admin else Audit.query.filter_by(user_id=g.user.id)
    notes = Note.query.filter_by(user_id=g.user.id).order_by(Note.id.desc()).limit(10).all()
    return render_template("dashboard.html", counts=counts, page=page, q=term, notes=notes,
                           activity=activity.order_by(Audit.id.desc()).limit(10).all())


@bp.post("/notifications/read")
@core.login_required
def read_notes():
    Note.query.filter_by(user_id=g.user.id).update({"read": True})
    db.session.commit()
    return redirect(url_for("vps.dashboard"))


@bp.get("/vps/<int:vps_id>")
@core.login_required
def detail(vps_id):
    v = owned(vps_id)
    password = core.decrypt(v.root_password) if v.root_password else ""
    images = [v.image]
    logs = Audit.query.filter(Audit.action.endswith(f"[{v.uid}]"))
    return render_template("vps.html", v=v, password=password, images=images,
                           logs=logs.order_by(Audit.id.desc()).limit(20).all())


@bp.get("/vps/<int:vps_id>/status")
@core.login_required
def status(vps_id):
    v = owned(vps_id)
    data = {"status": v.status, "progress": v.progress, "log": v.log}
    if v.status in ("running", "stopped"):
        try:
            live = driver(v.node).stats(v)
            data.update(live)
            v.status = live["status"]
            db.session.commit()
        except Exception:
            current_app.logger.exception("stats failed")
            data["error"] = "Node is not reachable"
    return jsonify(data)


@bp.get("/vps/<int:vps_id>/logs")
@core.login_required
def container_logs(vps_id):
    v = owned(vps_id)
    if v.node.type != "docker":
        abort(404)
    try:
        text = driver(v.node).call("GET", f"/v1/containers/{v.ref}/logs")["logs"]
    except Exception:
        text = "Logs are unavailable."
    return text, 200, {"Content-Type": "text/plain; charset=utf-8"}


@bp.post("/vps/<int:vps_id>/action")
@core.login_required
def action(vps_id):
    v = owned(vps_id)
    act = request.form.get("action")
    is_admin = g.user.role == "admin"
    if act not in ("start", "stop", "restart", "kill", "reinstall",
                   "suspend", "unsuspend", "delete"):
        abort(400)
    if act in ("suspend", "unsuspend", "delete") and not is_admin:
        abort(403)
    back = redirect(url_for("vps.detail", vps_id=v.id))
    if v.suspended and act in ("start", "restart", "reinstall"):
        flash("This VPS is suspended.", "error")
        return back
    if act == "reinstall":
        core.audit(f"reinstall [{v.uid}]")
        if not start_job(v, reinstall=True):
            flash("Another operation is running.", "error")
        return back
    if not core.vps_locks[v.id].acquire(blocking=False):
        flash("Another operation is running.", "error")
        return back
    try:
        d = driver(v.node)
        if act == "delete":
            d.destroy(v)
            core.audit(f"delete {v.hostname} [{v.uid}]")
            db.session.delete(v)
            db.session.commit()
            flash("VPS deleted.", "ok")
            return redirect(url_for("vps.dashboard"))
        if act == "suspend":
            v.suspended = True  # block the user first, even if the node is down
            db.session.commit()
            d.autostart(v, False)
            d.action(v, "stop")
            v.status = "stopped"
            core.notify(f"VPS {v.hostname} suspended", v.user_id)
        elif act == "unsuspend":
            if v.expires_at and v.expires_at < core_now():
                raise ValueError("Extend the expiration date first")
            d.autostart(v, True)
            v.suspended = False
        else:
            d.action(v, act)
            v.status = "running" if act in ("start", "restart") else "stopped"
            if act == "restart":
                core.notify(f"VPS {v.hostname} restarted", v.user_id)
        db.session.commit()
        core.audit(f"{act} [{v.uid}]")
        flash(f"{act.title()} completed.", "ok")
    except Exception as e:
        db.session.rollback()
        current_app.logger.exception("action failed")
        flash(str(e)[:200] if is_admin else "Operation failed. Contact your administrator.", "error")
    finally:
        core.vps_locks[vps_id].release()
    return back


def core_now():
    from database.models import now
    return now()