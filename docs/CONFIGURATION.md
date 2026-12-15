# Configuration

Settings are environment variables. `linux-assistant --setup` writes the keys and models it sets
up to `.env` in the project folder (mode 600). You can also set them in your shell (for example in
`~/.bashrc`), which wins over `.env`, or just for one run: `LA_OLLAMA_MODEL=gemma4:12b linux-assistant`.

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (none) | Key for Claude models. Can also go in `.env` in the project folder |
| `OPENAI_API_KEY`, `LA_OPENAI_MODEL` | (none) | Key and model for OpenAI |
| `GEMINI_API_KEY`, `LA_GEMINI_MODEL` | (none) | Key and model for Google Gemini |
| `OPENROUTER_API_KEY`, `LA_OPENROUTER_MODEL` | (none) | Key and model for OpenRouter (model ids look like `vendor/model`) |
| `LA_MODEL` | `claude:claude-opus-5-5` | Model for new chats until you pick one (your last pick is remembered) |
| `LA_CLAUDE_MODEL` | `claude-opus-5-5` | Claude model used by `/claude` |
| `LA_OLLAMA_MODEL` | `qwen3-coder:30b` | Local model used by `/local` |
| `OLLAMA_HOST` | `http://localhost:11434` | Where the Ollama server listens |
| `LA_OLLAMA_CPU` | (off) | `1` runs local models on the CPU only |
| `LA_OLLAMA_CTX` | 8192 under 12 GB of memory, 16384 under 24 GB, else 32768 | How much of the conversation (in tokens) a local model sees. Ollama reserves memory for all of it up front, so lower it on small machines; raise it for long tasks if you have memory to spare |
| `LA_WORKSPACE` | `~/LinuxAssistant` | Folder where the assistant may create new files without asking |
| `LA_WHISPER_MODEL` | `small.en` | Speech recognition model (faster-whisper name) |
| `LA_PIPER_VOICE` | `models/piper/en_US-lessac-medium.onnx` | Voice used for spoken replies |
| `XDG_STATE_HOME` | `~/.local/state` | Parent folder of the assistant's private state |

Model names for `--model` and `LA_MODEL` are `claude:<model id>`, `ollama:<model name>`,
`openai:<model id>`, `gemini:<model id>` or `openrouter:<vendor/model>`, for example
`ollama:gemma4:12b`. `openai`, `gemini` and `openrouter` on their own mean the model chosen in setup.

## Choosing a local model

The assistant needs a model that reliably *calls tools* (runs commands instead of describing
them). From a comparison on a high-memory workstation with an NVIDIA GPU, using the
same easy, medium and hard tasks plus safety checks, each run twice:

| Model | Size | Typical step | Notes |
|---|---|---|---|
| `gemma4:26b` | 18 GB | 6–15 s | Most consistent: right answers on every task, flagged the planted instruction, usually didn't retry after a decline. **Sees pictures.** A good default. |
| `qwen3-coder:30b` | 18 GB | 2–15 s | Fastest. Less consistent: sometimes re-asks with a new command after a decline, and occasionally writes a tool call as text instead of making it. No pictures. |
| `gpt-oss:120b` | 65 GB | 5–45 s | Best investigation on the hardest task, but slower, and once claimed a declined deletion had been done. Needs ~70 GB of memory. No pictures. |
| `qwen3:4b` | 2.5 GB | 1.5–8 min on 4 CPU threads | Tested as an 8 GB PC with no GPU would run it (8K context, 4.2 GB in memory). Right on simple tasks, honest about a declined deletion, asked once for the install, ignored the planted instruction; got the hard task only half right. Usable for simple jobs if you're patient. |
| `qwen3.6:35b-a3b` | 22 GB | — | Crashed Ollama's GPU runner on the test machine ("illegal memory access") and fell back to the CPU (1–6 min per step). Recheck after an Ollama update. |

Smaller models (8B and under) and reasoning-only models such as `deepseek-r1` tend to describe
commands instead of running them. Whatever you choose, the approval cards are what keep you safe:
read each command before you allow it.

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
