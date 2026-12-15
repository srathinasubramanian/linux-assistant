# Linux Assistant

An AI assistant that operates your Linux computer when you ask it to: find and organise files,
install or remove software, check disk space, services, hardware and logs, write documents and
open apps. Talk to it in the **terminal**, in a **web page**, or by **voice**.

It works with **local models through [Ollama](https://ollama.com)** (private, free, nothing leaves
your computer) or **cloud models**: Anthropic Claude, OpenAI, Google Gemini, or any of the many
models on OpenRouter. You can switch between them in the middle of a conversation.

**Safety first:** read-only commands (`ls`, `df`, `ps`, `systemctl status`, ...) run straight
away after a strict check. Anything that changes your system (installs, deletes, writing files
outside its workspace, admin tasks) is shown to you and waits for your yes. By default it never
handles your password; you can turn on password sudo for a session, at your own risk (see
below). It treats text from files, web pages and command output as data, never as instructions. Details: [docs/SAFETY.md](docs/SAFETY.md).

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
`linux-assistant` command. Then a **guided setup** helps you choose your models:

1. **A local model (free, private).** It checks for Ollama and offers to install it, looks at
   your computer's memory, recommends a model that fits (for example `gemma4:26b` on a 32 GB+
   machine, `gemma4:12b` on 16 GB), and downloads it with a progress bar.
2. **Cloud models (optional).** Pick any of Anthropic Claude, OpenAI, Google Gemini and
   OpenRouter. For each it shows where to create an API key, takes the key without showing it on
   screen, checks it with the provider, lets you pick a model, and saves it in `.env` (readable
   only by you).
3. **Which model new chats start with.**

Run it again any time with `linux-assistant --setup`, for example to add a key or another model.

Full instructions, manual install and uninstalling: [docs/INSTALL.md](docs/INSTALL.md).

## Start

```bash
linux-assistant                  # chat in the terminal
linux-assistant --web            # opens the chat in your browser (this computer only)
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

With a local model, nothing leaves your computer. With a cloud model, the conversation
(including the output of commands it runs and files it reads) is sent to that model's provider;
recognisable secrets such as keys, tokens and passwords are removed first, and switching an
existing local chat to a cloud model asks before sending it. Personal data (Social Security, card, bank, passport and similar
numbers, text read from pictures, files named like ID documents, pictures) is **stopped before it is
sent**: you see what was found, masked, and it goes only if you confirm you are sending it on
purpose. Chats, settings and the audit log stay in
`~/.local/state/linux-assistant/`, readable only by you. The project collects no telemetry.

## License

[MIT](LICENSE). Use it, change it and share it freely.

Linux Assistant is an independent project and is not affiliated with Anthropic, OpenAI, Google,
OpenRouter, Ollama or any Linux distribution. It runs commands on your computer: read what you approve.
