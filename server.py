"""Serve the OptimizeMe dashboard on the local Mac."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

from app_monitor import AppHistory, cpu_usage, workspace
import controller
from benchmark import burn
from controller import battery

ROOT = Path(__file__).resolve().parent
FROZEN = getattr(sys, "frozen", False)
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}
INTERVAL = 15


class Dashboard:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.histories = {}
        self.snapshot = {"apps": [], "sampled_at": None, "error": None}
        self.demo = None
        self.demo_summary = {}
        self.demo_status = "idle"

    def collect(self):
        while not self.stop.is_set():
            try:
                apps = json.loads(workspace())
                usage = cpu_usage()
                on_battery, charge = battery()
                now = time.monotonic()
                readings = []
                for app in apps:
                    pid = app["pid"]
                    if pid not in usage:
                        continue
                    key = (pid, app["launched"])
                    history = self.histories.setdefault(key, AppHistory(now))
                    flagged = history.observe(usage[pid], app["active"], now, 300, 25)
                    readings.append({
                        **app, "cpu": usage[pid],
                        "idle_seconds": int(now - history.last_active),
                        "baseline": round(history.mean, 1) if history.samples >= 4 else None,
                        "flagged": flagged,
                    })
                keys = {(app["pid"], app["launched"]) for app in readings}
                self.histories = {key: self.histories[key] for key in keys}
                with self.lock:
                    self.snapshot = {
                        "apps": sorted(readings, key=lambda app: (-app["flagged"], -app["cpu"])),
                        "sampled_at": time.time(), "error": None,
                        "on_battery": on_battery, "battery_percent": charge,
                        "load_per_core": round(os.getloadavg()[0] / (os.cpu_count() or 1), 2),
                    }
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                with self.lock:
                    self.snapshot = {"apps": [], "sampled_at": None, "error": str(exc)}
            self.stop.wait(INTERVAL)

    def run_demo(self, policy):
        with self.lock:
            if self.demo is not None:
                return "A demo is already running."
            entry = "--demo-controller" if FROZEN else "controller.py"
            command = [sys.executable, entry, str(ROOT / "example-jobs.json"), "--policy", policy]
            if policy == "learned":
                if not (ROOT / "model.json").is_file():
                    return "The LinUCB model is unavailable in this build. Choose another policy."
                command.extend(["--model", str(ROOT / "model.json")])
            self.demo = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True)
            self.demo_summary = {}
            self.demo_status = "running"
            threading.Thread(target=self.read_demo, args=(self.demo,), daemon=True).start()
        return None

    def read_demo(self, process):
        with process.stdout as output:
            for line in output:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    fields = ("profile", "worker_limit", "completed", "failed", "elapsed_seconds")
                    with self.lock:
                        self.demo_summary.update({key: event[key] for key in fields if key in event})
        status = process.wait()
        with self.lock:
            self.demo = None
            self.demo_status = "completed" if status == 0 else "failed"


class Handler(BaseHTTPRequestHandler):
    def send_content(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.send_content(status, json.dumps(data).encode(), "application/json")

    def valid_host(self):
        return self.headers.get("Host") == self.server.authority

    def do_GET(self):
        if not self.valid_host():
            return self.send_json(403, {"error": "Use the local dashboard URL."})
        if self.path in ASSETS:
            name, content_type = ASSETS[self.path]
            return self.send_content(200, (ROOT / "web" / name).read_bytes(), content_type)
        if self.path == "/api/status":
            dashboard = self.server.dashboard
            with dashboard.lock:
                state = {**dashboard.snapshot, "demo_status": dashboard.demo_status,
                         "demo_summary": dict(dashboard.demo_summary),
                         "learned_available": (ROOT / "model.json").is_file(),
                         "token": self.server.token}
            return self.send_json(200, state)
        return self.send_json(404, {"error": "Page not found."})

    def do_POST(self):
        if (not self.valid_host() or self.headers.get("Origin") != self.server.url
                or not secrets.compare_digest(self.headers.get("X-OptimizeMe-Token", ""),
                                              self.server.token)):
            return self.send_json(403, {"error": "Request must come from the local dashboard."})
        dashboard = self.server.dashboard
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 1024:
                raise ValueError()
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError()
            if self.path == "/api/shutdown":
                self.send_json(200, {})
                self.server.shutdown()
                return
            if self.path == "/api/demo":
                policy = payload.get("policy")
                if policy not in ("fixed", "rules", "learned"):
                    raise ValueError()
                error = dashboard.run_demo(policy)
                return self.send_json(409, {"error": error}) if error else self.send_json(202, {})
            if self.path == "/api/quit":
                pid, launched = payload.get("pid"), payload.get("launched")
                with dashboard.lock:
                    eligible = any(app["pid"] == pid and app["launched"] == launched
                                   and app["flagged"] for app in dashboard.snapshot["apps"])
                if not eligible:
                    return self.send_json(409, {"error": "This app no longer has an active alert."})
                outcome = workspace(int(pid), float(launched))
                if outcome == "requested":
                    return self.send_json(202, {"message": "Quit requested. Check the app for any save prompt."})
                return self.send_json(409, {"error": "The app is active, closed, or declined the request."})
        except (ValueError, TypeError):
            return self.send_json(400, {"error": "Invalid request."})
        except (OSError, subprocess.SubprocessError):
            return self.send_json(503, {"error": "macOS could not complete the request."})
        return self.send_json(404, {"error": "Endpoint not found."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0 if FROZEN else 8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("The dashboard requires macOS.")
    dashboard = Dashboard()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.authority = f"127.0.0.1:{server.server_port}"
        server.url = f"http://{server.authority}"
        server.dashboard = dashboard
        server.token = secrets.token_hex(24)
        threading.Thread(target=dashboard.collect, daemon=True).start()
        print(f"OptimizeMe is running at {server.url}", flush=True)
        if not args.no_browser:
            webbrowser.open(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            dashboard.stop.set()
            with dashboard.lock:
                if dashboard.demo is not None:
                    dashboard.demo.send_signal(signal.SIGINT)


def run_packaged_demo():
    # Replace the source manifest's Python commands with bundled worker entry points.
    _, _, manifest, *options = sys.argv
    jobs = json.loads(Path(manifest).read_text())
    with tempfile.TemporaryDirectory(prefix="optimizeme-") as directory:
        packaged_manifest = Path(directory) / "jobs.json"
        packaged_manifest.write_text(json.dumps([
            [sys.executable, "--demo-burn", job[-1]] for job in jobs
        ]))
        sys.argv = [sys.argv[0], str(packaged_manifest), *options]
        return controller.main()


if __name__ == "__main__":
    if FROZEN and sys.argv[1:2] == ["--demo-burn"]:
        burn(int(sys.argv[2]))
    elif FROZEN and sys.argv[1:2] == ["--demo-controller"]:
        sys.exit(run_packaged_demo())
    else:
        main()
