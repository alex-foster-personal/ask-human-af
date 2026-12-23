"""HTTP API and page. Listens on loopback only."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .store import ApiError, Store

BIND = "127.0.0.1"
CSRF_HEADER = "X-Ask-Human"
IDENTITY_HEADER = "Tailscale-User-Login"
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded")
LOCAL_NAMES = ("127.0.0.1", "localhost")
MAX_BODY = 64 * 1024
PAGE = Path(__file__).with_name("page.html")
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def make_server(store: Store, port: int, allowed_logins: frozenset[str]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _authorize(self) -> None:
            """A proxied request needs a listed login. A direct one must use a loopback host name, so that
            another web site cannot reach the queue by pointing its own DNS name at 127.0.0.1."""
            login = self.headers.get(IDENTITY_HEADER)
            if login is not None or any(h in self.headers for h in PROXY_HEADERS):
                if login not in allowed_logins:
                    raise ApiError(403, "proxied request without a login listed in [server] allowed_logins")
            elif (self.headers.get("Host") or "").rsplit(":", 1)[0] not in LOCAL_NAMES:
                raise ApiError(403, "direct requests must use 127.0.0.1 or localhost as the host name")

        def _body(self) -> dict:
            if self.headers.get(CSRF_HEADER) != "1":
                raise ApiError(403, f"POST requires the header {CSRF_HEADER}: 1")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= MAX_BODY:
                    raise ApiError(413, f"body is limited to {MAX_BODY} bytes")
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError as err:
                raise ApiError(400, "body must be JSON") from err
            if not isinstance(body, dict):
                raise ApiError(400, "body must be a JSON object")
            return body

        def _route(self) -> None:
            self._authorize()
            url = urlsplit(self.path)
            parts = [p for p in url.path.split("/") if p]
            body = self._body() if self.command == "POST" else {}
            match (self.command, parts):
                case ("GET", []):
                    return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                case ("GET", ["api", "requests"]):
                    status, out = 200, store.list(parse_qs(url.query).get("status", [None])[0])
                case ("POST", ["api", "requests"]):
                    status, out = 201, store.create(body)
                case ("GET", ["api", "requests", card_id]):
                    status, out = 200, store.get(card_id)
                case ("POST", ["api", "requests", card_id, "pickup"]):
                    status, out = 200, store.pickup(card_id)
                case ("POST", ["api", "requests", card_id, action]):
                    status, out = 200, store.transition(card_id, action, body)
                case _:
                    raise ApiError(404, "no such route")
            self._send(status, json.dumps(out).encode(), "application/json")

        def _handle(self) -> None:
            try:
                self._route()
            except ApiError as err:
                self._send(err.status, json.dumps({"error": str(err)}).encode(), "application/json")
            except Exception as err:
                print(f"[ERROR] {self.command} {urlsplit(self.path).path}: {err!r}", flush=True)
                self._send(500, b'{"error": "server error, see the server log"}', "application/json")

        do_GET = do_POST = _handle

    return ThreadingHTTPServer((BIND, port), Handler)
