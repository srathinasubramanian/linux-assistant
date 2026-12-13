# Installation

## Requirements

- Linux on x86-64 or ARM64, with Python **3.11 or newer**
- About 300 MB of disk for the program (more for voice and for local models)
- At least one model:
  - **Ollama** for local models, or
  - an **Anthropic API key** for Claude models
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
| `--uninstall` | Remove the launcher and `.venv`; your chats and files stay |

The installer:

1. detects your distribution from `/etc/os-release`;
2. finds Python 3.11+; if it or its `venv` module is missing, it shows the `sudo` command that
   would install it and asks before running it;
3. creates `.venv` inside the project folder and installs the Python packages there (nothing is
   installed system-wide);
4. links `~/.local/bin/linux-assistant` to the program;
5. tells you what is left to set up (a model, an API key).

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

### Local models with Ollama (private and free)

1. Install Ollama from [ollama.com/download](https://ollama.com/download/linux).
2. Pull a model that supports **tool calling**. The assistant needs it to run commands, and
   models without it are hidden from the model list.

   | Model | Download | Good for |
   |---|---|---|
   | `qwen3-coder:30b` | ~19 GB | Best local results; needs a 24 GB+ GPU or 32 GB+ RAM |
   | `qwen3:14b` | ~9 GB | Good balance on a 12–16 GB GPU |
   | `qwen3:8b` | ~5 GB | Most laptops and desktops |
   | `llama3.1:8b` | ~5 GB | Alternative small model |

   ```bash
   ollama pull qwen3:8b
   ```
3. Start the assistant and pick the model with `/models` then `/model N`, or start with it:
   `linux-assistant --model ollama:qwen3:8b`. To make it the default for `/local`, set
   `LA_OLLAMA_MODEL=qwen3:8b` (see [CONFIGURATION.md](CONFIGURATION.md)).

Models under 3B parameters are marked as likely too small: they tend to make up commands or
misuse tools.

### Claude models (cloud)

1. Create an API key in the [Anthropic Console](https://console.anthropic.com/). API use is
   billed by Anthropic.
2. Save it where only you can read it:
   ```bash
   cp .env.example .env
   chmod 600 .env
   nano .env        # ANTHROPIC_API_KEY=sk-ant-...
   ```
   Alternatively, export `ANTHROPIC_API_KEY` in your shell. A key exported by the shell wins over
   `.env`; if the assistant finds that the shell's key is rejected, it tries the one in `.env`.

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
