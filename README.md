# Linux Assistant

An AI assistant that operates your Linux computer when you ask it to: find and organise files,
install or remove software, check disk space, services, hardware and logs, write documents and
open apps. Talk to it in the **terminal**, in a **web page**, or by **voice**.

It works with **local models through [Ollama](https://ollama.com)** (private, free, nothing leaves
your computer) or **Claude models through the Anthropic API**, and you can switch between them in
the middle of a conversation.

**Safety first:** read-only commands (`ls`, `df`, `ps`, `systemctl status`, ...) run straight
away after a strict check. Anything that changes your system (installs, deletes, writing files
outside its workspace, admin tasks) is shown to you and waits for your yes. It never asks for or
handles your password, and it treats text from files, web pages and command output as data, never
as instructions. Details: [docs/SAFETY.md](docs/SAFETY.md).

```
you> how much disk space is left, and what is using most of my home folder?
  $ df -h / /home
  $ du -sh ~/* 2>/dev/null | sort -rh | head -10
Your root disk has 212 GB free of 1 TB. The biggest folders in your home are Videos (84 GB),
Downloads (31 GB) ...

you> install vlc

Approval needed (runs with administrator privileges)
  Install VLC from the Ubuntu archive
  pkexec apt-get install -y vlc
Allow? [y/n]
```

## Supported systems

| Distribution family | Examples | Status |
|---|---|---|
| Debian | Ubuntu 22.04 / 24.04, Debian 12, Linux Mint, Pop!_OS | Main platform; installer and tests verified on Ubuntu 22.04, 24.04 and Debian 12 |
| Fedora / RHEL | Fedora 41, Rocky / Alma Linux 9 | Installer and tests verified on Fedora 41 |
| openSUSE | Tumbleweed, Leap 15.6 | Installer and tests verified on Tumbleweed |
| Arch | Arch, Manjaro, EndeavourOS | Supported by the code and installer; not yet tested |

It needs Linux with Python 3.11 or newer, on x86-64 or ARM64. The assistant detects your
distribution and uses its package manager (apt, dnf, zypper or pacman). Flatpak and Snap work
wherever they are installed. A desktop (GNOME, KDE, ...) is only needed for opening apps and the
graphical password prompt; everything else also works over SSH.

## Quick install

```bash
git clone https://github.com/srathinasubramanian/linux-assistant.git
cd linux-assistant
./install.sh            # add --voice for speech input and output
```

The installer checks for Python, offers to install missing system packages (it shows the exact
`sudo` command and asks first), creates a private Python environment in `.venv`, and adds a
`linux-assistant` command. Then pick at least one model:

- **Local (free, private):** install [Ollama](https://ollama.com) and pull a model that supports
  tools, for example `ollama pull qwen3-coder:30b` (about 19 GB, needs a GPU with at least 24 GB of
  memory or plenty of RAM) or `ollama pull qwen3:8b` (about 5 GB, runs on most computers).
- **Claude (cloud):** get an API key from the [Anthropic Console](https://console.anthropic.com/),
  then `cp .env.example .env && chmod 600 .env` and put the key in `.env`.

Full instructions, manual install and uninstalling: [docs/INSTALL.md](docs/INSTALL.md).

## Start

```bash
linux-assistant                  # chat in the terminal
linux-assistant --web            # chat in your browser (prints a private link)
linux-assistant --voice          # spoken replies; press Enter on an empty line to talk
linux-assistant "is my firewall on?"   # one question, then exit
```

## Documentation

- [Installation](docs/INSTALL.md): per-distribution setup, models, voice, upgrading, uninstalling
- [Usage](docs/USAGE.md): terminal commands, web UI, switching models, chat history, voice
- [Safety model](docs/SAFETY.md): what runs automatically, what asks, what is refused, and why
- [Configuration](docs/CONFIGURATION.md): settings and where files are kept
- [Troubleshooting](docs/TROUBLESHOOTING.md): API key errors, Ollama, voice, slow local models
- [Contributing](CONTRIBUTING.md) and [reporting security issues](SECURITY.md)

## Privacy

With a local model, nothing leaves your computer. With a Claude model, the conversation
(including the output of commands it runs and files it reads) is sent to Anthropic; recognisable
secrets such as keys, tokens and passwords are removed first, and switching an existing local chat
to Claude asks before sending it. Chats, settings and the audit log stay in
`~/.local/state/linux-assistant/`, readable only by you. The project collects no telemetry.

## License

[MIT](LICENSE). Use it, change it and share it freely.

Linux Assistant is an independent project and is not affiliated with Anthropic, Ollama or any
Linux distribution. It runs commands on your computer: read what you approve.
