# ask-human-af

ask-human-af is a small local queue page where coding agents ask a person for a sign-in, an approval or a reply, then wait for the answer. It is for people who run agents unattended and want the steps only a human can do collected in one place.

Started Tue 15 Sep 2026 as a private tool. This public copy was cleaned up and published, with a fresh history, on Wed 23 Dec 2026.

![Two agents with made-up requests wait in terminals while their cards queue on one page; a person approves the first and types a short reply to the second, and each agent carries on.](docs/demo.gif)

## Requirements

- Linux or macOS (it uses `fcntl` file locks)
- Python 3.11 or newer with `venv` and `pip`
- One Python package, `cryptography`, installed by the step below

## Install

From a copy of this repository:

```sh
python3 -m venv .venv
.venv/bin/pip install .
cp config.example.toml config.toml
export ASK_HUMAN_AF_CONFIG="$PWD/config.toml"
.venv/bin/ask-human-af init-key
.venv/bin/ask-human-af serve
```

Then open http://127.0.0.1:8790/ in a browser. `serve` runs in the foreground until you press Ctrl-C.

## Use

In the agent's shell, set `ASK_HUMAN_AF_CONFIG` and put `.venv/bin` on `PATH`.

A sign-in with a code to type:

```sh
id=$(ask-human-af request --requester build-agent --title "Sign in to the example registry" \
  --why "Publishing is blocked until this device is authorised." \
  --url https://example.com/device --code ABCD-1234)
ask-human-af wait "$id" --timeout-s 3600
```

An approval:

```sh
id=$(ask-human-af request --requester docs-agent --title "Delete the old preview branch?" \
  --why "example/preview has no open pull request." --approval)
ask-human-af wait "$id" --timeout-s 3600   # prints "approved", or exits 3 if declined
```

The person can also type a condition on an approval card. `wait` then exits 0 and prints their words, so go ahead only as far as the text allows: check for exactly `approved`.

A question:

```sh
ask-human-af request --requester docs-agent --title "Which name for the new page?" \
  --why "Option A: Setup. Option B: Getting started." --needs-response
```

Other commands: `list`, `get`, `respond`, `approve`, `decline`, `done`, `dismiss`. Run `ask-human-af request --help` for every option.

Exit codes of `wait`:

| Code | Meaning |
|---|---|
| 0 | Answered (the reply is printed), or marked done when no reply was needed |
| 1 | Error, including a secret reply that was already read |
| 2 | Bad arguments or configuration |
| 3 | Declined or dismissed |
| 4 | Timed out, still pending |
| 5 | Expired with no answer |

## How it works

`serve` listens on 127.0.0.1 and keeps the cards in `requests.json` inside `data_dir`. The page asks for pending cards every three seconds. Commands talk to the same HTTP API.

- Codes and replies are encrypted with the key in `key_file`. Titles, reasons, links and commands are stored as plain text.
- A reply is marked secret when the card has a code or mentions words such as password or token, or when `--secret` is given. The person can change the tick box before sending. A secret reply can be read once. Other replies can be read until the card is deleted.
- A pending card expires after 72 hours (`--expires-in-h`, 1 to 336). Closed cards are deleted `retain_hours` after they close, on the next request to the queue.
- Inside Claude Code or Codex, the card records the session id (from `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID` or `CODEX_SESSION_ID`) and offers a command that resumes that session.

## Use from other machines

You can publish the loopback port to your own tailnet with [`tailscale serve`](https://tailscale.com/kb/1312/serve), list the permitted logins in `allowed_logins`, and set `[client] url` on the other machines to the HTTPS address it gives. A request that arrives through a proxy without a listed login is refused. Do not expose the port any other way: the login header is only trustworthy when `tailscale serve` sets it.

## Test

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## Uninstall

Stop `serve`, then delete `.venv`, `config.toml`, the key file and the data folder. Nothing is installed elsewhere and no background service is created.

## Known gaps

- **An approval is not a security boundary.** Any process on the server machine can use the API, so an agent running there could approve its own card or read other cards. Every listed remote login has the same full access.
- No notifications. You have to keep the page open or look at it.
- The page has no automated browser tests.
- Tests have been run on Linux only. CI runs on Linux.
- The `tailscale serve` setup is tested only by sending the headers it would set, not against Tailscale itself.
- One server process, one JSON file. It is meant for one person's queue, not for heavy traffic.
- The key sits on the same disk as the data, so encryption does not protect against someone who can read both.

## Licence

Apache-2.0, see [LICENSE](LICENSE). Copyright 2026 Alex Foster.
