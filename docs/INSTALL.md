# Installation

## Requirements

- Linux on x86-64 or ARM64, with Python **3.11 or newer**
- About 300 MB of disk for the program (more for voice and for local models)
- At least one model:
  - **Ollama** for local models, or
  - an **API key** for a cloud provider: Anthropic (Claude), OpenAI, Google Gemini or OpenRouter
- Optional:
  - a desktop session, for opening apps and the graphical password prompt (`pkexec`, from polkit)
  - a microphone and speakers for voice

## Automatic install (recommended)

```bash
git clone https://github.com/srathinasubramanian/linux-assistant.git
cd linux-assistant
./install.sh
```

| Option | Effect |
|---|---|
| `--voice` | Also install speech recognition and speech output, and download the voice files |
| `--locked` | Install the exact package versions in `requirements-lock.txt` (tested on Python 3.12) |
| `--no-launcher` | Don't create the `linux-assistant` command in `~/.local/bin` |
| `--yes` | Install missing system packages without asking (still uses `sudo`, which asks for your password) |
| `--no-setup` | Skip the guided model setup at the end (run `linux-assistant --setup` later) |
| `--uninstall` | Remove the launcher and `.venv`; your chats and files stay |

The installer:

1. detects your distribution from `/etc/os-release`;
2. finds Python 3.11+; if it or its `venv` module is missing, it shows the `sudo` command that
   would install it and asks before running it;
3. creates `.venv` inside the project folder and installs the Python packages there (nothing is
   installed system-wide);
4. links `~/.local/bin/linux-assistant` to the program;
5. starts the guided setup (below) to get you a local model and/or cloud API keys.

Running it again is safe; use that to repair or upgrade an install.

## Manual install

### 1. System packages

| Family | Required | For voice (optional) |
|---|---|---|
| Ubuntu / Debian | `sudo apt install python3-venv git` (Ubuntu 22.04: `python3.11 python3.11-venv`) | `sudo apt install ffmpeg pipewire-bin curl` |
| Fedora / RHEL | `sudo dnf install python3 git` | `sudo dnf install ffmpeg-free pipewire-utils curl` |
| openSUSE | `sudo zypper install python3 git` (Leap: `python311`) | `sudo zypper install ffmpeg pipewire-tools curl` |
| Arch | `sudo pacman -S python git` | `sudo pacman -S ffmpeg pipewire curl` |

`pkexec` comes with polkit, which every desktop installs. On a server without it, the assistant
gives you admin commands to run yourself instead.

### 2. The program

```bash
git clone https://github.com/srathinasubramanian/linux-assistant.git
cd linux-assistant
python3 -m venv .venv                       # use python3.11 / python3.12 if python3 is older
.venv/bin/pip install -e .                  # or -e '.[voice]' for voice
mkdir -p ~/.local/bin && ln -s "$PWD/.venv/bin/linux-assistant" ~/.local/bin/
```

## Setting up models

The easiest way is the guided setup. The installer starts it, and you can run it again any time:

```bash
linux-assistant --setup
```

It walks you through three steps and can be stopped with Ctrl-C at any point (what's already
saved is kept):

1. **Local model.** Checks whether Ollama is installed and running. If it's missing, it shows the
   official installer command (`curl -fsSL https://ollama.com/install.sh | sh`) and runs it only if
   you say yes. It then reads your memory size, lists models that fit with their download sizes,
   suggests one, checks free disk space and downloads your pick with a progress bar (Ctrl-C
   pauses; running setup again continues where it stopped).
2. **Cloud providers.** Choose any of Anthropic Claude, OpenAI, Google Gemini and OpenRouter.
   For each, setup shows where to create a key, reads it without echoing it, checks it with a
   free request to the provider, lists the models the key can use, and saves the key and your
   chosen model in `.env` (mode 600). A rejected key is never saved. If your shell already
   exports a different key (e.g. in `~/.bashrc`), setup warns you, since that one would win.
3. **Default model** for new chats.

API use is billed by each provider per request and is separate from chat subscriptions such as
ChatGPT Plus, Claude Pro or Gemini Advanced.

The rest of this section is the same thing by hand.

### Local models with Ollama (private and free)

1. Install Ollama from [ollama.com/download](https://ollama.com/download/linux).
2. Pull a model that supports **tool calling**. The assistant needs it to run commands, and
   models without it are hidden from the model list.

   | Model | Download | Memory | Good for |
   |---|---|---|---|
   | `gemma4:26b` | ~18 GB | 32 GB+ | Best all-rounder in our tests; can see pictures |
   | `qwen3-coder:30b` | ~19 GB | 32 GB+ | Fastest; good with commands |
   | `gpt-oss:120b` | ~65 GB | 96 GB+ | Most thorough; slower |
   | `gpt-oss:20b` | ~14 GB | 24 GB+ | Mid-size machines |
   | `gemma4:12b` | ~8 GB | 16 GB+ | Most laptops and desktops; can see pictures |
   | `qwen3:4b` | ~2.5 GB | 8 GB | The smallest that works: simple tasks only, slow without a GPU |

   On a PC with 8 GB of memory and no graphics card, a cloud model works much better; a small
   local model is still useful when something must stay private. The assistant automatically
   gives local models a smaller context window on such machines (`LA_OLLAMA_CTX`), so the model
   and the rest of the desktop fit in memory.

   ```bash
   ollama pull gemma4:12b
   ```
3. Start the assistant and pick the model with `/models` then `/model N`, or start with it:
   `linux-assistant --model ollama:gemma4:12b`. To make it the default for `/local`, set
   `LA_OLLAMA_MODEL=gemma4:12b` in `.env` (see [CONFIGURATION.md](CONFIGURATION.md)).

Models under 3B parameters are marked as likely too small: they tend to make up commands or
misuse tools.

### Cloud models

| Provider | Create a key | Saved as | Model setting |
|---|---|---|---|
| Anthropic Claude | [console.anthropic.com](https://console.anthropic.com/settings/keys) | `ANTHROPIC_API_KEY` | `LA_CLAUDE_MODEL` (optional) |
| OpenAI | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | `OPENAI_API_KEY` | `LA_OPENAI_MODEL` |
| Google Gemini | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `GEMINI_API_KEY` | `LA_GEMINI_MODEL` |
| OpenRouter | [openrouter.ai/keys](https://openrouter.ai/keys) | `OPENROUTER_API_KEY` | `LA_OPENROUTER_MODEL` |

By hand: save the key, and for the last three a model id, where only you can read them:

```bash
cp .env.example .env
chmod 600 .env
nano .env        # e.g. OPENAI_API_KEY=sk-...  and  LA_OPENAI_MODEL=<a model id from your account>
```

Alternatively, export the variables in your shell. A key exported by the shell wins over `.env`;
for Claude, if the shell's key is rejected, the assistant tries the one in `.env`.

The `.env` file is listed in `.gitignore`, so it is never committed.

## Voice (optional)

`./install.sh --voice` does all of this. By hand:

1. Install the system packages from the table above.
2. Install the Python packages: `.venv/bin/pip install -e '.[voice]'`
3. Download the Piper voice:
   ```bash
   mkdir -p models/piper && cd models/piper
   for f in en_US-lessac-medium.onnx en_US-lessac-medium.onnx.json; do
     curl -fLO "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/$f"
   done
   ```

The speech recognition model (faster-whisper `small.en`, about 500 MB) downloads itself into
`models/whisper/` the first time you talk.

## Upgrading

```bash
cd linux-assistant
git pull
./install.sh          # same options as before, e.g. --voice
```

Chats and settings in `~/.local/state/linux-assistant/` carry over.

## Uninstalling

```bash
cd linux-assistant
./install.sh --uninstall                     # removes the launcher and .venv
cd .. && rm -rf linux-assistant              # the program, downloaded voice models and .env
rm -rf ~/.local/state/linux-assistant        # optional: chats, settings, audit log, backups
```

Files the assistant created for you are in `~/LinuxAssistant`; delete that folder too if you
don't want them. Ollama and its models are separate; see Ollama's documentation to remove them.

## Checking the install

```bash
linux-assistant --help
cd linux-assistant && .venv/bin/python -m unittest discover -s tests
```

The test suite uses fake models and temporary folders. It never contacts a model, needs no API
key, and changes nothing on your system.
