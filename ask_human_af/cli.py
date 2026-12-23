"""Command line for agents and people."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.fernet import Fernet

from .config import Config, ConfigError
from .server import BIND, CSRF_HEADER, make_server
from .store import CONTROL, DEFAULT_EXPIRES_H, STATUSES, Store

EXIT_ERROR, EXIT_USAGE, EXIT_REFUSED, EXIT_TIMEOUT, EXIT_NO_ANSWER = 1, 2, 3, 4, 5
SESSION_ENV = (("claude-code", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_THREAD_ID"), ("codex", "CODEX_SESSION_ID"))
# No environment proxy: codes and replies go straight to the queue.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerDown(Exception):
    pass


class Refused(Exception):
    pass


def api(base: str, method: str, path: str, body: dict | None = None):
    data = json.dumps(body or {}).encode() if method == "POST" else None
    req = urllib.request.Request(base + path, method=method, data=data,
                                 headers={"Content-Type": "application/json", CSRF_HEADER: "1"})
    try:
        with OPENER.open(req, timeout=15) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as err:
        detail = err.read().decode(errors="replace")[:300]
        if err.code in (502, 503, 504):
            raise ServerDown(f"HTTP {err.code}") from err
        raise Refused(f"HTTP {err.code}: {detail}") from err
    except (urllib.error.URLError, ConnectionError, TimeoutError) as err:
        raise ServerDown(str(err)) from err


def card_path(card_id: str) -> str:
    """The id is typed by the caller, so it must stay one path segment."""
    return "/api/requests/" + urllib.parse.quote(card_id, safe="")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ask-human-af", description="Ask a person for a sign-in, approval or reply.")
    ap.add_argument("--config", help="path to the TOML config (default: $ASK_HUMAN_AF_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-key", help="create the encryption key at [server] key_file")
    sub.add_parser("serve", help="run the queue page and API")

    rq = sub.add_parser("request", help="queue a request and print its id")
    rq.add_argument("--requester", required=True, help="which agent or job is asking")
    rq.add_argument("--title", required=True)
    rq.add_argument("--why", required=True, help="why you are blocked, the person has no other context")
    rq.add_argument("--url", help="the exact page where the person acts")
    rq.add_argument("--command", help="one-line command to show with a copy button (never run by this tool)")
    rq.add_argument("--code", help="code to show the person, encrypted at rest")
    rq.add_argument("--approval", action="store_true", help="yes or no: the card shows Approve and Decline")
    rq.add_argument("--needs-response", action="store_true", help="the card cannot be closed without a reply")
    rq.add_argument("--response-label", help="hint shown in the reply box")
    rq.add_argument("--expires-in-h", type=int, default=DEFAULT_EXPIRES_H)
    secret = rq.add_mutually_exclusive_group()
    secret.add_argument("--secret", dest="secret", action="store_true", default=None,
                        help="the reply is a credential and can be read once (default: guessed from the text)")
    secret.add_argument("--not-secret", dest="secret", action="store_false")
    rq.add_argument("--harness", help="claude-code or codex, for the resume command (default: from environment)")
    rq.add_argument("--session", help="agent session id (default: from environment)")

    sub.add_parser("list", help="one line per card").add_argument("--status", choices=STATUSES)
    for name, about in (("get", "print one card as JSON"), ("approve", "approve an approval request"),
                        ("decline", "decline an approval request"), ("done", "close a card that needs no reply"),
                        ("dismiss", "withdraw or dismiss a card")):
        sub.add_parser(name, help=about).add_argument("id")
    rs = sub.add_parser("respond", help="send a reply")
    rs.add_argument("id")
    rs.add_argument("--text", required=True)
    wt = sub.add_parser("wait", help="block until the card is handled and print the reply")
    wt.add_argument("id")
    wt.add_argument("--timeout-s", type=int, required=True)
    wt.add_argument("--poll-s", type=float, default=5)
    return ap


def init_key(config: Config) -> int:
    path = config.key_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"[ERROR] {path} already exists; a new key could not read the stored cards", file=sys.stderr)
        return EXIT_ERROR
    with os.fdopen(fd, "wb") as handle:
        handle.write(Fernet.generate_key())
    print(f"[OK] key written to {path}")
    return 0


def serve(config: Config) -> int:
    cfg = config.server()
    try:
        fernet = Fernet(cfg.key_file.read_bytes().strip())
    except (OSError, ValueError) as err:
        raise ConfigError(f"cannot use key_file {cfg.key_file}: {err} (run `ask-human-af init-key`)") from err
    server = make_server(Store(cfg.data_dir, fernet, cfg.retain_hours), cfg.port, cfg.allowed_logins)
    print(f"[start] http://{BIND}:{server.server_port} data={cfg.data_dir}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def wait(base: str, card_id: str, timeout_s: int, poll_s: float) -> int:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            card = api(base, "GET", card_path(card_id))
            status = card["status"]
            if status == "responded":
                print(api(base, "POST", card_path(card_id) + "/pickup")["text"])
                return 0
            if status in ("declined", "dismissed"):
                print(f"[ERROR] request {card_id} was {status}", file=sys.stderr)
                return EXIT_REFUSED
            if status == "expired":
                print(f"[ERROR] request {card_id} expired unanswered", file=sys.stderr)
                return EXIT_NO_ANSWER
            if status == "done":
                return 0
        except ServerDown as err:     # a restart must not end the wait
            print(f"[WARN] queue unreachable ({err}); still waiting", file=sys.stderr)
        if time.monotonic() >= deadline:
            print(f"[ERROR] timed out; no answer yet for {card_id}", file=sys.stderr)
            return EXIT_TIMEOUT
        time.sleep(poll_s)


def request_body(args: argparse.Namespace) -> dict:
    harness, session = args.harness, args.session
    for name, env in SESSION_ENV:
        if not session and harness in (None, name) and os.environ.get(env):
            harness, session = name, os.environ[env]
    fields = ("requester", "title", "why", "url", "command", "code", "approval", "needs_response",
              "response_label", "expires_in_h", "secret")
    return {**{name: getattr(args, name) for name in fields}, "harness": harness, "session": session,
            "host": socket.gethostname(), "cwd": os.getcwd()}


def run(args: argparse.Namespace) -> int:
    config = Config(args.config)
    if args.cmd == "init-key":
        return init_key(config)
    if args.cmd == "serve":
        return serve(config)
    base = config.client_url()
    if args.cmd == "request":
        print(api(base, "POST", "/api/requests", request_body(args))["id"])
    elif args.cmd == "list":
        for card in api(base, "GET", "/api/requests" + (f"?status={args.status}" if args.status else "")):
            # Another caller wrote these, so no control characters reach the terminal or split the line.
            fields = (card[name] for name in ("id", "status", "requester", "title"))
            print("\t".join(CONTROL.sub(" ", field) for field in fields))
    elif args.cmd == "get":
        print(json.dumps(api(base, "GET", card_path(args.id)), indent=2))
    elif args.cmd == "wait":
        return wait(base, args.id, args.timeout_s, args.poll_s)
    else:
        body = {"text": args.text} if args.cmd == "respond" else {}
        print(api(base, "POST", f"{card_path(args.id)}/{args.cmd}", body)["status"])
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return run(args)
    except ConfigError as err:
        print(f"[ERROR] {err}", file=sys.stderr)
        return EXIT_USAGE
    except (Refused, ServerDown, OSError) as err:
        print(f"[ERROR] {err}", file=sys.stderr)
        return EXIT_ERROR
