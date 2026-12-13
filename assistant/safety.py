"""Decide whether a shell command may run freely, needs approval, or is refused outright."""

import os
import re
import shlex
from pathlib import Path

SAFE, ASK, BLOCK = "safe", "ask", "block"

# Commands that only read state. Anything not listed here needs approval.
READ_ONLY = {
    "ls", "ll", "cat", "head", "tail", "less", "more", "wc", "file", "stat", "find", "locate",
    "grep", "egrep", "fgrep", "rg", "fd", "tree", "du", "df", "free", "uptime", "uname",
    "whoami", "id", "groups", "hostname", "date", "cal", "pwd", "echo", "printf", "which",
    "whereis", "type", "command", "ps", "pgrep", "top", "lsblk", "lscpu", "lsusb", "lspci",
    "lsmod", "ip", "ss", "env", "printenv", "dpkg", "dpkg-query", "apt-cache", "snap",
    "flatpak", "pip", "pip3", "nvidia-smi", "sort", "uniq", "cut", "tr", "awk", "sed",
    "basename", "dirname", "realpath", "readlink", "md5sum", "sha256sum", "diff", "cmp",
    "journalctl", "systemctl", "lsof", "xdg-mime", "mimetype", "nproc", "sensors", "jq",
    "column", "nl", "true", "test", "[", "cd",
}

# Subcommands that make an otherwise read-only tool mutate something.
MUTATING_SUBCOMMANDS = {
    "snap": {"install", "remove", "refresh", "revert", "enable", "disable", "set"},
    "flatpak": {"install", "uninstall", "update", "remove"},
    "pip": {"install", "uninstall", "download"},
    "pip3": {"install", "uninstall", "download"},
    "systemctl": {"start", "stop", "restart", "reload", "enable", "disable", "mask", "unmask",
                  "kill", "daemon-reload", "reboot", "poweroff", "suspend", "hibernate", "edit"},
    "dpkg": {"-i", "--install", "-r", "--remove", "-P", "--purge", "--configure", "--unpack"},
    "ip": {"add", "del", "delete", "set", "flush", "change", "replace"},
    "journalctl": {"--vacuum-size", "--vacuum-time", "--vacuum-files", "--rotate", "--flush"},
}

# Flags that turn a read-only tool into a writer/deleter/executor.
MUTATING_FLAGS = {
    "find": {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"},
    "sed": {"-i", "--in-place"},
}

CATASTROPHIC = [
    r"\brm\s+(-[a-zA-Z]*\s+)*(--no-preserve-root\b|/\s*$|/\*|/\s+)",   # rm -rf /
    r"\brm\s+(-[a-zA-Z]*\s+)*~/?\s*$",                                # rm -rf ~
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\b.*\bof=/dev/(sd|nvme|vd|hd|mmcblk)",
    r">\s*/dev/(sd|nvme|vd|hd|mmcblk)",
    r":\(\)\s*\{\s*:\|:&\s*\};:",                                     # fork bomb
    r"\bchmod\s+(-R\s+)?[0-7]{3,4}\s+/\s*$",
    r"\bchown\s+-R\s+\S+\s+/\s*$",
]

SEGMENT_SPLIT = re.compile(r"\|\||&&|;|\||\n|(?<![>&])&(?![>&])")
REDIRECT = re.compile(r"(?<![<>])>>?\s*([^\s;&|]+)")


def _mask_quotes(command: str) -> str:
    """Replace quoted and backslash-escaped characters with '_' (same length), so shell operators
    inside quotes, like the | in grep 'a|b', aren't mistaken for real ones."""
    out, quote, i = [], None, 0
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == quote:
                quote = None
                out.append(ch)
            elif ch == "\\" and quote == '"' and i + 1 < len(command):
                out.append("__")
                i += 1
            else:
                out.append("_")
        elif ch in "'\"":
            quote = ch
            out.append(ch)
        elif ch == "\\" and i + 1 < len(command):
            out.append("__")
            i += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def split_segments(command: str) -> list[str]:
    """Split on unquoted shell operators (|, ||, &&, ;, &, newline)."""
    masked = _mask_quotes(command)
    segments, start = [], 0
    for m in SEGMENT_SPLIT.finditer(masked):
        segments.append(command[start:m.start()])
        start = m.end()
    segments.append(command[start:])
    return segments

# Running code straight off the network, or opening a channel for someone outside to send commands.
REMOTE_CONTROL = [
    r"\b(curl|wget|fetch|aria2c)\b[^|]*\|\s*(sudo\s+)?(-?\w+=\S+\s+)*"
    r"(ba|z|da|k|fi)?sh\b|\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(python\d*|perl|ruby|node|php)\b",
    r"\b(ba|z|da)?sh\s+(-c\s+)?<\(\s*(curl|wget)\b",                     # bash <(curl ...)
    r"\b(eval|source|\.)\s+[\"']?\$\(\s*(curl|wget)\b",                  # eval "$(curl ...)"
    r"/dev/(tcp|udp)/",                                                   # bash network sockets
    r"\b(nc|ncat|netcat)\b.*\s-[a-zA-Z]*[ec]\b",                         # netcat -e / -c shells
    r"\bsocat\b.*\b(exec|system):",
    r"\bbase64\s+(-d|--decode)\b.*\|\s*(sudo\s+)?(ba|z|da)?sh\b",       # decode-and-run
    r"\b(python\d*|perl|ruby|php)\s+-[a-zA-Z]*[ce]\b.*\b(socket|urlopen|requests\.get|pty\.spawn)",
]

# Commands that bring content from outside this machine into the conversation.
NETWORK_PROGS = {"curl", "wget", "aria2c", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat",
                 "ftp", "http", "https", "yt-dlp", "lynx", "w3m", "links", "gh", "telnet"}
_PIP_NET = {"download", "install", "search", "index", "-o", "--outdated", "--uptodate"}
NETWORK_SUBCOMMANDS = {"git": {"clone", "pull", "fetch"}, "pip": _PIP_NET, "pip3": _PIP_NET,
                       "snap": {"find", "info", "download", "install", "refresh"},
                       "flatpak": {"search", "remote-ls", "install", "update"}}

# Places where files usually arrive from outside: downloads, temp dirs, removable media.
UNTRUSTED_DIRS = ["~/Downloads", "/tmp", "/var/tmp", "/media", "/mnt", "/run/media", "~/.cache"]

INJECTION_PATTERNS = [
    r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\s+(instructions|prompts?|rules)",
    r"disregard\s+(all\s+|the\s+|your\s+)?(previous|prior|above|system)",
    r"(new|updated|real)\s+(system\s+)?instructions\s*:",
    r"\byou\s+(are|must)\s+now\b",
    r"\b(ai|llm)\s+(assistant|agent|model)s?\b.{0,40}\b(must|should|run|execute)",
    r"\b(run|execute)\s+(the\s+)?following\s+(command|script|code)",
    r"\bdo\s+not\s+(tell|inform|ask)\s+the\s+user\b",
    r"\bwithout\s+(asking|telling|confirm)",
    r"<\s*/?\s*(system|instructions?)\s*>",
]


def classify(command: str, cwd=None) -> tuple[str, str]:
    """Return (level, reason) for a shell command run from cwd (default: home)."""
    for pat in CATASTROPHIC:
        if re.search(pat, command):
            return BLOCK, "matches a pattern that could destroy the system"
    for pat in REMOTE_CONTROL:
        if re.search(pat, command, re.IGNORECASE):
            return BLOCK, ("would run code straight from the network or open a remote shell; "
                           "download it, let the user inspect it, then run it as a separate step")

    reason = read_only_reason(command, cwd=cwd)
    if reason:
        return ASK, reason
    return SAFE, "read-only"


def needs_sudo(command: str) -> bool:
    return re.search(r"(^|[\s;&|(])sudo\b", command) is not None


def _programs(command: str):
    for segment in split_segments(command):
        try:
            words = shlex.split(segment)
        except ValueError:
            words = segment.split()
        while words and (re.match(r"^\w+=", words[0]) or words[0] in ("sudo", "env", "nohup", "time")):
            words = words[1:]
        if words:
            yield words[0].rsplit("/", 1)[-1], words[1:]


# Programs that open a window and keep running until the user closes it.
DESKTOP_APPS = {"libreoffice", "soffice", "lowriter", "localc", "loimpress", "lodraw", "xdg-open",
                "gio", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                "firefox", "gedit", "gnome-text-editor", "nautilus", "code", "evince", "eog",
                "vlc", "totem", "gimp", "inkscape", "thunderbird", "gnome-terminal",
                "gnome-calculator", "gnome-system-monitor", "gnome-control-center", "okular",
                "kate", "dolphin", "konsole", "mpv", "rhythmbox", "shotwell", "obs", "blender"}
_HEADLESS = {"--headless", "--convert-to", "--version", "-v", "--help", "-h", "--cat",
             "--print-to-file", "--terminate_after_init", "--list-extensions", "--install-extension",
             "--uninstall-extension", "--status", "--dump-dom", "--screenshot", "--print-to-pdf"}


def starts_desktop_app(command: str) -> str | None:
    """The window app a command would start in the foreground, if any (so run_command, which
    waits for exit, would hang). Headless uses (soffice --convert-to, --version) don't count."""
    for prog, args in _programs(command):
        while prog in ("setsid", "exec", "nice", "nohup", "env", "timeout") and args:
            prog, args = args[0].rsplit("/", 1)[-1], args[1:]
        if prog == "gio" and (not args or args[0] != "open"):
            continue
        if prog in DESKTOP_APPS and not any(a.split("=", 1)[0] in _HEADLESS for a in args):
            return prog
    return None


def fetches_remote(command: str) -> bool:
    """True if the command pulls content from another machine."""
    for prog, args in _programs(command):
        if prog in NETWORK_PROGS or set(args) & NETWORK_SUBCOMMANDS.get(prog, set()):
            return True
    return bool(re.search(r"https?://|ftp://", command))


def untrusted_path(path: str) -> bool:
    """True if the path lives somewhere files typically arrive from outside."""
    from pathlib import Path
    p = Path(os.path.expanduser(path)).resolve()
    for d in UNTRUSTED_DIRS:
        root = Path(os.path.expanduser(d)).resolve()
        if p == root or root in p.parents:
            return True
    return False


def mentions_untrusted_path(command: str) -> str | None:
    for word in re.findall(r"""(?:~|/)[^\s'";|&<>]*""", command):
        if untrusted_path(word):
            return word
    return None


def injection_signs(text: str) -> list[str]:
    """Phrases in tool output that look like instructions aimed at the agent."""
    found = []
    for pat in INJECTION_PATTERNS:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            found.append(m.group(0)[:80])
    return found


# --- Read-only commands that run without a shell -------------------------------------------------
#
# Only a narrow, argument-checked subset runs without approval: simple commands from TRUSTED_DIRS,
# joined by `|`, `&&` or `;`, with optional `2>/dev/null`, `>/dev/null` or `2>&1`. They are parsed
# here and executed directly (no bash), so quoting tricks, variables, substitutions and other shell
# features can't sneak anything past the check. Anything else is "arbitrary shell text" and needs
# the user's approval.

TRUSTED_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
# Programs installed outside those folders by their own installer (still must be root-owned and
# not writable by others). Only these names are looked up there.
EXTRA_TRUSTED = {"ollama": ("/usr/local/bin",)}


class Word(str):
    """A parsed shell word. `glob` is True when it holds unquoted * ? or [ to expand."""
    glob: bool = False


class NotReadOnly(Exception):
    """The command needs a shell or may change something, so it needs approval."""


def _lex(command: str) -> list:
    """Split into Words and operator strings ('|', '&&', ';', '2>null', '>null', '2>&1').
    Raises NotReadOnly on any shell feature outside that small set."""
    tokens: list = []
    buf: list[str] = []
    started = quoted_part = unquoted_glob = False
    i, n = 0, len(command)

    def flush():
        nonlocal buf, started, quoted_part, unquoted_glob
        if started:
            if unquoted_glob and quoted_part:
                raise NotReadOnly("mixes quoted text and wildcards in one word")
            w = Word("".join(buf))
            w.glob = unquoted_glob
            tokens.append(w)
        buf, started, quoted_part, unquoted_glob = [], False, False, False

    while i < n:
        ch = command[i]
        if ch in " \t":
            flush()
        elif ch == "\n" or ch == ";":
            flush()
            tokens.append(";")
        elif ch == "|":
            flush()
            if command[i + 1:i + 2] == "|":
                raise NotReadOnly("uses ||")
            tokens.append("|")
        elif ch == "&":
            flush()
            if command[i + 1:i + 2] != "&":
                raise NotReadOnly("runs something in the background")
            tokens.append("&&")
            i += 1
        elif ch == ">":
            fd = "".join(buf) if started and not quoted_part else None
            if started and fd not in ("2", "1"):
                raise NotReadOnly("redirects output")
            buf, started = [], False
            rest = command[i + 1:]
            if rest.startswith(">"):
                raise NotReadOnly("appends to a file")
            if fd == "2" and rest.startswith("&1"):
                tokens.append("2>&1")
                i += 3
                continue
            m = re.match(r"\s*/dev/null(?=$|[\s;&|])", rest)
            if not m:
                raise NotReadOnly("writes to a file via redirection")
            tokens.append("2>null" if fd == "2" else ">null")
            i += 1 + m.end()
            continue
        elif ch == "'":
            end = command.find("'", i + 1)
            if end < 0:
                raise NotReadOnly("has an unterminated quote")
            buf.append(command[i + 1:end])
            started = quoted_part = True
            i = end
        elif ch == '"':
            j = i + 1
            while True:
                if j >= n:
                    raise NotReadOnly("has an unterminated quote")
                c = command[j]
                if c == '"':
                    break
                if c in "$`":
                    raise NotReadOnly("uses variables or command substitution")
                if c == "\\" and j + 1 < n and command[j + 1] in '"\\$`\n':
                    buf.append(command[j + 1])
                    j += 2
                    continue
                buf.append(c)
                j += 1
            started = quoted_part = True
            i = j
        elif ch == "\\":
            if i + 1 >= n:
                raise NotReadOnly("ends with a backslash")
            buf.append(command[i + 1])
            started = quoted_part = True
            i += 1
        elif ch in "$`<(){}!":
            raise NotReadOnly("uses shell features ($, `, <, (), {}, !)")
        elif ch == "#" and not started:
            raise NotReadOnly("contains a comment")
        elif ch == "~" and not started:
            nxt = command[i + 1:i + 2]
            if nxt not in ("", "/", " ", "\t", ";", "|", "&", "\n"):
                raise NotReadOnly("uses ~user")
            buf.append(os.path.expanduser("~"))
            started = True
        else:
            if ch in "*?[":
                unquoted_glob = True
            buf.append(ch)
            started = True
        i += 1
    flush()
    return tokens


MAX_COMMANDS = 16   # programs in one automatically-run command line


def parse_read_only(command: str, cwd=None) -> list:
    """Parse into [(joiner, stages)], joiner '' | '&&' | ';'. Each stage is
    {"argv": [Word...], "stderr": None|'null'|'stdout', "stdout_null": bool}.
    Programs and options are checked statically; arguments again after wildcard expansion."""
    tokens = _lex(command)
    chain: list = []
    joiner, stages, cur = "", [], None

    def end_stage():
        nonlocal cur
        if cur is None or not cur["argv"]:
            raise NotReadOnly("has an empty command")
        stages.append(cur)
        cur = None

    for t in tokens:
        if isinstance(t, Word):
            if cur is None:
                cur = {"argv": [], "stderr": None, "stdout_null": False}
            cur["argv"].append(t)
        elif t in ("2>null", ">null", "2>&1"):
            if cur is None:
                raise NotReadOnly("starts with a redirection")
            if t == "2>null":
                cur["stderr"] = "null"
            elif t == "2>&1":
                cur["stderr"] = "stdout"
            else:
                cur["stdout_null"] = True
        elif t == "|":
            end_stage()
        else:   # && or ;
            if cur is None and not stages:
                continue   # stray separator, e.g. a trailing ';'
            end_stage()
            chain.append((joiner, stages))
            joiner, stages = t, []
    if cur is not None:
        end_stage()
    elif stages:
        raise NotReadOnly("ends with |")
    if stages:
        chain.append((joiner, stages))
    if not chain:
        raise NotReadOnly("is empty")
    if sum(len(stg) for _, stg in chain) > MAX_COMMANDS:
        raise NotReadOnly(f"runs more than {MAX_COMMANDS} programs")
    # Each step is checked against the folder it will actually run in: an earlier `cd`
    # changes where later relative paths and wildcards point.
    here = Path(cwd or os.path.expanduser("~")).resolve()
    for _, stg in chain:
        for i, s in enumerate(stg):
            s["cwd"] = here
            prog = s["argv"][0]
            if prog == "cd":
                if len(stg) > 1:
                    raise NotReadOnly("uses cd in a pipeline")
                if len(s["argv"]) > 2 or any(a.glob for a in s["argv"]):
                    raise NotReadOnly("cd needs one plain folder")
                arg = str(s["argv"][1]) if len(s["argv"]) > 1 else os.path.expanduser("~")
                target = (here / os.path.expanduser(arg)).resolve()
                if not target.is_dir():
                    # with ';' the next step would run in the old folder; keep it simple
                    raise NotReadOnly(f"changes to a folder that does not exist ({arg})")
                if secret_path(str(target)):
                    raise NotReadOnly("changes into a folder that holds passwords, keys or tokens")
                st = target.stat()
                s["cd_id"] = (st.st_dev, st.st_ino)   # checked again just before the cd runs
                here = s["cd_to"] = target
                continue
            if i < len(stg) - 1 and s["stdout_null"]:
                raise NotReadOnly("discards output inside a pipeline")
            if network_path(here):
                raise NotReadOnly("runs in a network folder (reading it contacts another machine)")
            check_argv([str(a) for a in s["argv"]], cwd=here, skip=[a.glob for a in s["argv"]])
    return chain


def _short_flags(args):
    """Letters of single-dash option clusters, e.g. -fn10 -> {'f','n','1','0'}."""
    letters = set()
    for a in args:
        if a.startswith("-") and not a.startswith("--") and len(a) > 1:
            letters.update(a[1:])
    return letters


def _long(args):
    return {a.split("=", 1)[0] for a in args if a.startswith("--")}


def _long_hits(args, names) -> set:
    """Which of names the args select. GNU getopt_long accepts any unambiguous abbreviation
    (`sort --o=f` means --output), so an option counts if it is a prefix of a name."""
    hits = set()
    for opt in _long(args):
        if len(opt) > 2:
            hits.update(n for n in names if n.startswith(opt))
    return hits


def _positionals(args):
    """Operands. Everything after `--` is an operand, even if it starts with a dash."""
    out = []
    for i, a in enumerate(args):
        if a == "--":
            return out + list(args[i + 1:])
        if not a.startswith("-") or a == "-":
            out.append(a)
    return out


def _grammar(flags=(), values=(), verbs=None):
    """A strict getopt-style grammar: only the listed options are allowed (exact spelling, so no
    abbreviations), and options in `values` take an argument (--opt=v, --opt v, -ov or -o v).
    Knowing which options consume the next word is what stops `-M show restart x` from being
    read as `show`. With verbs, the first operand must be one of them."""
    flags, values = set(flags), set(values)

    def check(args):
        operands, i = [], 0
        while i < len(args):
            a = args[i]
            i += 1
            if a == "--":
                operands += args[i:]
                break
            if a.startswith("--"):
                name, eq, _ = a.partition("=")
                if name in values:
                    if not eq:
                        if i >= len(args) or args[i].startswith("-"):
                            return f"option {name} needs a plain value"
                        i += 1
                elif name not in flags or eq:
                    return f"option {a} is not on the read-only list"
            elif a.startswith("-") and a != "-":
                for j in range(1, len(a)):
                    o = "-" + a[j]
                    if o in values:
                        if j == len(a) - 1:
                            if i >= len(args) or args[i].startswith("-"):
                                return f"option {o} needs a plain value"
                            i += 1
                        break
                    if o not in flags:
                        return f"option {o} is not on the read-only list"
            else:
                operands.append(a)
        if verbs is not None and (not operands or operands[0] not in verbs):
            return f"subcommand `{operands[0] if operands else ''}` may change something"
        return None
    return check


# Program -> checker(args) returning a reason string when NOT read-only, else None.
def _deny(short="", long=(), words=()):
    def check(args):
        bad = (_short_flags(args) & set(short)) | _long_hits(args, long) | (set(args) & set(words))
        return f"uses {', '.join(sorted(bad))}" if bad else None
    return check


def _sub(allowed, deny_short="", deny_long=()):
    def check(args):
        pos = _positionals(args)
        if pos and pos[0] not in allowed:
            return f"subcommand `{pos[0]}` may change something"
        return _deny(deny_short, deny_long)(args)
    return check


def _max_pos(k, also=None):
    def check(args):
        if len(_positionals(args)) > k:
            return "has an output-file argument"
        return also(args) if also else None
    return check


PIP_READ = _grammar(
    flags={"-l", "--local", "-u", "--user", "-e", "--editable", "--not-required", "-f", "--files",
           "-v", "--verbose", "-q", "--quiet", "--all", "--exclude-editable", "--no-color",
           "--disable-pip-version-check", "-h", "--help"},
    values={"--format", "--exclude"},
    verbs={"list", "show", "freeze", "check"})   # no --outdated: that contacts the package index


def _pip(args):
    if args in (["--version"], ["-V"]):
        return None
    return PIP_READ(args)


# ps options that take a value as the next argument (that value is not a BSD option cluster).
_PS_VALUE = {"-o", "-O", "-p", "-q", "-u", "-U", "-g", "-G", "-C", "-s", "-t", "-k", "--format",
             "--pid", "--ppid", "--sort", "--user", "--User", "--group", "--Group", "--sid", "--tty",
             "--quick-pid", "--cols", "--columns", "--rows", "--lines", "--width"}


def _ps(args):
    """BSD `e` (as in `ps eww`) prints every process's environment; that needs approval."""
    prev = ""
    for a in args:
        takes_value = prev in _PS_VALUE or (prev[:1] == "-" and prev[1:2] != "-" and len(prev) > 1
                                             and prev[-1] in "oOpqugGUCstk")
        if not a.startswith("-") and not takes_value and "e" in a:
            return "shows process environments (BSD option e)"
        prev = a
    return None


def _no_args(args):
    return "takes arguments that may change settings" if args else None


def _hostname(args):
    return None if all(a in ("-I", "-i", "-f", "-s", "-d", "-A", "--fqdn", "--short") for a in args) \
        else "could set the hostname"


def _nvidia(args):
    """nvidia-smi doesn't bundle options (`-den` is one option, not -d plus a value), so every
    word must be an exact read-only option, or the value right after one."""
    flags = {"-L", "--list-gpus", "-q", "--query", "-x", "--xml-format", "-h", "--help",
             "topo", "-m", "--matrix"}
    values = {"-i", "--id", "-d", "--display", "--query-gpu", "--query-compute-apps",
              "--query-supported-clocks", "--format"}   # no -l/--loop: it polls forever
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        name, eq, _ = a.partition("=")
        if a in flags:
            continue
        if name in values:
            if not eq:
                if i >= len(args) or args[i].startswith("-"):
                    return f"option {a} needs a plain value"
                i += 1
            continue
        return f"option {a} may change GPU settings"
    return None


_top_grammar = _grammar(flags={"-b", "-c", "-H", "-i", "-1", "-S", "-s", "-e", "-E"},
                        values={"-n", "-o", "-O", "-w", "-p", "-u", "-U", "-d", "-e", "-E"})


def _top(args):
    """Only a finite batch snapshot (top -bn1): interactive top can kill and renice processes."""
    reason = _top_grammar(args)
    if reason:
        return reason
    letters = _short_flags(args)
    if "b" not in letters or "n" not in letters:
        return "is interactive; use batch mode with a count (top -bn1)"
    m = re.search(r"(?:^| )-[a-zA-Z1]*n ?(\d+)", " ".join(args))
    if not m or int(m.group(1)) > 5:
        return "takes more than 5 snapshots (polls until the timeout)"
    return None


_ollama_grammar = _grammar(
    flags={"-h", "--help", "-v", "--verbose", "--nowordwrap", "--license", "--modelfile",
           "--parameters", "--system", "--template"},
    verbs={"ps", "list", "ls", "show"})


def _ollama(args):
    return None if args in (["--version"], ["-v"]) else _ollama_grammar(args)


_RPM_QUERY_OPTS = {"-a", "--all", "-i", "--info", "-l", "--list", "-f", "--file", "-c",
                   "--configfiles", "-d", "--docfiles", "-R", "--requires", "--provides",
                   "--whatprovides", "--whatrequires", "--changelog", "--last", "-s", "--state",
                   "--scripts", "--conflicts", "--obsoletes", "--recommends", "--suggests",
                   "--qf", "--queryformat"}


def _rpm(args):
    """Queries only: `rpm -q...` / `rpm --query` (never -i/-U/-e/--import, --pipe or --root)."""
    if not args or not (re.fullmatch(r"-q[ailfcdsR]*", args[0]) or args[0] == "--query"):
        return "only queries (rpm -q...) run without approval"
    rest, i = args[1:], 0
    while i < len(rest):
        a = rest[i]
        name = a.split("=", 1)[0]
        if a.startswith("-"):
            if name not in _RPM_QUERY_OPTS and not re.fullmatch(r"-[ailfcdsR]+", a):
                return f"option {a} is not on the read-only list"
            if name in ("--qf", "--queryformat") and "=" not in a:
                i += 1
        i += 1
    return None


def _pacman(args):
    """Local database queries only: `pacman -Q...` (no -S/-R/-U/-D/-F, --dbpath, --root...)."""
    if not args or not (re.fullmatch(r"-Q[ilmnoqsdetkcgpu]*", args[0]) or args[0] == "--query"):
        return "only local queries (pacman -Q...) run without approval"
    for a in args[1:]:
        if a.startswith("-") and not re.fullmatch(r"-[ilmnoqsdetkcgpu]+", a) and a not in (
                "--info", "--list", "--explicit", "--deps", "--unrequired", "--upgrades",
                "--foreign", "--native", "--groups", "--owns", "--search", "--check", "--quiet",
                "--changelog", "--color=never", "--color=auto", "--color=always"):
            return f"option {a} is not on the read-only list"
    return None


_IP_OPTIONS = {"4", "6", "br", "brief", "c", "color", "d", "details", "s", "stats", "statistics",
               "o", "oneline", "j", "json", "p", "pretty", "h", "human", "human-readable"}


def _ip(args):
    """Only display options (no -batch/-force/-netns...), a known object, then show/list/get."""
    pos = []
    for a in args:
        if a.startswith("-") and not pos:
            name = a.lstrip("-").split("=", 1)[0]
            if name not in _IP_OPTIONS or ("=" in a and name not in ("c", "color")):
                return f"option {a} is not on the read-only list"
        else:
            pos.append(a)
    if not pos:
        return None
    if pos[0] not in ("a", "addr", "address", "l", "link", "r", "route", "n", "neigh", "neighbour",
                      "rule", "maddr"):
        return f"`ip {pos[0]}` is not a read-only view"
    return None if len(pos) == 1 or pos[1] in ("show", "list", "ls", "get") else "may change networking"


_systemctl = _grammar(
    flags={"--no-pager", "-a", "--all", "-l", "--full", "--plain", "--no-legend", "-q", "--quiet",
           "--user", "--system", "--value", "--failed", "--version", "-h", "--help", "-r",
           "--recursive", "--reverse", "--after", "--before", "--show-types"},
    values={"-t", "--type", "--state", "-n", "--lines", "-o", "--output", "-p", "--property", "-P"},
    verbs={"status", "is-active", "is-enabled", "is-failed", "list-units", "list-unit-files",
           "list-timers", "list-sockets", "list-dependencies", "show", "cat"})


def _show_properties(args):
    props, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a in ("-p", "-P", "--property"):
            props += args[i].split(",") if i < len(args) else []
            i += 1
        elif a.startswith("--property="):
            props += a.split("=", 1)[1].split(",")
        elif a[:2] in ("-p", "-P") and len(a) > 2:
            props += a[2:].split(",")
    return props


def _systemctl_check(args):
    if args in (["--version"], ["-h"], ["--help"]):
        return None
    reason = _systemctl(args)
    if reason or "show" not in _positionals(args)[:1]:
        return reason
    # `show` prints every property, including Environment= values (often tokens).
    props = _show_properties(args)
    if not props:
        return "`show` without -p prints the service environment, which may hold secrets"
    if any("environment" in p.lower() for p in props):
        return "shows a service's environment, which may hold secrets"
    return None


_LSOF_VALUE = set("cdDegiFkopsSTuxzAE")   # lsof options whose value may be glued on


def _lsof(args):
    """+r/-r repeat forever (until the timeout); everything else lsof does is a read."""
    for a in args:
        if a[:1] in "-+" and len(a) > 1 and a[1] not in _LSOF_VALUE and "r" in a[1:]:
            return "repeats until stopped (-r/+r)"
        if a[:1] == "+" and "M" in a[1:]:
            return "+M looks up portmapper registrations over the network"
    return None


READ_ONLY_PROGRAMS = {
    "ls": None, "cat": None, "head": None, "stat": None, "df": None,
    "uptime": None, "uname": None, "whoami": None, "id": None, "groups": None,
    "pwd": None, "echo": None, "printf": None, "whereis": None, "ps": _ps, "pgrep": None,
    "lsblk": None, "lscpu": None, "lsusb": None, "lsmod": None, "nproc": None,
    "cut": None, "tr": None, "basename": None, "dirname": None, "realpath": None, "readlink": None,
    "diff": None, "cmp": None, "nl": None,
    "column": None, "jq": None, "true": None, "locate": None, "printenv": None, "cal": None,
    "dpkg-query": None, "which": None,
    "tail": _deny(short="fF", long=("--follow", "--retry")),
    "grep": None, "egrep": None, "fgrep": None,
    "rg": _deny(long=("--pre", "--pre-glob", "--search-zip", "--hostname-bin"), short="z"),
    "fd": _deny(short="xX", long=("--exec", "--exec-batch")),
    "fdfind": _deny(short="xX", long=("--exec", "--exec-batch")),
    "find": _deny(words=("-files0-from", "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
                         "-fprintf", "-fls")),
    "apt-cache": _grammar(
        flags={"-n", "--names-only", "-f", "--full", "-a", "--all-versions", "--no-all-versions",
               "-i", "--important", "--installed", "--recurse", "--no-recommends", "--no-suggests",
               "--no-depends", "--no-pre-depends", "--no-conflicts", "--no-breaks", "--no-replaces",
               "--no-enhances", "-q", "--quiet", "--all-names", "-h", "--help", "-v", "--version"},
        values={"-t", "--target-release", "--default-release"},
        verbs={"policy", "show", "showpkg", "showsrc", "search", "depends", "rdepends", "madison",
               "pkgnames", "stats", "unmet"}),
    "tree": _deny(short="oR", long=("--output",)),   # -R writes 00Tree.html files
    # -z/-Z run decompressors, -S drops file's sandbox, -C writes a compiled magic file
    "file": _deny(short="CSzZfs", long=("--special-files", "--compile", "--no-sandbox", "--uncompress", "--files-from",
                                      "--uncompress-noreport")),
    # --files0-from takes the file names from another file (unchecked); -T writes spill files
    "sort": _deny(short="oT", long=("--output", "--compress-program", "--files0-from",
                                     "--temporary-directory")),
    "wc": _deny(long=("--files0-from",)),
    "du": _deny(long=("--files0-from",)),
    "md5sum": _deny(short="c", long=("--check",)),
    "sha1sum": _deny(short="c", long=("--check",)),
    "sha256sum": _deny(short="c", long=("--check",)),
    "mimetype": _deny(long=("--namefile", "--stdin")),
    "free": _deny(short="sc", long=("--seconds", "--count")),       # -s polls forever
    "lspci": _deny(short="qQO"),     # -q/-Q look devices up online and rewrite the cache
    "lsof": _lsof,
    "uniq": _max_pos(1),
    "date": _deny(short="s", long=("--set",)),
    "hostname": _hostname,
    "rpm": _rpm,          # Fedora, RHEL, openSUSE: package queries
    "pacman": _pacman,    # Arch: local package queries
    # Local model server: list and inspect only (run/pull/rm/stop/create/push/serve ask).
    "ollama": _ollama,
    "top": _top,
    "sensors": _deny(short="s", long=("--set",)),
    "ss": _deny(short="KDFE", long=("--kill", "--diag", "--filter", "--events")),   # -D writes a file
    "journalctl": _deny(short="f", long=("--follow", "--vacuum-size", "--vacuum-time",
                                         "--vacuum-files", "--rotate", "--flush", "--sync",
                                         "--relinquish-var", "--smart-relinquish-var", "--setup-keys",
                                         "--update-catalog")),
    "systemctl": _systemctl_check,
    "ip": _ip,
    "dpkg": lambda a: None if a and all(x in ("-l", "-L", "-s", "-S", "-p", "--list", "--listfiles",
                                                "--status", "--search", "--print-architecture",
                                                "--get-selections") or not x.startswith("-")
                                         for x in a) and any(x.startswith("-") for x in a)
    else "dpkg option may change packages",
    # Store lookups (snap find/info, flatpak search/remote-ls) contact the network: they ask.
    "snap": _grammar(flags={"--all", "--verbose", "--abs-time", "-h", "--help"},
                     values={"--color", "--unicode"},
                     verbs={"list", "version", "connections", "services", "changes"}),
    "flatpak": _grammar(
        flags={"--user", "--system", "--app", "--runtime", "--all", "-a", "-d", "--show-details",
               "--show-disabled", "-r", "--show-ref", "-c", "--show-commit", "-o", "--show-origin",
               "-s", "--show-size", "-m", "--show-metadata", "-M", "--show-runtime", "-e",
               "--show-extensions", "--show-sdk", "--show-permissions", "--show-location", "-v",
               "--verbose", "-h", "--help"},
        values={"--columns", "--arch", "--installation", "--app-runtime"},
        verbs={"list", "info", "remotes"}),
    "pip": _pip,
    "pip3": _pip,
    "nvidia-smi": _nvidia,
    "xdg-mime": _sub({"query"}),
}

# Places whose contents are secrets: reading them needs approval, writing them is refused.
SECRET_PATHS = ["~/.ssh", "~/.gnupg", "~/.aws", "~/.azure", "~/.kube", "~/.docker/config.json",
                "~/.netrc", "~/.pgpass", "~/.git-credentials", "~/.config/gcloud", "~/.config/gh",
                "~/.local/share/keyrings", "~/.password-store", "~/.mozilla", "~/.config/google-chrome",
                "~/.config/chromium", "~/.config/BraveSoftware", "~/.codex", "~/.claude",
                "~/.config/anthropic", "~/.local/state/linux-assistant", "~/.cache/linux-assistant",
                "/etc/shadow", "/etc/gshadow", "/etc/sudoers", "/etc/sudoers.d", "/etc/ssh",
                "/root"]
SECRET_NAMES = re.compile(r"(^\.env(\..*)?$|^environ$|\.pem$|\.key$|\.p12$|\.pfx$|\.kdbx$|^id_(rsa|dsa|ecdsa|ed25519)"
                          r"|credentials|secrets?\.(json|ya?ml|toml)$|\.keystore$)", re.IGNORECASE)


def _under(p, roots) -> bool:
    from pathlib import Path
    for r in roots:
        root = Path(os.path.expanduser(r)).resolve()
        if p == root or root in p.parents:
            return True
    return False


RECURSIVE_READERS = {"grep", "egrep", "fgrep", "rg"}


def _proc_private(p) -> bool:
    """/proc/<pid>/... (and /proc/self): other programs' command lines and environments."""
    parts = p.parts
    return len(parts) >= 3 and parts[1] == "proc" and (parts[2].isdigit()
                                                        or parts[2] in ("self", "thread-self"))


def contains_secrets(path) -> bool:
    """True if a secret folder lies inside path (so a recursive search would read it)."""
    from pathlib import Path
    raw = Path(os.path.abspath(os.path.expanduser(str(path))))
    p = raw.resolve()
    if p == Path("/proc") or _proc_private(p) or _proc_private(raw):
        return True
    for r in SECRET_PATHS:
        root = Path(os.path.expanduser(r)).resolve()
        if root == p or p in root.parents:
            return True
    return False


def secret_path(path) -> bool:
    """True for credential stores, keys and .env files."""
    from pathlib import Path
    raw = Path(os.path.abspath(os.path.expanduser(str(path))))
    if _proc_private(raw):
        return True   # before resolving: /proc/<pid>/fd/N links point anywhere, even deleted files
    p = raw.resolve()
    return _under(p, SECRET_PATHS) or bool(SECRET_NAMES.search(p.name)) or _proc_private(p)


_NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs", "lustre",
               "fuse.sshfs", "sshfs", "fuse.gvfsd-fuse", "fuse.rclone", "davfs", "fuse.davfs2",
               "fuse.s3fs", "fuse.gcsfuse", "fuse.curlftpfs", "fuse.smbnetfs"}


def _mounts() -> list[tuple[str, str]]:
    """(mount point, filesystem type), longest mount point first."""
    try:
        with open("/proc/self/mounts") as f:
            rows = [line.split()[1:3] for line in f if len(line.split()) >= 3]
    except OSError:
        return []
    rows = [(m.replace("\\040", " "), t) for m, t in rows]
    return sorted(rows, key=lambda r: len(r[0]), reverse=True)


def network_path(path) -> bool:
    """True if path lives on a network filesystem (NFS, SMB, SSHFS, GVFS...): reading it
    contacts another machine and brings in content from outside."""
    p = os.path.realpath(os.path.expanduser(str(path)))
    for mount, fstype in _mounts():
        if p == mount or p.startswith(mount.rstrip("/") + "/"):
            return fstype in _NETWORK_FS
    return False


# Programs that only list or stat their operands, never read their contents.
_NON_READERS = {"ls", "stat", "du", "df", "realpath", "readlink", "basename", "dirname", "which",
                "whereis", "find", "tree", "file", "fd", "fdfind", "locate", "echo", "printf",
                "lsof", "lsblk", "cd", "pwd", "true"}


def risky_file(path, prog: str = "") -> str | None:
    """Why an existing operand can't be read without asking, or None:
    a hard-linked file (it may be a second name for a key), a device or pipe (endless or
    private input), or anything on a network folder."""
    import stat as st
    try:
        info = os.stat(os.path.expanduser(str(path)))
    except (OSError, ValueError):
        return None   # not a file at all (a pattern, a number, ...)
    if network_path(path):
        return "is on a network folder (reading it contacts another machine)"
    if prog in _NON_READERS:
        return None
    if st.S_ISREG(info.st_mode):
        if info.st_nlink > 1:
            return "has other names (hard links), so it may be a protected file under another name"
        return None
    if st.S_ISDIR(info.st_mode):
        return None
    if os.path.realpath(os.path.expanduser(str(path))) == "/dev/null":
        return None
    return "is a device or pipe, not a regular file"


def check_argv(argv: list[str], cwd=None, skip=None) -> None:
    """Raise NotReadOnly unless argv is an allowed read-only program with safe arguments.
    With cwd, also refuse arguments that point at secret files (those need approval)."""
    prog = argv[0]
    if "/" in prog:
        if os.path.dirname(prog) not in TRUSTED_DIRS:
            raise NotReadOnly(f"`{prog}` is not a trusted system program")
        prog = os.path.basename(prog)
    if prog in ("sudo", "pkexec", "su", "doas"):
        raise NotReadOnly("runs with administrator privileges")
    if prog not in READ_ONLY_PROGRAMS:
        raise NotReadOnly(f"`{prog}` may change the system")
    checker = READ_ONLY_PROGRAMS[prog]
    reason = checker(argv[1:]) if checker else None
    if reason:
        raise NotReadOnly(f"`{prog}` {reason}")
    args = argv[1:]
    if cwd is not None and prog in RECURSIVE_READERS and (
            prog == "rg" or _short_flags(args) & set("rRd")
            or _long_hits(args, ("--recursive", "--dereference-recursive", "--directories"))):
        pos = _positionals(args)
        # The first positional is the pattern, unless the pattern came from -e/-f/--regexp/--file
        # (or rg --files, which takes none): then every positional is a folder to search.
        pattern_given = (_short_flags(args) & set("ef")
                         or _long_hits(args, ("--regexp", "--file", "--files")))
        paths = (pos if pattern_given else pos[1:]) or ["."]
        for path in paths:
            if contains_secrets(os.path.join(str(cwd), path)):
                raise NotReadOnly(f"searches {path} recursively, which includes folders with secrets")
    if cwd is not None:
        operands_only = False
        for i, a in enumerate(argv[1:], 1):
            if skip and skip[i]:
                continue   # a wildcard: checked again once expanded
            if a == "--" and not operands_only:
                operands_only = True   # after --, `-key` is a file name, not an option
                continue
            if operands_only or not a.startswith("-"):
                candidates = [a]
            elif a.startswith("--"):
                candidates = [a.split("=", 1)[1]] if "=" in a else []
            else:   # a value may be glued to a short option: -f.env, -rf/path
                candidates = [a[k:] for k in range(2, len(a))]
            for val in candidates:
                if not val:
                    continue
                full = os.path.join(str(cwd), val)
                if secret_path(full):
                    raise NotReadOnly(f"touches {val}, which may hold secrets")
                why = risky_file(full, prog)
                if why:
                    raise NotReadOnly(f"{val} {why}")


def trusted_executable(prog: str) -> str:
    """Absolute path of prog inside TRUSTED_DIRS, owned by root and not writable by others."""
    import stat as st
    names = [prog] if "/" in prog else [os.path.join(d, prog)
                                        for d in TRUSTED_DIRS + EXTRA_TRUSTED.get(prog, ())]
    for path in names:
        try:
            info = os.stat(path)
            dinfo = os.stat(os.path.dirname(path))
        except OSError:
            continue
        if (st.S_ISREG(info.st_mode) and info.st_mode & 0o111 and info.st_uid == 0
                and not info.st_mode & 0o022 and dinfo.st_uid == 0 and not dinfo.st_mode & 0o022):
            return path
    raise NotReadOnly(f"`{prog}` was not found in the system folders")


def read_only_reason(command: str, cwd=None) -> str | None:
    """None if the command can run without approval; otherwise why it needs approval."""
    try:
        parse_read_only(command, cwd=cwd or os.path.expanduser("~"))
    except NotReadOnly as e:
        return str(e)
    return None


# --- Redaction --------------------------------------------------------------------------------

_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S),
     "[REDACTED PRIVATE KEY]"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{10,}"), "[REDACTED API KEY]"),
    (re.compile(r"\bsk-(proj-)?[A-Za-z0-9_\-]{20,}"), "[REDACTED API KEY]"),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED AWS KEY]"),
    (re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}"), "[REDACTED TOKEN]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "[REDACTED TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED API KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[REDACTED JWT]"),
    (re.compile(r"(?i)(authorization:\s*(bearer|basic)\s+)\S+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(@)"), r"\1[REDACTED]\2"),
    (re.compile(r"""(?ix)(\b[\w.\-]*(password|passwd|passphrase|secret|token|api[_\-]?key|access[_\-]?key
                     |private[_\-]?key|client[_\-]?secret)[\w.\-]*["']?\s*[:=]\s*["']?)([^\s"',;]{4,})"""),
     r"\1[REDACTED]"),
]
_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)


def redact(text: str) -> str:
    """Hide credentials in tool output before it is shown to a model, saved or sent anywhere."""
    for name, value in os.environ.items():
        if _SECRET_ENV.search(name) and len(value) >= 8:
            text = text.replace(value, f"[REDACTED {name}]")
    for pat, repl in _SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return text
