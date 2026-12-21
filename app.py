"""DevOps Pulse: a standalone, dependency-free HTTP service for a deployment lab."""
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import urlparse
import json
import os

START = monotonic()
VERSION = os.getenv("APP_VERSION", "1.0.0")
ENVIRONMENT = os.getenv("APP_ENV", "development")
PORT = int(os.getenv("PORT", "8080"))
PAGE = Path(__file__).with_name("index.html").read_bytes()
LOCK = Lock()
COUNTS = {"requests": 0, "successful": 0, "errors": 0}
EVENTS = deque(maxlen=15)


def record(method, path, code, duration_ms):
    event = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "method": method, "path": path, "status": code,
        "ms": round(duration_ms, 1),
    }
    with LOCK:
        COUNTS["requests"] += 1
        COUNTS["successful" if code < 400 else "errors"] += 1
        EVENTS.appendleft(event)
    print(json.dumps({"event": "http_request", **event}), flush=True)


def snapshot():
    with LOCK:
        return {
            "service": "DevOps Pulse", "status": "healthy",
            "version": VERSION, "environment": ENVIRONMENT,
            "uptimeSeconds": int(monotonic() - START),
            "metrics": dict(COUNTS), "recent": list(EVENTS),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_payload(self, payload, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, value, code=200):
        self.send_payload(json.dumps(value).encode(), "application/json; charset=utf-8", code)

    def do_GET(self):
        start = monotonic()
        path = urlparse(self.path).path.rstrip("/") or "/"
        # Recognize suffixes to support a gateway's endpoint path prefix.
        if path.endswith("/api/status"):
            self.send_json(snapshot())
            return  # Dashboard polling does not inflate exercise metrics.
        if path.endswith("/health"):
            self.send_json({"status": "healthy"})
            route, code = "/health", 200
        elif path.endswith("/version"):
            self.send_json({"version": VERSION})
            route, code = "/version", 200
        elif path.endswith("/api/simulate-error"):
            self.send_json({"status": "simulated_error", "message": "Intentional lab response; service remains healthy."}, 503)
            route, code = "/api/simulate-error", 503
        elif path == "/" or "/" not in path.strip("/"):
            self.send_payload(PAGE, "text/html; charset=utf-8")
            route, code = "/", 200
        else:
            self.send_json({"error": "Not found"}, 404)
            route, code = "/unknown", 404
        record("GET", route, code, (monotonic() - start) * 1000)


if __name__ == "__main__":
    print(f"DevOps Pulse {VERSION} listening on 0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
