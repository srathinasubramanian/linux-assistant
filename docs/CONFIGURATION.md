# Configuration

Settings are environment variables. Set them in your shell (for example in `~/.bashrc`) or just
for one run: `LA_OLLAMA_MODEL=qwen3:8b linux-assistant`.

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (none) | Key for Claude models. Can also go in `.env` in the project folder |
| `LA_MODEL` | `claude:claude-opus-5-5` | Model for new chats until you pick one (your last pick is remembered) |
| `LA_CLAUDE_MODEL` | `claude-opus-5-5` | Claude model used by `/claude` |
| `LA_OLLAMA_MODEL` | `qwen3-coder:30b` | Local model used by `/local` |
| `OLLAMA_HOST` | `http://localhost:11434` | Where the Ollama server listens |
| `LA_OLLAMA_CPU` | (off) | `1` runs local models on the CPU only |
| `LA_WORKSPACE` | `~/LinuxAssistant` | Folder where the assistant may create new files without asking |
| `LA_WHISPER_MODEL` | `small.en` | Speech recognition model (faster-whisper name) |
| `LA_PIPER_VOICE` | `models/piper/en_US-lessac-medium.onnx` | Voice used for spoken replies |
| `XDG_STATE_HOME` | `~/.local/state` | Parent folder of the assistant's private state |

Model names for `--model` and `LA_MODEL` are `claude:<model id>` or `ollama:<model name>`,
for example `ollama:qwen3:8b`.

## Files and folders

| Path | Contents |
|---|---|
| `<project>/.env` | Your API key (keep it `chmod 600`; never committed) |
| `<project>/models/` | Downloaded voice models |
| `~/.local/state/linux-assistant/chats/` | Saved chats, one file each |
| `~/.local/state/linux-assistant/settings.json` | Last model you picked |
| `~/.local/state/linux-assistant/audit.log` | Every command run, approved, declined or blocked |
| `~/.local/state/linux-assistant/backups/` | Copies of files kept before the assistant overwrote them |
| `~/.local/state/linux-assistant/input_history` | Terminal line history (Up/Down) |
| `~/LinuxAssistant/` | Files the assistant created for you |

Everything under `~/.local/state/linux-assistant/` is readable only by you.
