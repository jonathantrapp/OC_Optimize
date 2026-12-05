"""A read-only dashboard with local assets and no external connections."""

import json
import re
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from .hwreport import summary as hardware_summary
from .report import snapshot
from .store import Journal, connect

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class Dashboard(BaseHTTPRequestHandler):
    def __init__(self, *args, database, **kwargs):
        self.database = database
        super().__init__(*args, **kwargs)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, content_type = ASSETS[url.path]
            self.send(200, content_type, files("oc_optimize").joinpath("static", name).read_bytes())
            return
        if url.path != "/api/experiment":
            self.send(404, "text/plain", b"Unknown path")
            return
        params = parse_qs(url.query)
        try:
            run_id = params.get("id", [None])[0]
            trial_id = params.get("trial", [None])[0]
            if run_id and not re.fullmatch(r"[0-9a-f]{32}", run_id):
                raise ValueError("Invalid experiment identifier")
            if trial_id and not re.fullmatch(r"[0-9]{1,18}", trial_id):
                raise ValueError("Invalid trial identifier")
            with connect(self.database, readonly=True) as connection:
                connection.execute("BEGIN")
                journal = Journal(connection)
                data = snapshot(journal, run_id, int(trial_id) if trial_id else None)
                data["hardware_trials"] = journal.hardware_trials()
                data["hardware"] = hardware_summary(connection)
            self.send_json(200, data)
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})

    def send_json(self, status, data):
        self.send(status, "application/json", json.dumps(data, allow_nan=False).encode())

    def send(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)


def serve(database, host, port):
    if host not in {"127.0.0.1", "localhost", "0.0.0.0"}:
        raise ValueError("Dashboard host must be 127.0.0.1, localhost or 0.0.0.0")
    if not 1 <= port <= 65535:
        raise ValueError("Dashboard port must be in [1, 65535]")
    with ThreadingHTTPServer((host, port), partial(Dashboard, database=database)) as server:
        print(f"Dashboard listening on http://{host}:{port}", flush=True)
        server.serve_forever()
