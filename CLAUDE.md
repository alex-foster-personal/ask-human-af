# Notes for coding agents

- Code is in `ask_human_af/`: `store.py` (rules and storage), `server.py` (HTTP and who may call), `cli.py`, `config.py`, `page.html`.
- Test: `.venv/bin/python -m unittest discover -s tests -v`. Reinstall with `.venv/bin/pip install .` after editing.
- Never write card text into the page as markup; use `textContent`.
- Never return a reply from `get` or `list`; only `pickup` does.
- Every setting comes from the config file. A missing one is an error that names it.
- Test data is made up (example.com). Never commit `config.toml`, `queue.key` or `data/`.
