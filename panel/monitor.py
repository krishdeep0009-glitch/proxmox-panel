import threading
import time
from datetime import timedelta

from database.models import db, Node, Vps, now
from panel import core
from panel.drivers import driver


def tick(app):
    for n in Node.query.all():
        if n.type == "proxmox":
            try:
                n.stats, n.last_seen, n.error = driver(n).node_stats(), now(), ""
            except Exception as e:
                n.error = str(e)[:300]
        if n.online != n.was_online:
            n.was_online = n.online
            core.notify(f"Node {n.name} is {'online' if n.online else 'offline'}")
        db.session.commit()

    for v in Vps.query.filter(Vps.status != "deploying").all():
        if v.expires_at and not v.warned and now() < v.expires_at < now() + timedelta(days=3):
            v.warned = True
            core.notify(f"VPS {v.hostname} expires soon", v.user_id)
        if v.expires_at and v.expires_at < now() and not v.suspended:
            v.suspended = True
            core.notify(f"VPS {v.hostname} expired and was suspended", v.user_id)
        db.session.commit()
        if v.suspended and v.status == "running":
            if core.vps_locks[v.id].acquire(blocking=False):
                try:
                    d = driver(v.node)
                    d.autostart(v, False)
                    d.action(v, "stop")
                    v.status = "stopped"
                    db.session.commit()
                except Exception:
                    app.logger.exception("could not stop suspended VPS; will retry")
                finally:
                    core.vps_locks[v.id].release()


def start(app):
    def loop():
        while True:
            time.sleep(30)
            with app.app_context():
                try:
                    tick(app)
                except Exception:
                    app.logger.exception("monitor error")
    threading.Thread(target=loop, daemon=True).start()