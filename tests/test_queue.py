import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from cryptography.fernet import Fernet

from ask_human_af import cli
from ask_human_af.server import make_server
from ask_human_af.store import ApiError, Store


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = Store(self.dir / "data", Fernet(Fernet.generate_key()), retain_hours=24)
        self.server = make_server(self.store, 0, frozenset({"person@example.com"}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.config = self.dir / "config.toml"
        self.config.write_text(f'[client]\nurl = "http://127.0.0.1:{self.server.server_port}"\n'
                               '[server]\nkey_file = "queue.key"\n')

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", str(self.config), *argv])
        return code, out.getvalue().strip(), err.getvalue()

    def ask(self, *extra):
        code, card_id, err = self.run_cli("request", "--requester", "test-agent", "--title", "Pick a colour",
                                          "--why", "Example question", *extra)
        self.assertEqual(code, 0, err)
        return card_id

    def wait(self, card_id):
        return self.run_cli("wait", card_id, "--timeout-s", "0", "--poll-s", "0")

    def http(self, method, path, headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, body=b"{}" if method == "POST" else None, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()

    def test_plain_reply_can_be_read_again(self):
        card_id = self.ask("--needs-response")
        self.assertEqual(self.wait(card_id)[0], cli.EXIT_TIMEOUT)
        self.assertEqual(self.run_cli("respond", card_id, "--text", "blue")[0], 0)
        self.assertEqual(self.wait(card_id)[:2], (0, "blue"))
        self.assertEqual(self.wait(card_id)[:2], (0, "blue"))

    def test_secret_reply_is_read_once_and_encrypted(self):
        card_id = self.ask("--code", "EXAMPLE-CODE-555")
        self.run_cli("respond", card_id, "--text", "example-reply-value")
        stored = self.store.path.read_text()
        self.assertNotIn("EXAMPLE-CODE-555", stored)
        self.assertNotIn("example-reply-value", stored)
        self.assertNotIn("example-reply-value", self.run_cli("get", card_id)[1])
        self.assertEqual(self.wait(card_id)[:2], (0, "example-reply-value"))
        self.assertEqual(self.wait(card_id)[0], cli.EXIT_ERROR)

    def test_approve_and_decline(self):
        yes, no = self.ask("--approval"), self.ask("--approval")
        self.assertEqual(self.run_cli("done", yes)[0], cli.EXIT_ERROR)
        self.run_cli("approve", yes)
        self.run_cli("decline", no)
        self.assertEqual(self.wait(yes)[:2], (0, "approved"))
        self.assertEqual(self.wait(no)[0], cli.EXIT_REFUSED)
        self.assertEqual(self.run_cli("approve", no)[0], cli.EXIT_ERROR)

    def test_expired_card_is_not_an_answer(self):
        card_id = self.ask()
        rows = json.loads(self.store.path.read_text())
        rows[card_id]["expires_at"] = 0
        self.store.path.write_text(json.dumps(rows))
        self.assertEqual(self.wait(card_id)[0], cli.EXIT_NO_ANSWER)

    def test_bad_cards_are_refused(self):
        good = {"requester": "a", "title": "t", "why": "w"}
        for bad in ({"why": ""}, {"url": "javascript:alert(1)"}, {"command": "one\ntwo"}, {"expires_in_h": 0}):
            with self.assertRaises(ApiError, msg=bad):
                self.store.create({**good, **bad})

    def test_resume_command_is_quoted(self):
        card = self.store.create({"requester": "a", "title": "t", "why": "w", "harness": "claude-code",
                                  "session": "example-session", "cwd": "/tmp/example project"})
        self.assertEqual(card["resume_command"], "cd '/tmp/example project' && claude --resume example-session")

    def test_no_resume_command_for_unsafe_values(self):
        base = {"requester": "a", "title": "t", "why": "w", "harness": "codex", "session": "example-session",
                "cwd": "/tmp/example"}
        for bad in ({"session": "--example-option"}, {"session": "two words"}, {"cwd": "/tmp/example\x1b[201~"}):
            self.assertEqual(self.store.create({**base, **bad})["resume_command"], "", bad)

    def test_list_prints_one_clean_line_per_card(self):
        self.store.create({"requester": "a\nb", "title": "t\x1b[2J", "why": "w"})
        line = self.run_cli("list")[1]
        self.assertEqual(line.split("\t")[1:], ["pending", "a b", "t [2J"])
        self.assertNotIn("\n", line)

    def test_id_cannot_change_the_route(self):
        card_id = self.ask("--approval")
        self.assertEqual(self.run_cli("get", f"{card_id}?x=1")[0], cli.EXIT_ERROR)
        self.assertEqual(self.run_cli("dismiss", f"{card_id}/approve?")[0], cli.EXIT_ERROR)
        self.assertEqual(self.wait(card_id)[0], cli.EXIT_TIMEOUT)

    def test_who_may_call(self):
        self.assertEqual(self.http("GET", "/", {})[0], 200)
        self.assertEqual(self.http("GET", "/api/requests", {"Host": "attacker.example.com"})[0], 403)
        self.assertEqual(self.http("GET", "/api/requests", {"X-Forwarded-For": "192.0.2.1"})[0], 403)
        self.assertEqual(self.http("GET", "/api/requests", {"Tailscale-User-Login": "other@example.com"})[0], 403)
        self.assertEqual(self.http("GET", "/api/requests", {"Tailscale-User-Login": "person@example.com"})[0], 200)
        self.assertEqual(self.http("POST", "/api/requests", {})[0], 403)

    def test_key_is_created_once_and_private(self):
        self.assertEqual(self.run_cli("init-key")[0], 0)
        self.assertEqual((self.dir / "queue.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.run_cli("init-key")[0], cli.EXIT_ERROR)

    def test_missing_setting_is_named(self):
        code, _, err = self.run_cli("serve")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("[server] allowed_logins", err)


if __name__ == "__main__":
    unittest.main()
