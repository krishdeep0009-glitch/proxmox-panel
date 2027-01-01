import hashlib, hmac, json, logging, re, secrets, threading, time
from datetime import datetime, timezone

import docker
import psutil
import requests
import yaml
from flask import Flask, abort, jsonify, request
from waitress import serve

with open("/etc/nvm-agent/config.yml") as fh:
    CFG = yaml.safe_load(fh)
IMAGES = {"ubuntu:24.04", "ubuntu:22.04", "debian:12", "alpine:3.22",
          "fedora:42", "rockylinux/rockylinux:9"}
client = docker.from_env()
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16384
nonces, guard, pulls, last_error = {}, threading.Lock(), {}, [""]


def sign(method, path, ts, nonce, body):
    msg = "\n".join([method, path, ts, nonce, hashlib.sha256(body).hexdigest()])
    return hmac.new(CFG["secret"].encode(), msg.encode(), hashlib.sha256).hexdigest()


@app.before_request
def authenticate():
    h = request.headers
    ts, nonce = h.get("X-NVM-Time", ""), h.get("X-NVM-Nonce", "")
    if not ts.isdigit() or abs(time.time() - int(ts)) > 60 or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        abort(401)
    good = sign(request.method, request.path, ts, nonce, request.get_data())
    if h.get("X-NVM-Node") != str(CFG["node_id"]) or not hmac.compare_digest(
            good.encode(), h.get("X-NVM-Sign", "").encode()):
        abort(401)
    with guard:
        for old in [n for n, t in nonces.items() if time.time() - t > 120]:
            del nonces[old]
        if nonce in nonces:
            abort(401)
        nonces[nonce] = time.time()


@app.errorhandler(docker.errors.DockerException)
def docker_error(e):
    last_error[0] = str(e)[:300]
    logging.error("docker: %s", e)
    return jsonify(error=last_error[0]), 500


def container(name):
    if not re.fullmatch(r"nvm-[0-9a-f]{12}", name):
        abort(400)
    c = client.containers.get(name)
    if c.labels.get("nvm.managed") != "1":
        abort(403)
    return c


def limits(data):
    cpu, ram = int(data["cpu"]), int(data["ram"])
    if not (1 <= cpu <= 256 and ram >= 128):
        abort(400)
    return {"cpu_period": 100000, "cpu_quota": cpu * 100000,
            "mem_limit": f"{ram}m", "memswap_limit": f"{ram}m"}


def pull(image):
    try:
        client.images.pull(image)
        pulls.pop(image, None)
    except Exception as e:
        pulls[image] = str(e)[:300]


@app.get("/v1/ping")
def ping():
    client.ping()
    return jsonify(ok=True)


@app.post("/v1/containers")
def create():
    d = request.get_json()
    name, image, host = d.get("name", ""), d.get("image"), d.get("hostname", "")
    if (image not in IMAGES or not re.fullmatch(r"nvm-[0-9a-f]{12}", name)
            or not re.fullmatch(r"[a-z0-9-]{1,63}", host)):
        abort(400)
    try:
        client.images.get(image)
    except docker.errors.ImageNotFound:
        # Pull in the background so tunnel requests never time out.
        error = pulls.get(image)
        if error:
            pulls.pop(image)
            return jsonify(error=error), 500
        if image not in pulls:
            pulls[image] = ""
            threading.Thread(target=pull, args=(image,), daemon=True).start()
        return jsonify(pending=True)
    try:
        container(name).start()
    except docker.errors.NotFound:
        if not client.networks.list(names=["^nvm$"]):
            client.networks.create("nvm", driver="bridge", options={
                "com.docker.network.bridge.enable_icc": "false"})
        client.containers.run(
            image, ["tail", "-f", "/dev/null"], name=name, hostname=host, detach=True, init=True,
            network="nvm", labels={"nvm.managed": "1"}, pids_limit=512,
            security_opt=["no-new-privileges"], restart_policy={"Name": "unless-stopped"},
            **limits(d))
    return jsonify(ok=True)


@app.post("/v1/containers/<name>/action")
def action(name):
    d = request.get_json()
    act = d.get("action")
    try:
        c = container(name)
    except docker.errors.NotFound:
        if act == "delete":
            return jsonify(ok=True)
        raise
    if act == "start":
        c.start()
    elif act == "stop":
        c.stop(timeout=10)
    elif act == "restart":
        c.restart(timeout=10)
    elif act == "kill":
        if c.status == "running":
            c.kill()
    elif act == "delete":
        c.remove(force=True, v=True)
    elif act == "update":
        c.update(**limits(d))
    else:
        abort(400)
    return jsonify(ok=True)


@app.get("/v1/containers/<name>")
def stats(name):
    c = container(name)
    out = {"status": "running" if c.status == "running" else "stopped",
           "cpu_pct": 0, "ram_mb": 0, "net_in": 0, "net_out": 0, "uptime": 0}
    if c.status == "running":
        s = c.stats(stream=False)
        cpu, pre = s["cpu_stats"], s["precpu_stats"]
        used = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        total = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
        cores = c.attrs["HostConfig"]["CpuQuota"] / 100000 or 1
        if total > 0:
            out["cpu_pct"] = round(used / total * cpu["online_cpus"] / cores * 100, 1)
        mem = s["memory_stats"]
        out["ram_mb"] = (mem["usage"] - mem.get("stats", {}).get("inactive_file", 0)) // 1048576
        for net in s.get("networks", {}).values():
            out["net_in"] += net["rx_bytes"]
            out["net_out"] += net["tx_bytes"]
        started = datetime.fromisoformat(c.attrs["State"]["StartedAt"][:19]).replace(tzinfo=timezone.utc)
        out["uptime"] = int(time.time() - started.timestamp())
    return jsonify(out)


@app.get("/v1/containers/<name>/logs")
def logs(name):
    return jsonify(logs=container(name).logs(tail=200).decode(errors="replace"))


def heartbeat():
    path = "/api/agent/heartbeat"
    while True:
        try:
            try:
                count = len(client.containers.list(filters={"label": "nvm.managed=1"}))
                error = last_error[0]
                last_error[0] = ""
            except Exception as e:
                count, error = 0, f"Docker not responding: {e}"[:300]
            body = json.dumps({"cpu_pct": psutil.cpu_percent(1), "containers": count, "error": error,
                               "ram_pct": psutil.virtual_memory().percent,
                               "disk_pct": psutil.disk_usage("/").percent}).encode()
            ts, nonce = str(int(time.time())), secrets.token_hex(16)
            r = requests.post(CFG["panel_url"].rstrip("/") + path, data=body, timeout=15, headers={
                "Content-Type": "application/json", "X-NVM-Node": str(CFG["node_id"]),
                "X-NVM-Time": ts, "X-NVM-Nonce": nonce,
                "X-NVM-Sign": sign("POST", path, ts, nonce, body)})
            r.raise_for_status()
        except Exception as e:
            logging.warning("heartbeat failed: %s", e)
        time.sleep(30)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    threading.Thread(target=heartbeat, daemon=True).start()
    host, port = CFG.get("listen", "127.0.0.1:8700").rsplit(":", 1)
    serve(app, host=host, port=int(port), threads=8)