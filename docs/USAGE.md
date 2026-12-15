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
| `/models` | List the available models (cloud models you've set up, and your local Ollama models) |
| `/model N` | Switch to model number N; the conversation carries over |
| `/claude`, `/local` | Switch to the default Claude or local model |
| `/voice` | Turn spoken replies on or off |
| `/new` (or `/reset`) | Start a new chat; the current one stays saved. Also clears the outside-content warning |
| `/history`, `/open N`, `/delete N` | List, continue or delete saved chats |
| `/sudo` | Turn password sudo on or off for this session; asks you to accept the risk first (see [SAFETY.md](SAFETY.md)) |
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

`linux-assistant --web` starts the web UI **for this computer only** and opens it in your
default browser, already connected. Leave the terminal running while you use it (Ctrl+C stops
it). Afterwards `http://127.0.0.1:8765/` (or a bookmark) works in that browser whenever the
assistant is running.

- Behind the scenes, the web UI has a private key, made on first launch and kept in
  `~/.local/state/linux-assistant/web_key` (readable only by you; the assistant itself may not
  read it). You never need to handle it: when the app opens your browser it passes a one-time
  pairing code (valid once, for 60 seconds), and the page swaps that for the key and remembers it.
- Another browser, or a private window, connects the same way: run `linux-assistant --web` again.
- No desktop (for example over SSH), or `--no-browser`: the app prints a link with the key instead;
  open it once in a browser on this computer, or paste it into the page's connect box.
- To replace the key (if you think it leaked): `linux-assistant --web --new-key`.
- The page refuses connections from other computers, and other websites open in your browser
  can't use it either.

Approvals appear as cards with **Allow** and **Deny** buttons.

**Writing:** Enter sends, Shift+Enter starts a new line. The suggestions on the empty page fill
the box with an example request.

**Pictures:** paste a picture (Ctrl+V, e.g. a screenshot), drag and drop it onto the chat, or
click 📎. Up to 4 per message, PNG, JPEG, GIF or WebP; large pictures are shrunk in the browser
first (to at most 1568 pixels on the long side, the size Claude works with). Click a picture in
the chat to see it larger. Pictures need a model that can see them: Claude, or a local vision
model such as `gemma4` (the 📎 tooltip says when the current model can't). With a Claude model,
the app stops and asks before a picture is sent, because pictures can show ID cards, documents
or faces that it can't check (see [SAFETY.md](SAFETY.md)). The model gets the pictures from the
last 3 messages that had any; older ones are noted but not sent again, to keep requests small.

**Themes and settings:** **⚙ Settings & themes** at the bottom of the sidebar. Themes: Auto
(follows your system's light or dark mode), Light, Dark, Midnight, Aubergine, Paper and High
contrast. The choice is remembered by this browser.

**Password sudo:** the **🔒 Sudo** button turns it on for this session after you tick that
you accept the risk; it then shows **🔓 SUDO ON** in red, and a click turns it off. Each command
that uses `sudo` asks for your password after you approve it, and sudo's access ends when that
command finishes. Details and limits: [SAFETY.md](SAFETY.md).

**Talking in the web UI:** click 🎤 and speak; it sends by itself when you pause (or click 🎤
again to send at once). With 🔈 Voice on, replies are read aloud. To stop a reply being read,
click **■ Stop voice** next to the mic or press **Esc**; clicking 🎤 or sending a new request
also stops it.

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

**What goes to the cloud.** With a local model, nothing leaves this machine. With a cloud model,
the conversation is sent to that model's provider (Anthropic, OpenAI, Google or OpenRouter), including the output of every command it runs and every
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
- **Other cloud providers:** OpenAI, Google Gemini and OpenRouter, each with the model you picked
  in `linux-assistant --setup` (they appear in the model list once their key is saved). Pictures
  are sent to them too; if a model can't see pictures, the provider returns an error.
- Model specs for `--model` and `LA_MODEL`: `claude:<model id>`, `ollama:<ollama name>`,
  `openai:<model id>`, `gemini:<model id>` or `openrouter:<vendor/model>`.
- To add a key or download another local model later: `linux-assistant --setup`.

## Chat history

Every chat is saved automatically after each reply, from the web UI, the terminal and one-shot
requests alike, as one file per chat in `~/.local/state/linux-assistant/chats/`. The files are
readable only by you. Recognisable secrets in command output are redacted before they are saved.

- **Web UI:** the left sidebar groups past chats: **Pinned** first, then **Today**,
  **Yesterday**, **Previous 7 days**, **Previous 30 days**, then one group per month this year
  and one per earlier year. Months and years start folded (click a heading to open or close it;
  the browser remembers). Click a chat to reread it and keep going; the assistant remembers the
  whole conversation. Hover a chat (or Tab to it) for 📌 pin, ✎ rename and 🗑 delete; renaming
  and pinning don't move a chat in time. `＋ New chat` starts fresh (the current one stays
  saved). On a narrow window, use ☰.
- **Search:** the box above the list matches chat names as you type, and a moment later also the
  messages inside chats (every word must appear; tool output isn't searched). Esc clears it.
- **Keeping the list tidy:** Settings → Chat history → "Delete chats not used for" 30 days,
  90 days, 6 months or 1 year (default: never). It asks before deleting, then deletes those chats
  at once and again each time the web UI starts. Pinned chats and the open chat are always kept.
  The list is cached, so it stays quick with thousands of chats.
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
