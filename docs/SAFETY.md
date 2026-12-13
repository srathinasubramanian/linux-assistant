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
- **Administrator rights without passwords.** The assistant never asks for, stores or passes on
  your password. `sudo` runs non-interactively, so it only works where the system already allows
  it; otherwise the assistant uses `pkexec`, which shows your desktop's own password dialog, or gives
  you the exact command to run in your terminal.
- **File writes.** New files inside the assistant workspace, `~/LinuxAssistant` (change with
  `LA_WORKSPACE`), are written directly. Every other write needs approval and shows a diff
  (existing files) or the content (new files). Files that run things at login or startup
  (`~/.bashrc`, `~/.profile`, `~/.config/autostart`, systemd user units, ...) get an extra warning.
- **Limits.** Command output and file reads are capped while they are collected (first and last
  64 KB of each stream, lines over 4 KB cut), so huge output can't exhaust memory.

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
- **Web UI lock-down.** It listens on 127.0.0.1 only and needs the secret key printed at launch
  (in the URL after `#`, new every launch). It also checks the Origin and Host headers, which
  blocks other websites and DNS-rebinding tricks. Use `ssh -L 8765:localhost:8765 <host>` to
  reach it from another computer.
- **Audit log.** Every command run, approved, declined or blocked, plus every suspected
  injection, is recorded in `~/.local/state/linux-assistant/audit.log`.

## Where things are recorded

- Audit log of every command (run, approved, declined, blocked): `~/.local/state/linux-assistant/audit.log`
- Backups of files the assistant overwrote: `~/.local/state/linux-assistant/backups/`
- Saved chats: `~/.local/state/linux-assistant/chats/`

All of these are readable only by you.
