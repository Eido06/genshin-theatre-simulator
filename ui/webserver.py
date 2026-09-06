"""A tiny local-only HTTP harness for the editor UIs.

Stdlib http.server, not Flask. This project has no third-party dependencies --
every module, plus tools/, is pure stdlib -- and taking one so a personal tool
can serve six JSON endpoints would mean a fresh checkout fails with ImportError
before it can even show the menu. The routing sugar Flask would buy is the ~60
lines below.

Contract:
  - binds 127.0.0.1 on an ephemeral port, never 0.0.0.0
  - refuses any request that is not from loopback, and any request whose Host
    header is not localhost (a browser on this machine can be pointed at a
    hostile page that resolves to 127.0.0.1; this server writes files, so it
    checks rather than assumes)
  - serve() blocks until the page posts to a route that returns STOP, then
    returns -- no lingering process
"""

from __future__ import annotations

import json
import mimetypes
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Sentinel a route handler returns (as result["_stop"]) to shut the server down
# once the response has been delivered.
STOP = "_stop"

_LOOPBACK = {"127.0.0.1", "::1"}
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
_MAX_BODY = 8 * 1024 * 1024


class EditorServer:
    """Serve one static directory plus a dict of JSON POST routes.

    routes: {"/api/thing": callable(payload: dict) -> dict}
    """

    def __init__(self, static_dir: str | Path, routes: dict, index: str = "index.html"):
        self.static_dir = Path(static_dir).resolve()
        self.routes = routes
        self.index = index
        self._httpd: ThreadingHTTPServer | None = None

    def serve(self, open_browser: bool = True) -> None:
        handler = _make_handler(self)
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        host, port = self._httpd.socket.getsockname()[:2]
        url = f"http://127.0.0.1:{port}/"
        print(f"  editor running at {url}")
        print("  (close the browser tab and press Ctrl-C here if it doesn't exit on its own)")
        if open_browser:
            threading.Timer(0.25, lambda: webbrowser.open(url)).start()
        try:
            self._httpd.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            print("\n  interrupted")
        finally:
            self._httpd.server_close()
            self._httpd = None

    def stop(self) -> None:
        httpd = self._httpd
        if httpd is not None:
            threading.Thread(target=httpd.shutdown, daemon=True).start()


def _make_handler(app: EditorServer):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TheatreEditor/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass          # the terminal belongs to the launcher, not to access logs

        # -- guards ------------------------------------------------------
        def _local_only(self) -> bool:
            if self.client_address[0] not in _LOOPBACK:
                self._send(403, b"local only", "text/plain")
                return False
            host = (self.headers.get("Host") or "").strip()
            if host.startswith("["):
                host = host.split("]")[0] + "]"
            elif ":" in host:
                host = host.rsplit(":", 1)[0]
            if host not in _ALLOWED_HOSTS:
                self._send(403, b"bad Host header", "text/plain")
                return False
            return True

        # -- plumbing ----------------------------------------------------
        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, obj) -> None:
            self._send(status, json.dumps(obj).encode("utf-8"), "application/json")

        # -- verbs -------------------------------------------------------
        def do_GET(self):
            if not self._local_only():
                return
            rel = self.path.split("?", 1)[0].lstrip("/") or app.index
            target = (app.static_dir / rel).resolve()
            if not target.is_file() or app.static_dir not in target.parents:
                self._send(404, b"not found", "text/plain")
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith(("javascript", "json")):
                ctype += "; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)

        def do_POST(self):
            if not self._local_only():
                return
            route = app.routes.get(self.path.split("?", 1)[0])
            if route is None:
                self._send_json(404, {"error": f"no route {self.path}"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > _MAX_BODY:
                self._send_json(413, {"error": "request body too large"})
                return
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": f"malformed JSON body: {exc}"})
                return
            try:
                result = route(payload) or {}
            except Exception as exc:                      # noqa: BLE001 -- shown in the UI
                import traceback
                self._send_json(400, {"error": f"{type(exc).__name__}: {exc}",
                                      "traceback": traceback.format_exc()})
                return
            stop = bool(result.pop(STOP, False))
            self._send_json(200, result)
            if stop:
                app.stop()

    return Handler
