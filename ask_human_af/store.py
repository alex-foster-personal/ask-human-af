"""Cards in one JSON file. Codes and replies are Fernet-encrypted inside it."""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shlex
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_EXPIRES_H = 72
MAX_EXPIRES_H = 336
APPROVED_TEXT = "approved"
STATUSES = ("pending", "responded", "done", "dismissed", "declined", "expired")
# A card that mentions one of these is treated as asking for a credential unless the poster says otherwise.
CREDENTIAL_HINT = re.compile(
    r"sign[ -]?in|log[ -]?in|password|passcode|passphrase|\btokens?\b|api[ -]?key|secret|\botp\b|2fa|\bmfa\b|"
    r"one[- ]time|verification code|device code|auth\w* code|credential|oauth|cookie|private key|"
    r"recovery code|\bpin\b", re.I)
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# A session id that starts with "-" would be read as an option by the resume command.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
RESUME = {"claude-code": "claude --resume", "codex": "codex resume"}
TEXT_LIMITS = {"requester": 100, "title": 200, "why": 4000, "url": 2000, "command": 4000, "code": 200,
               "response_label": 200, "host": 200, "harness": 100, "session": 200, "cwd": 1000}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _text(body: dict, name: str, limit: int) -> str:
    value = body.get(name)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise ApiError(400, f"{name} must be a string of at most {limit} characters")
    return value


class Store:
    def __init__(self, data_dir: Path, fernet: Fernet, retain_hours: float):
        self.fernet, self.retain_s = fernet, retain_hours * 3600
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(data_dir, 0o700)
        self.path, self.lock = data_dir / "requests.json", data_dir / ".lock"

    def _seal(self, text: str) -> str:
        return self.fernet.encrypt(text.encode()).decode()

    def _open(self, token: str) -> str:
        try:
            return self.fernet.decrypt(token.encode()).decode()
        except InvalidToken as err:
            raise ApiError(500, "stored value does not decrypt with the key in key_file") from err

    @contextmanager
    def _rows(self) -> Iterator[dict[str, dict]]:
        """One locked read, change, write. Nothing is written if the block raises."""
        with open(self.lock, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            rows = json.loads(self.path.read_text()) if self.path.exists() else {}
            self._age(rows)
            yield rows
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows, indent=1))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)

    def _age(self, rows: dict[str, dict]) -> None:
        now = time.time()
        for card_id, row in list(rows.items()):
            if row["status"] == "pending" and now >= row["expires_at"]:
                row["status"], row["updated_at"] = "expired", now
            elif row["status"] != "pending" and now - row["updated_at"] >= self.retain_s:
                del rows[card_id]

    @staticmethod
    def _find(rows: dict[str, dict], card_id: str) -> dict:
        if card_id not in rows:
            raise ApiError(404, f"no request {card_id}")
        return rows[card_id]

    def public(self, row: dict) -> dict:
        """What the page and `get` see. The reply is never here, only the pickup call returns it."""
        card = {k: v for k, v in row.items() if k not in ("code_enc", "reply_enc")}
        card["code"] = self._open(row["code_enc"]) if row["code_enc"] else ""
        card["resume_command"] = ""
        resume = RESUME.get(row["harness"])
        if resume and SESSION_ID.fullmatch(row["session"]) and row["cwd"] and not CONTROL.search(row["cwd"]):
            card["resume_command"] = f"cd {shlex.quote(row['cwd'])} && {resume} {shlex.quote(row['session'])}"
        return card

    def create(self, body: dict) -> dict:
        text = {name: _text(body, name, limit) for name, limit in TEXT_LIMITS.items()}
        for name in ("requester", "title", "why"):
            if not text[name].strip():
                raise ApiError(400, f"missing required field: {name}")
        if text["url"] and not re.match(r"https?://", text["url"]):
            raise ApiError(400, "url must be http(s)")
        if CONTROL.search(text["command"]):
            raise ApiError(400, "command must be one line with no control characters")
        hours = body.get("expires_in_h", DEFAULT_EXPIRES_H)
        if type(hours) is not int or not 1 <= hours <= MAX_EXPIRES_H:
            raise ApiError(400, f"expires_in_h must be an integer from 1 to {MAX_EXPIRES_H}")
        secret = body.get("secret")
        if secret is None:
            said = " ".join(text[n] for n in ("title", "why", "url", "command", "response_label"))
            secret = bool(text["code"] or CREDENTIAL_HINT.search(said))
        approval = body.get("approval") is True
        now, code = time.time(), text.pop("code")
        row = {"id": secrets.token_hex(6), **text, "approval": approval,
               "needs_response": approval or body.get("needs_response") is True, "secret": bool(secret),
               "status": "pending", "created_at": now, "updated_at": now, "expires_at": now + hours * 3600,
               "code_enc": self._seal(code) if code else None, "reply_enc": None}
        with self._rows() as rows:
            rows[row["id"]] = row
        return self.public(row)

    def list(self, status: str | None) -> list[dict]:
        if status is not None and status not in STATUSES:
            raise ApiError(400, f"unknown status {status!r}; expected one of {', '.join(STATUSES)}")
        with self._rows() as rows:
            chosen = [r for r in rows.values() if status in (None, r["status"])]
        return [self.public(r) for r in sorted(chosen, key=lambda r: r["created_at"])]

    def get(self, card_id: str) -> dict:
        with self._rows() as rows:
            row = self._find(rows, card_id)
        return self.public(row)

    def transition(self, card_id: str, action: str, body: dict) -> dict:
        with self._rows() as rows:
            row = self._find(rows, card_id)
            if row["status"] != "pending":
                raise ApiError(409, f"request {card_id} is already {row['status']}")
            if action in ("approve", "decline") and not row["approval"]:
                raise ApiError(409, f"{action} is only for approval requests")
            if action == "done" and row["needs_response"]:
                raise ApiError(409, "this request needs an answer: send a reply, approve or decline")
            if action in ("respond", "approve"):
                reply = APPROVED_TEXT if action == "approve" else _text(body, "text", 8000)
                if not reply.strip():
                    raise ApiError(400, "missing required field: text")
                if isinstance(body.get("secret"), bool):
                    row["secret"] = body["secret"]     # the person's choice wins over the poster's
                row["reply_enc"], row["status"] = self._seal(reply), "responded"
            elif action in ("done", "dismiss", "decline"):
                row["status"] = {"done": "done", "dismiss": "dismissed", "decline": "declined"}[action]
            else:
                raise ApiError(404, f"unknown action {action!r}")
            row["updated_at"] = time.time()
        return self.public(row)

    def pickup(self, card_id: str) -> dict:
        """The reply. A secret one is handed out once and then deleted."""
        with self._rows() as rows:
            row = self._find(rows, card_id)
            if row["status"] != "responded" or not row["reply_enc"]:
                raise ApiError(410, f"no reply to pick up (status {row['status']})")
            text = self._open(row["reply_enc"])
            if row["secret"]:
                row["reply_enc"] = None
        return {"id": card_id, "text": text}
