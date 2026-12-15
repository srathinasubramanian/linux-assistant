# Troubleshooting

## `linux-assistant: command not found`

`~/.local/bin` is not on your `PATH`. Add `export PATH="$HOME/.local/bin:$PATH"` to `~/.bashrc`
and open a new terminal, or run `.venv/bin/linux-assistant` from the project folder.

## "invalid x-api-key" / authentication error with Claude

The error says where the rejected key came from.

- **From your shell** (for example an old `export ANTHROPIC_API_KEY=...` in `~/.bashrc`): that
  key wins over `.env`. Remove or update the line, or run `unset ANTHROPIC_API_KEY` before
  starting. If `.env` has a different key, the assistant switches to it automatically.
- **From `.env`:** create a new key in the Anthropic Console and run `linux-assistant --setup`
  to save it (it checks the key before saving).

## OpenAI, Gemini or OpenRouter: "rejected the API key", 429, or an unknown model

- **Rejected key (401/403):** run `linux-assistant --setup` and paste a new key; setup checks it
  first. If the message says the key came from your shell, remove the old `export` line from
  `~/.bashrc` or `~/.profile`.
- **429:** you hit the provider's rate limit or your spending limit; check billing on the
  provider's site.
- **Unknown model / 404:** the model id in `LA_OPENAI_MODEL` (etc.) isn't available to your key.
  Run setup again and pick one from the list it shows.
- **Model describes commands instead of running them:** choose a model that supports tool
  (function) calling.

## No local models in the list

- Is Ollama running? `ollama ps` should answer. Start it with `systemctl start ollama` or
  `ollama serve`.
- Only models that support tool calling are listed. `ollama show <model>` shows `tools` under
  Capabilities. Pull one from the table in [INSTALL.md](INSTALL.md#local-models-with-ollama-private-and-free).

## A local model is slow, stops, or does strange things

- The first answer loads the model into memory, which can take a minute for large models. The
  assistant shows "… thinking (model name)…" meanwhile.
- Small models (under ~8B) often invent commands or misuse tools. Try a larger model or a cloud model.
  The approval prompt is your safety net: read what it wants to run.
- Switching between large models can run out of GPU memory. When you switch, the assistant
  offers to unload the previous model. Say yes.
- A CUDA error makes the assistant retry on the CPU. Set `LA_OLLAMA_CPU=1` to always use the CPU.

## A file was overwritten by mistake

Before overwriting a file, the assistant keeps a copy in
`~/.local/state/linux-assistant/backups/`, named with the time and the original file name.

## Admin tasks fail with "sudo needs a password"

By default the assistant never handles passwords. It uses `pkexec` instead, which shows your
desktop's own password dialog. Over SSH, or without polkit, it gives you the command to run
yourself. If you prefer, turn on password sudo for the session (🔒 Sudo in the web UI, `/sudo` in
the terminal) and accept the risk; see [SAFETY.md](SAFETY.md).

## An app opens but the chat seems stuck

Desktop apps are started with the `open_app` tool, which returns after a few seconds. If the
model used `run_command` for a window app, it is refused with a hint to use `open_app`. If an
old version hangs, press Ctrl+C and upgrade.

## Voice: "no microphone" or no sound

- Install with `./install.sh --voice`; voice needs `ffmpeg` and `pw-record`/`pw-play`
  (PipeWire) or `arecord`/`aplay` (ALSA).
- Check a recording: `pw-record --rate 16000 --channels 1 /tmp/t.wav` (Ctrl+C), then
  `pw-play /tmp/t.wav`.
- In the web UI, the browser asks for microphone access; allow it for `127.0.0.1`.

## The web page says "Connect this browser"

That browser hasn't been connected yet (another browser, a private window, or the key was
replaced with `--new-key`). Run `linux-assistant --web` again: it opens the page already connected.
Without a desktop it prints a link instead; paste that into the box.

## The web page doesn't open from another computer

That is on purpose: the web UI accepts connections only from the computer it runs on.

## Something else

Check `~/.local/state/linux-assistant/audit.log` to see exactly what ran, then open an issue on
GitHub with the error message. Leave out API keys, and leave out personal paths if you prefer.
