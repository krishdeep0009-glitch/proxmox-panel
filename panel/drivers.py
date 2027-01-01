"""Real infrastructure calls. Docker goes through the node agent, LXC through Proxmox."""
import json
import re
import secrets
import time
from urllib.parse import urlparse

import requests
from proxmoxer import ProxmoxAPI

from database.models import db
from panel import core

DOCKER_IMAGES = ["ubuntu:24.04", "ubuntu:22.04", "debian:12", "alpine:3.22",
                 "fedora:42", "rockylinux/rockylinux:9"]


class DockerDriver:
    def __init__(self, node):
        self.node = node

    def call(self, method, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        headers = core.signed_headers(self.node.id, core.decrypt(self.node.secret), method, path, body)
        r = requests.request(method, self.node.url.rstrip("/") + path, data=body,
                             headers=headers, timeout=60, allow_redirects=False)
        if r.status_code >= 300:
            raise RuntimeError(f"Agent HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def create(self, v, log):
        name = f"nvm-{v.uid}"
        v.ref = name
        db.session.commit()
        log(30, "Requesting container from node agent")
        for _ in range(180):
            res = self.call("POST", "/v1/containers", {
                "name": name, "image": v.image, "hostname": v.hostname,
                "cpu": v.cpu, "ram": v.ram})
            if not res.get("pending"):
                return log(90, "Container running")
            log(50, "Node is downloading the image")
            time.sleep(5)
        raise RuntimeError("Image download timed out")

    def action(self, v, action, **extra):
        self.call("POST", f"/v1/containers/{v.ref}/action", {"action": action, **extra})

    def destroy(self, v):
        if v.ref:
            self.action(v, "delete")

    def resize(self, v):
        self.action(v, "update", cpu=v.cpu, ram=v.ram)

    def autostart(self, v, enabled):
        pass  # Docker's unless-stopped policy keeps stopped containers stopped

    def stats(self, v):
        return self.call("GET", f"/v1/containers/{v.ref}")


class ProxmoxDriver:
    def __init__(self, node):
        o, url = node.options, urlparse(node.url)
        user, token = o["token_id"].split("!", 1)
        self.api = ProxmoxAPI(url.hostname, port=url.port or 443, user=user, token_name=token,
                              token_value=core.decrypt(node.secret),
                              verify_ssl=o.get("verify_tls", True), timeout=30)
        self.pve = self.api.nodes(o["pve_node"])
        self.o = o

    def wait(self, upid):
        for _ in range(600):
            t = self.pve.tasks(upid).status.get()
            if t["status"] == "stopped":
                if t.get("exitstatus") != "OK" and not str(t.get("exitstatus")).startswith("WARNINGS"):
                    raise RuntimeError(f"Proxmox task failed: {t.get('exitstatus')}")
                return
            time.sleep(1)
        raise RuntimeError("Proxmox task timed out")

    def ct(self, v):
        """Return the container only if it carries this VPS's marker."""
        if not re.fullmatch(r"\d+", v.ref or ""):
            raise RuntimeError("No container is attached to this VPS")
        ct = self.pve.lxc(v.ref)
        if f"nvm-vps-{v.uid}" not in ct.config.get().get("description", ""):
            raise RuntimeError("Ownership marker mismatch; refusing to touch this container")
        return ct

    def templates(self):
        items = self.pve.storage(self.o["template_storage"]).content.get(content="vztmpl")
        return sorted(i["volid"] for i in items)

    def create(self, v, log):
        vmid = v.ref or str(self.api.cluster.nextid.get())
        password = secrets.token_urlsafe(15)
        net = f"name=eth0,bridge={self.o['bridge']},firewall=1,ip={v.ip}"
        if v.gateway and v.ip != "dhcp":
            net += f",gw={v.gateway}"
        log(20, f"Creating LXC {vmid}")
        upid = self.pve.lxc.post(
            vmid=vmid, ostemplate=v.image, hostname=v.hostname, cores=v.cpu, memory=v.ram,
            swap=v.swap, rootfs=f"{self.o['storage']}:{v.disk}", net0=net, unprivileged=1,
            onboot=1, password=password, description=f"nvm-vps-{v.uid}")
        v.ref, v.root_password = vmid, core.encrypt(password)
        db.session.commit()
        self.wait(upid)
        log(75, "Starting container")
        self.wait(self.pve.lxc(vmid).status.start.post())

    def action(self, v, action):
        ct = self.ct(v)
        running = ct.status.current.get()["status"] == "running"
        if (action == "start" and running) or (action in ("stop", "kill") and not running):
            return
        if action == "start":
            self.wait(ct.status.start.post())
        elif action == "stop":
            self.wait(ct.status.shutdown.post(forceStop=1, timeout=30))
        elif action == "kill":
            self.wait(ct.status.stop.post())
        elif action == "restart":
            self.wait(ct.status.reboot.post())

    def destroy(self, v):
        if not v.ref:
            return
        if not any(str(c["vmid"]) == v.ref for c in self.pve.lxc.get()):
            return
        self.action(v, "kill")
        self.wait(self.ct(v).delete(purge=1))

    def resize(self, v):
        self.ct(v).config.put(cores=v.cpu, memory=v.ram)

    def autostart(self, v, enabled):
        self.ct(v).config.put(onboot=int(enabled))

    def stats(self, v):
        s = self.ct(v).status.current.get()
        return {"status": "running" if s["status"] == "running" else "stopped",
                "cpu_pct": round(s.get("cpu", 0) * 100, 1),
                "ram_mb": s.get("mem", 0) // 1048576,
                "disk_gb": round(s.get("disk", 0) / 1073741824, 2),
                "net_in": s.get("netin", 0), "net_out": s.get("netout", 0),
                "uptime": s.get("uptime", 0)}

    def node_stats(self):
        s = self.pve.status.get()
        d = self.pve.storage(self.o["storage"]).status.get()
        return {"cpu_pct": round(s["cpu"] * 100, 1),
                "ram_pct": round(100 * s["memory"]["used"] / s["memory"]["total"], 1),
                "disk_pct": round(100 * d["used"] / max(d["total"], 1), 1)}


def driver(node):
    return DockerDriver(node) if node.type == "docker" else ProxmoxDriver(node)