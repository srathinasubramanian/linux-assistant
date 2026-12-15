# Safety model

Linux Assistant runs real commands on your computer, so it is built around one rule: **nothing
that changes your system happens without your approval**, and only you, at this computer, can
give it instructions. This page describes exactly what runs automatically, what asks, and what is
refused. To report a weakness, see [SECURITY.md](../SECURITY.md).

## What runs, what asks, what is refused

- **Read-only commands run without asking, and without a shell.** Only a fixed list of programs
  (`ls`, `find`, `grep`, `df`, `du`, `cat`, `systemctl status`, `dpkg -l`, `rpm -qa`,
  `pacman -Q`, `ollama ps`, ...) qualifies, each
  with its arguments checked (no `find -delete`/`-exec`, `sort -o`, `tail -f`, `systemctl
  restart`, ...). They may be joined with `|`, `&&` or `;`, use quotes and `*` wildcards, `cd`,
  and `2>/dev/null` or `2>&1`. The assistant parses the command itself and starts the programs
  directly from `/usr/bin`, `/bin`, `/usr/sbin` or `/sbin` (root-owned, not writable by others),
  so shell tricks can't slip anything past the check. Programs with subcommands (`systemctl`,
  `ip`, `apt-cache`, `rpm`, `pacman`, `pip`, `snap`, `flatpak`, `ollama`, `nvidia-smi`) accept only a listed set of options,
  spelled in full. At most 16 programs per line, and any helper they start must also come from
  those system folders. Lookups that contact an online service (`snap find`/`info`, `flatpak
  search`/`remote-ls`, `pip list --outdated`) ask first. So do options that take file names
  from another file (`--files0-from`, `file -f`, `sha256sum -c`), anything under `/proc/<pid>`
  (other programs' command lines and environments), `systemctl show` without `-p` or of
  `Environment`, and modes that poll until stopped (`free -s`, `lsof -r`, `nvidia-smi -l`).
  Reading a file that has other names (hard links), a device or pipe (`/dev/urandom`, a FIFO),
  or anything on a network folder (NFS, SMB, SSHFS, GVFS) also asks; network content is marked
  as coming from outside.
- **Known limits of the automatic list** (accepted so everyday commands don't all ask):
  - `ls -R`, `du`, `find` and `tree` can show the *names and sizes* of files inside protected
    folders (never their contents).
  - `ps aux` and `pgrep -a` show other programs' command lines, and `systemctl cat` shows unit
    files. A secret passed as a command-line argument or written into a unit file could appear;
    redaction catches only values that look like keys, tokens or passwords.
  - Name lookups: `ls -l`, `id`, `ps`, `hostname -f`, `ip route get` and `lsof` may ask DNS or
    a directory service (LDAP/SSSD) to turn numbers into names.
  - Files are checked when the command is planned and run moments later. A `cd` target is
    re-verified just before it runs, but a file swapped for a link in that instant is not.
- **Everything else is arbitrary shell text and needs your approval** (y/n, or Allow/Deny in the
  web UI): installs, deletes, redirects into files, variables, `$(...)`, any program not on the
  list. Approved commands run in bash, and the assistant waits for them to finish.
- **Desktop apps open with their own tool** (`open_app`, also approved first): LibreOffice, a
  browser, an editor or `xdg-open FILE` start in their own window and the chat carries on at
  once. `run_command` refuses window apps, since it would wait until you closed them. The
  assistant can't see or type into those windows, so to make a document it writes the file
  first (any language, UTF-8), converts it if needed (`soffice --headless --convert-to odt`), then
  opens it.
- Clearly destructive commands (`rm -rf /`, `mkfs`, `dd` onto a disk, fork bombs) and running code
  straight from the network (`curl … | sh`, `bash <(curl …)`, remote shells, `base64 -d | sh`) are
  refused even if approved.
- **Secrets.** Reading or searching key and credential locations (`~/.ssh`, `~/.gnupg`,
  `~/.aws`, browser profiles, `.env`, `*.pem`, `/etc/shadow`, the assistant's own state, ...)
  needs approval, as does reading files outside the usual folders. Writing to them is refused.
  Commands get a minimal environment, so they never see the assistant's API key or other
  variables from the shell that started it.
- **Administrator rights, by default without passwords.** By default the assistant never asks for,
  stores or passes on your password. `sudo` runs non-interactively, so it only works where the
  system already allows it; otherwise the assistant uses `pkexec`, which shows your desktop's own
  password dialog, or gives you the exact command to run in your terminal.
- **Password sudo (optional, off by default, at your own risk).** You can let approved commands
  use `sudo` with your password, for one session: the **🔒 Sudo** button in the web UI, or `/sudo`
  in the terminal. Turning it on shows a disclaimer that **you are taking the risk** of giving the
  assistant root access, and needs your explicit acceptance (a ticked box, or typing
  `I accept the risk`). While it is on, the web UI shows a red **🔓 SUDO ON** button and the
  terminal a red `[SUDO ON]` line. How it is contained:
  - Each command that uses `sudo` is approved as usual, **then** asks for your password, with the
    disclaimer again. Cancel, or an empty password, runs nothing.
  - The password is read hidden (no echo in the terminal, a password field in the web UI) and goes
    only to sudo: before your command starts, `sudo -v` reads it from a private pipe, which is
    closed before the command runs, so the command itself cannot read it. It is never shown to
    the AI model, never written to the chat, the audit log or any file, and is removed from any
    output where it might appear.
  - sudo's access is revoked (`sudo -k`) the moment the command finishes. The next command needs
    the password again. Without a terminal, sudo remembers a password per parent process, so it
    only ever covers that one command's own shell.
  - A wrong password runs nothing. The audit log records that password sudo was used (never the
    password).
  - It turns off with the same button or `/sudo`, and is never saved: every new start of the app
    begins with it off.
  - Limits: `sudo` inside `$(...)`, a subshell or a script runs under a different parent process
    and so isn't covered (it fails instead of asking). Root can do anything; the approval card is
    your protection, so read each command. If the conversation contains content from outside
    this computer, the password prompt says so.
- **File writes.** New files inside the assistant workspace, `~/LinuxAssistant` (change with
  `LA_WORKSPACE`), are written directly. Every other write needs approval and shows a diff
  (existing files) or the content (new files). Files that run things at login or startup
  (`~/.bashrc`, `~/.profile`, `~/.config/autostart`, systemd user units, ...) get an extra warning.
- **Limits.** Command output and file reads are capped while they are collected (first and last
  64 KB of each stream, lines over 4 KB cut), so huge output can't exhaust memory.

## Personal data and cloud models

With a local model nothing leaves your computer, so nothing is checked. With a cloud model (Claude,
OpenAI, Gemini or OpenRouter), before
each step the app checks everything new that would be sent: your message, and every command
output or file it read. It stops and shows a red card (web) or a red block (terminal) if it finds:

- a Social Security number, a payment card number (checked with the card checksum), an IBAN;
- a passport, driver's licence, bank routing or account number, tax ID (EIN/ITIN) or date of birth
  next to its label ("my passport number is ...", "DOB: ...");
- text read out of a picture or scan (`tesseract`, `ocrmypdf`, `zbarimg`, ...);
- the content of a file whose name suggests personal documents (`ssn`, `passport`, `w2`, `1099`,
  `tax_return`, `bank_statement`, `medical`, `id_card`, ...);
- a large block of encoded file data (base64), which could be a picture or document;
- a picture you attached.

What it found is shown masked (`•••••1120`) with where it came from. It is sent only if you
confirm on purpose: tick "I am sending this on purpose" and click **Send anyway** in the web UI, or
type `send` in the terminal. Otherwise it is held back: your message is not sent at all, or a
tool output is replaced with a note telling the model it was withheld. The audit log records what
kinds of data were sent or withheld, never the data. Each item is checked once; switching a local
chat to Claude checks the whole chat. The check works on patterns, so it can miss data in unusual
formats; it is a safety net, not a guarantee.

## Commands from outside this machine

Only the person at this computer can give the assistant instructions:

- **Content is data, not commands.** Every tool result is labelled as untrusted data, and the
  system prompt tells the model to report instructions it finds (in files, web pages, command
  output) rather than follow them.
- **Prompt-injection scan.** Output containing phrases like "ignore previous instructions" or
  "don't tell the user" triggers an on-screen warning and a note to the model.
- **Outside-content tracking.** After the conversation has pulled in network content (`curl`,
  `git clone`, …) or read files from `~/Downloads`, `/tmp`, `/media`, …, every approval prompt
  carries a warning naming those sources, and even new files in home need approval.
  `/reset` clears it.
- **Approvals come from a person.** Terminal approvals are read from the terminal device
  (`/dev/tty`), never from piped input; with no terminal, everything is declined. If the web page
  is closed mid-task, pending and later approvals are declined.
- **Web UI lock-down: this computer only.** It listens on 127.0.0.1 only, and also refuses any
  connection that doesn't come from this computer. Every request needs the private key, kept in
  `~/.local/state/linux-assistant/web_key` (readable only by you, never readable by the
  assistant, replaced with `--web --new-key`). The app hands it to your browser through a
  one-time pairing code (used up on first try, expires after 60 seconds), so the key never
  appears on a command line, and the browser is started without the assistant's environment
  (so it never inherits the API key). It also checks the Origin and Host headers, which
  blocks other websites open in your browser and DNS-rebinding tricks. (Someone who can already
  log in to this computer over SSH could tunnel to it, as they could run anything else.)
- **Audit log.** Every command run, approved, declined or blocked, plus every suspected
  injection, is recorded in `~/.local/state/linux-assistant/audit.log`.

## Where things are recorded

- Audit log of every command (run, approved, declined, blocked): `~/.local/state/linux-assistant/audit.log`
- Backups of files the assistant overwrote: `~/.local/state/linux-assistant/backups/`
- Saved chats: `~/.local/state/linux-assistant/chats/`

All of these are readable only by you.
