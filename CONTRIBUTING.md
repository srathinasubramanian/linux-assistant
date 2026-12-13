# Contributing

Thanks for helping. Bug reports, distribution fixes, documentation and new read-only commands
are all welcome.

## Development setup

```bash
git clone https://github.com/srathinasubramanian/linux-assistant.git
cd linux-assistant
./install.sh --no-launcher        # or: python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m unittest discover -s tests -v
```

The tests use fake models, temporary folders and fake credentials. They never call a real model,
need no API key and don't change your system. Please keep it that way: mock back ends, use
`tempfile`, never real `sudo`.

## Project layout

| Path | What it does |
|---|---|
| `assistant/agent.py` | Agent loop, Claude and Ollama back ends, system prompt, distribution detection |
| `assistant/tools.py` | Tools the model can call (`run_command`, `read_file`, `write_file`, `open_app`), approvals, output limits |
| `assistant/safety.py` | Command classifier, the shell-free parser for read-only commands, secret paths, redaction |
| `assistant/history.py` | Saved chats |
| `assistant/cli.py` | Terminal interface |
| `assistant/web.py`, `assistant/static/index.html` | Web interface (FastAPI + one HTML page) |
| `assistant/voice.py` | Speech recognition (faster-whisper) and speech output (Piper) |
| `install.sh` | Installer for all supported distributions |
| `tests/` | Unit tests |

## Changing what runs without approval

`safety.py` is the security boundary; read [docs/SAFETY.md](docs/SAFETY.md) first. When adding a
program or option to the read-only list:

- prefer an explicit list of allowed options (`_grammar(...)`) over a list of forbidden ones;
- think about options that write files, follow links, read file lists from files, poll forever,
  run helpers, or contact the network: those must still ask;
- add tests for both what now runs freely and what must still ask.

## Pull requests

- One topic per pull request, with tests.
- Run the full test suite before opening it.
- Never commit `.env`, keys, tokens, chats or personal paths. `.gitignore` covers the usual ones.

## Reporting security issues

Please don't open a public issue for a way around the approval system; see
[SECURITY.md](SECURITY.md).
