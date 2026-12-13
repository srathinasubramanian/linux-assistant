# Using Linux Assistant

If you used the installer, the command is `linux-assistant`. Without the launcher, run
`.venv/bin/python -m assistant` from the project folder instead; the options are the same.

## Starting

```bash
linux-assistant                                   # terminal chat, last model you picked
linux-assistant --model ollama:qwen3-coder:30b    # start with a specific model
linux-assistant --voice                           # replies spoken aloud
linux-assistant --web                             # web UI on http://127.0.0.1:8765
linux-assistant "how much disk is free?"          # one request, then exit
```

## Terminal chat

| Command | What it does |
|---|---|
| `/models` | List the available models (Claude and your local Ollama models) |
| `/model N` | Switch to model number N; the conversation carries over |
| `/claude`, `/local` | Switch to the default Claude or local model |
| `/voice` | Turn spoken replies on or off |
| `/new` (or `/reset`) | Start a new chat; the current one stays saved. Also clears the outside-content warning |
| `/history`, `/open N`, `/delete N` | List, continue or delete saved chats |
| `/hints` | Hide or show the command reminder above the prompt |
| `/quit` | Leave |

- A dim line above each `you>` prompt lists these commands.
- Up/Down recall earlier requests (kept privately in
  `~/.local/state/linux-assistant/input_history`), Left/Right and the usual shortcuts edit the
  line, and Tab completes `/commands`.
- With `/voice` on, press Enter on an empty line to talk instead of typing.
- When you switch away from a local model that is still loaded in memory, the assistant asks
  whether to unload it to free memory.

When the assistant wants to do something that needs approval, it shows the exact command and a
`[y/n]` prompt. Nothing happens until you type `y`.

## Web UI

`linux-assistant --web` prints a link such as `http://127.0.0.1:8765/#<key>`. Open it in a
browser on the same computer. The key after `#` is new every launch and protects the page from
other websites. Approvals appear as cards with **Allow** and **Deny** buttons. To use it from
another computer, forward the port over SSH: `ssh -L 8765:localhost:8765 <this-computer>`.

## Example requests

- "Find the PDFs I downloaded last week"
- "How much space is left, and what's using the most in my home folder?"
- "Install VLC" / "Uninstall the snap version of Firefox"
- "Which programs start at login?"
- "Write a shopping list in a LibreOffice document and open it"
- "Why is my fan loud? Show the busiest processes and the CPU temperature"

## Models

Pick a model from the **Model** menu in the web UI, or `/models` then `/model N` in the
terminal. You can switch **at any point in a chat**: the conversation, including commands
already run and their output, carries over, so you can start a task on a local model, switch to
Claude for a hard step, and switch back. The switch is marked in the chat, and the model you
picked last is the default for new chats (`~/.local/state/linux-assistant/settings.json`).

**What goes to the cloud.** With a local model, nothing leaves this machine. With a Claude model,
the conversation is sent to Anthropic, including the output of every command it runs and every
file it reads; the assistant redacts recognisable secrets (private keys, API keys and tokens,
`password=` values, credentials in URLs) first. Switching from a local model to Claude after
local tools have run asks first, listing what would be sent:
**Send this chat** (shares that output), **Start a fresh cloud chat** (the local chat stays
saved and unchanged), or **Cancel**.

- **Cloud:** Claude Opus 5.5 (default), Sonnet 5.5, Haiku 5.5 via the Claude API. Needs
  `ANTHROPIC_API_KEY` (or `.env` in the project folder, or `ant auth login`). Server-side refusal
  fallback is on for Opus and Sonnet.
- **Local:** every Ollama model on this machine that supports tool calling (needed to run
  commands); models under 3B are marked as likely too small. `qwen3-coder:30b` is the local
  default for `/local` (`LA_OLLAMA_MODEL`): it handles tools well and is fast for its size.
  Falls back to CPU if Ollama reports a CUDA error; `LA_OLLAMA_CPU=1` forces CPU.
- Model specs for `--model` and `LA_MODEL`: `claude:<model id>` or `ollama:<ollama name>`.

## Chat history

Every chat is saved automatically after each reply, from the web UI, the terminal and one-shot
requests alike, as one file per chat in `~/.local/state/linux-assistant/chats/`. The files are
readable only by you. Recognisable secrets in command output are redacted before they are saved.

- **Web UI:** the left sidebar lists past chats, newest first. Click one to reread it and keep
  going; the assistant remembers the whole conversation. Hover a chat and click × to delete it.
  `+ New chat` starts fresh (the current one stays saved). On a narrow window, use `☰ Chats`.
- **Terminal:** `/history` lists chats, `/open N` continues one, `/delete N` removes one.
- A chat reopens with the model it was last using, with its full history (older chats are
  converted when opened).
- **Two windows on one chat:** each save checks that nobody else changed the chat first. If
  another window added turns, this window's version is saved as a copy, "… (copy)", so no turns
  are lost. If the chat was deleted in another window, it is not brought back; you get a notice.
- A damaged chat file is reported as damaged instead of being opened.
- A reopened chat keeps its outside-content warning (see [SAFETY.md](SAFETY.md)), because that content is still
  part of its history.

## Voice

Speech-to-text: faster-whisper `small.en` on CPU (`LA_WHISPER_MODEL`). Text-to-speech: Piper
`en_US-lessac-medium` (in `models/piper/`). In the terminal, press Enter on an empty line to talk
(needs a microphone on this machine); in the web UI, click 🎤 to use the browser's mic.
Recordings go to a private temporary file that is deleted after transcription. See [INSTALL.md](INSTALL.md#voice-optional) for the optional packages.
