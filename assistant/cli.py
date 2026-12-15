"""Terminal front end:  python -m assistant  [--model SPEC | --backend claude|local] [--voice] [--web]"""

import argparse
import os
import sys
import unicodedata

from .tools import Hooks

DIM, BOLD, YELLOW, RED, GREEN, CYAN, RESET = (
    "\033[2m", "\033[1m", "\033[33m", "\033[31m", "\033[32m", "\033[36m", "\033[0m")
if not sys.stdout.isatty():
    DIM = BOLD = YELLOW = RED = GREEN = CYAN = RESET = ""

HELP = """Commands:
  /models           list the models you can use
  /model N          switch to model N from /models; the chat continues with it
  /claude  /local   switch to the default cloud / local model (chat continues)
  /voice            toggle voice (speak replies; press Enter on an empty line to talk)
  /new              start a new chat (the current one stays saved)
  /history          list saved chats
  /open N           continue saved chat number N from /history
  /delete N         delete saved chat number N
  /sudo             turn password sudo on or off for this session (asks you to accept the risk)
  /hints            show or hide the command hints above the prompt
  /quit             exit"""

HINTS = "/models · /model N · /history · /open N · /new · /voice · /help · /quit"


def fmt(text: str) -> str:
    """Show Markdown bold and `code` with terminal styling instead of raw symbols."""
    import re
    text = re.sub(r"`([^`\n]+)`", lambda m: f"{CYAN}{m.group(1)}{RESET}", text)
    text = re.sub(r"\*\*(?=\S)(.+?)\*\*", lambda m: f"{BOLD}{m.group(1)}{RESET}", text)
    return re.sub(r"^(\s*)#{1,6}\s+(.*)$", lambda m: f"{m.group(1)}{BOLD}{m.group(2)}{RESET}",
                  text, flags=re.MULTILINE)


def show_history(items: list) -> None:
    if not items:
        print(f"{DIM}No saved chats yet.{RESET}")
        return
    for i, c in enumerate(items, 1):
        when = (c.get("updated") or "").replace("T", " ")[:16]
        tag = f" · {c['model_label']}" if c.get("model_label") else ""
        print(f"  {BOLD}{i:>2}{RESET}  {c.get('title') or '(untitled)'}  {DIM}{when}{tag}{RESET}")


def show_transcript(transcript: list, last: int = 6) -> None:
    """Print the last few exchanges of a resumed chat."""
    shown = [e for e in transcript if e["kind"] in ("user", "reply", "error")][-last:]
    if len(shown) < sum(e["kind"] in ("user", "reply", "error") for e in transcript):
        print(f"{DIM}  … earlier messages hidden{RESET}")
    for e in shown:
        who = f"{GREEN}{BOLD}you>{RESET}" if e["kind"] == "user" else f"{BOLD}assistant>{RESET}"
        print(f"{who} {fmt(e['text'])}")


def tty_password(prompt: str) -> str | None:
    """Read a password from the controlling terminal with echo off. None if there is no terminal
    or the user pressed Ctrl+C / Ctrl+D. Never reads piped stdin."""
    import termios
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return None
    try:
        old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ECHO | termios.ECHONL)
        os.write(fd, prompt.encode())
        termios.tcsetattr(fd, termios.TCSAFLUSH, new)
        data = bytearray()
        try:
            while not data.endswith(b"\n"):
                chunk = os.read(fd, 1024)
                if not chunk:
                    return None
                data += chunk
        finally:
            termios.tcsetattr(fd, termios.TCSAFLUSH, old)
            os.write(fd, b"\n")
        return data.decode(errors="replace").rstrip("\r\n") or None
    except (OSError, termios.error, KeyboardInterrupt):
        return None
    finally:
        os.close(fd)


def sudo_password(command: str, warning: str) -> str | None:
    print(f"\n{RED}{BOLD}⚠ Root access requested{RESET} for this command:")
    print(f"  {CYAN}{visible(command)}{RESET}")
    print(f"{RED}{BOLD}⚠ YOU ARE TAKING THE RISK of allowing sudo (root) access to this computer.{RESET}")
    print(f"{YELLOW}{visible(warning)}{RESET}")
    pw = tty_password(f"{RED}{BOLD}sudo password (Enter alone cancels): {RESET}")
    if not pw:
        print(f"{DIM}Cancelled: not run.{RESET}")
    return pw


def privacy_check(findings: list) -> bool:
    """Personal data is about to go to the cloud model: show it (masked) and send only if the
    user types 'send'."""
    print(f"\n{RED}{BOLD}⚠ STOPPED: this looks like personal data, about to be sent to the cloud "
          f"model's provider:{RESET}")
    for f in findings:
        print(f"  {RED}•{RESET} {BOLD}{visible(f['kind'])}{RESET} {DIM}{visible(f['masked'])}{RESET}"
              f"\n    in {visible(f['where'])}")
    print(f"{YELLOW}Once sent it leaves this computer and can't be taken back. If you didn't mean to "
          f"share it, don't send it (or switch to a local model with /local).{RESET}")
    a = tty_input(f"{RED}{BOLD}Type 'send' to send it anyway, on purpose (anything else holds it "
                  f"back): {RESET}")
    ok = a is not None and a.strip().lower() == "send"
    print("Sending it as you asked." if ok else "Held back: not sent.")
    return ok


def toggle_sudo(executor) -> None:
    from .tools import SUDO_DISCLAIMER
    if executor.sudo_enabled:
        executor.sudo_enabled = False
        print("Password sudo is off. Administrator tasks go back to pkexec.")
        return
    print(f"\n{RED}{BOLD}⚠ Turn on password sudo for this session?{RESET}")
    print(f"{RED}{BOLD}⚠ YOU ARE TAKING THE RISK of allowing sudo (root) access to this computer.{RESET}")
    print(f"{YELLOW}{SUDO_DISCLAIMER}{RESET}")
    a = tty_input(f"{RED}{BOLD}Type 'I accept the risk' to turn it on (anything else cancels): {RESET}")
    if a is not None and a.strip().lower() == "i accept the risk":
        executor.sudo_enabled = True
        print(f"{RED}{BOLD}Password sudo is ON for this session.{RESET} You'll be asked for your "
              f"password for each command that needs it. /sudo turns it off.")
    else:
        print("Not turned on.")


def tty_input(prompt: str) -> str | None:
    """Read a line from the controlling terminal only, never from piped stdin, so approvals
    must come from a person at the keyboard. None if there is no terminal.
    The terminal is opened unbuffered: a text-mode "r+" open needs a seekable file, which a
    terminal isn't, and fails on Python 3.12."""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return None
    try:
        os.write(fd, prompt.encode())
        data = bytearray()
        while not data.endswith(b"\n"):
            chunk = os.read(fd, 1024)
            if not chunk:            # end of input (Ctrl-D)
                break
            data += chunk
    except OSError:
        return None
    finally:
        os.close(fd)
    if not data:
        return None
    return data.decode(errors="replace").rstrip("\r\n")


# --- Line editing: arrow keys, history of earlier requests, Tab completion of /commands --------

COMMANDS = ["/models", "/model ", "/claude", "/local", "/voice", "/new", "/history", "/open ",
            "/delete ", "/sudo", "/hints", "/help", "/quit"]
HISTORY_LINES = 1000


def history_file():
    from .history import STATE_DIR
    return STATE_DIR / "input_history"


def complete_command(text: str, state: int):
    """readline completer: /commands only (requests are free text)."""
    matches = [c for c in COMMANDS if c.startswith(text)] if text.startswith("/") else []
    return matches[state] if state < len(matches) else None


def readline_prompt(prompt: str) -> str:
    """Mark colour codes as zero-width (\\001...\\002) so readline places the cursor right."""
    import re
    return re.sub(r"(\033\[[0-9;]*m)", "\001\\1\002", prompt)


def setup_line_editing() -> bool:
    """Turn on GNU readline for the chat prompt, with history kept privately in the
    assistant's state folder. Approval prompts are read from /dev/tty separately and are
    never recorded. Returns False if readline isn't available or input isn't a terminal."""
    if not sys.stdin.isatty():
        return False
    try:
        import readline
    except ImportError:
        return False
    path = history_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.exists():
            readline.read_history_file(str(path))
    except OSError:
        pass
    readline.set_history_length(HISTORY_LINES)
    readline.set_completer(complete_command)
    readline.set_completer_delims(" \t\n")
    readline.parse_and_bind("tab: complete")
    return True


def save_history(text: str) -> None:
    """Keep the history file current (0600) after every line, so a crash loses nothing.
    Empty lines and immediate repeats aren't kept."""
    import readline
    n = readline.get_current_history_length()
    if n and (not text or (n > 1 and readline.get_history_item(n - 1) == readline.get_history_item(n))):
        readline.remove_history_item(n - 1)
    path = history_file()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        readline.write_history_file(str(path))
    except OSError:
        pass


def visible(text: str) -> str:
    """Show control characters as escapes, so untrusted text in a prompt can't move the cursor,
    clear the screen, recolour or reorder what the user reads. Only what's displayed changes."""
    out = []
    for ch in str(text):
        if ch == "\t":
            out.append("    ")
        elif unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            code = ord(ch)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def approve(summary: str, detail: str, reason: str) -> bool:
    print(f"\n{YELLOW}{BOLD}Approval needed{RESET} {DIM}({visible(reason)}){RESET}")
    print(f"  {visible(summary)}")
    for line in detail.split("\n") or [""]:
        print(f"  {CYAN}{visible(line)}{RESET}")
    sys.stdout.flush()
    while True:
        a = tty_input(f"{YELLOW}Allow? [y/n] {RESET}")
        if a is None:
            print(f"{RED}No terminal to ask on; declined.{RESET}")
            return False
        a = a.strip().lower()
        if a in ("y", "yes"):
            return True
        if a in ("n", "no", ""):
            return False


def offer_unload(before: str, after: str) -> None:
    """After leaving a local model that is still loaded, ask whether to free its memory."""
    from .agent import unload_model, unload_offer
    offer = unload_offer(before, after)
    if not offer:
        return
    a = tty_input(f"{YELLOW}Unload {offer['model']} from memory (frees about {offer['gb']} GB)? "
                  f"[y/n] {RESET}")
    if a is None or a.strip().lower() not in ("y", "yes"):
        print(f"{DIM}{offer['model']} stays loaded (Ollama unloads idle models after a few minutes).{RESET}")
        return
    try:
        unload_model(offer["model"])
        print(f"Unloaded {offer['model']}.")
    except Exception as e:
        print(f"{RED}Could not unload {offer['model']}: {e}{RESET}")


def cloud_consent(summary: dict, label: str) -> str | None:
    """Ask before local tool output goes to a cloud model. Returns "send", "fresh" or None."""
    print(f"\n{YELLOW}{BOLD}Send local tool output to {label}?{RESET}")
    print(f"  So far this chat's {summary['results']} tool results ({summary['chars']} characters of "
          f"command output and file contents) stayed on this machine. Switching sends them to "
          f"the cloud provider; recognisable secrets are redacted.")
    for item in summary["items"]:
        print(f"  {CYAN}{visible(item)}{RESET}")
    if summary["more"]:
        print(f"  {DIM}… and {summary['more']} more{RESET}")
    a = tty_input(f"{YELLOW}[s]end this chat / start a [f]resh cloud chat / [c]ancel: {RESET}")
    a = (a or "").strip().lower()
    return {"s": "send", "send": "send", "f": "fresh", "fresh": "fresh"}.get(a)


CLOUD_NOTE = ("While a cloud model is selected, the output of commands it runs and files it reads "
              "is sent to that model's provider (recognisable secrets are redacted).")


def event(kind: str, payload: dict) -> None:
    if kind == "tool_start":
        if payload.get("purpose"):
            print(f"{DIM}· {payload['purpose']}{RESET}")
        print(f"{DIM}  $ {payload['command']}{RESET}")
    elif kind == "tool_end":
        code = payload.get("code")
        if code not in (0, None):
            print(f"{RED}  exit {code}{RESET}")
    elif kind == "text":
        print(f"{DIM}{payload['text']}{RESET}")
    elif kind == "notice":
        print(f"{RED}{payload['text']}{RESET}")
    elif kind == "waiting":
        print(f"{DIM}… {payload['text']}{RESET}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(prog="assistant", description="Agentic assistant for your Linux machine")
    ap.add_argument("--model", help="model to start with, e.g. claude:claude-opus-5-5 or "
                    "ollama:qwen3-coder:30b (default: the one you picked last)")
    ap.add_argument("--backend", choices=["claude", "local"],
                    help="shortcut for the default cloud or local model")
    ap.add_argument("--voice", action="store_true", help="speak replies and accept spoken requests")
    ap.add_argument("--web", action="store_true", help="start the web UI instead of the terminal chat")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--new-key", action="store_true",
                    help="with --web: replace the web UI's key (if the old one leaked)")
    ap.add_argument("--no-browser", action="store_true",
                    help="with --web: don't open a browser; print the link instead")
    ap.add_argument("--setup", action="store_true",
                    help="guided setup: download a local model and/or add cloud API keys")
    ap.add_argument("request", nargs="*", help="run one request and exit")
    args = ap.parse_args()

    if args.setup:
        from .setup import run
        sys.exit(run())
    if not args.request and not args.model and not args.backend and sys.stdin.isatty():
        from . import setup
        if setup.needs_setup():
            print(f"{BOLD}No AI model is set up yet.{RESET} The guided setup helps you download a "
                  "local model and/or add a cloud API key.")
            if (tty_input("Run it now? [Y/n] ") or "y").strip().lower() in ("y", "yes"):
                setup.run()
                if args.web:
                    print()

    if args.web:
        from .web import serve
        serve(args.model or args.backend, args.port, new_key=args.new_key,
              browser=not args.no_browser)
        return

    from .agent import list_models
    from .history import ChatStore, Session, default_model
    store = ChatStore()
    from .agent import CloudConsentNeeded
    from .voice import VoiceUnavailable
    session = Session(store, args.model or args.backend or default_model(),
                      Hooks(approve=approve, event=event, password=sudo_password,
                            privacy=privacy_check), voice=args.voice)
    agent = session.agent
    listed: list = []
    models: list = []

    if args.request:
        print(fmt(session.ask(" ".join(args.request))))
        return

    mic = False
    if args.voice:
        from . import voice
        mic = voice.has_microphone()
        if not mic:
            print(f"{YELLOW}Replies will be spoken, but requests must be typed: "
                  f"{voice.microphone_help()}{RESET}")

    line_editing = setup_line_editing()
    print(f"{BOLD}Linux assistant{RESET} · {agent.backend.label()} · /help for commands")
    if agent.is_cloud():
        print(f"{DIM}{CLOUD_NOTE}{RESET}")
    hints = True
    while True:
        try:
            if hints:
                print(f"\n{DIM}{HINTS}{RESET}", end="")
            if getattr(getattr(agent, "executor", None), "sudo_enabled", False):
                print(f"\n{RED}{BOLD}[SUDO ON]{RESET} {DIM}password sudo for this session · "
                      f"/sudo turns it off{RESET}", end="")
            prompt = f"\n{GREEN}{BOLD}you>{RESET} "
            if agent.voice and mic:
                prompt = f"\n{GREEN}{BOLD}you>{RESET} {DIM}(Enter to talk){RESET} "
            if line_editing:
                prompt = readline_prompt(prompt)
            text = input(prompt).strip()
            if line_editing:
                save_history(text)
        except (EOFError, KeyboardInterrupt):
            print()
            return

        if agent.voice and not mic and not text:
            from . import voice
            mic = voice.has_microphone()        # connected or switched since the last check?
            if not mic:
                print(f"{YELLOW}{voice.microphone_help()}{RESET}")
                continue
        if agent.voice and mic and not text:
            from . import voice
            print(f"{RED}● recording… press Enter to stop{RESET}")
            try:
                path = voice.record_until_enter()
                try:
                    text = voice.transcribe(path)
                finally:
                    os.unlink(path)
            except (VoiceUnavailable, ValueError, OSError) as e:
                print(f"{RED}Voice input unavailable: {e}{RESET}")
                continue
            print(f"{DIM}heard: {text or '(nothing)'}{RESET}")
        if not text:
            continue

        if text.startswith("/"):
            cmd, _, arg = text[1:].strip().partition(" ")
            cmd, arg = cmd.lower(), arg.strip()
            if cmd in ("quit", "exit", "q"):
                return
            if cmd == "models":
                models = list_models()
                current = agent.backend.spec
                for i, m in enumerate(models, 1):
                    if i == 1 or m["group"] != models[i - 2]["group"]:
                        print(f"{DIM}{'Cloud (sent to the provider)' if m['group'] == 'cloud' else 'Local (Ollama)'}{RESET}")
                    mark = f"{GREEN}●{RESET}" if m["spec"] == current else " "
                    print(f"  {mark} {BOLD}{i:>2}{RESET}  {m['label']}")
                print(f"{DIM}/model N to switch; the chat continues with the new model{RESET}")
            elif cmd in ("model", "claude", "local"):
                if cmd == "model":
                    if not arg:
                        print(f"Using {agent.backend.label()}. /models lists the others.")
                        continue
                    models = models or list_models()
                    if arg.isdigit() and 1 <= int(arg) <= len(models):
                        spec = models[int(arg) - 1]["spec"]
                    elif arg in {m["spec"] for m in models}:
                        spec = arg
                    else:
                        print(f"{RED}Use /models, then /model with a number from the list.{RESET}")
                        continue
                else:
                    spec = cmd
                before = session.agent.backend.spec
                try:
                    try:
                        session.set_model(spec)
                    except CloudConsentNeeded as e:
                        choice = cloud_consent(e.summary, spec.split(":", 1)[-1])
                        if not choice:
                            print("Kept the current model.")
                            continue
                        session.set_model(spec, choice)
                        if choice == "fresh":
                            print("Started a new chat; the previous one is saved unchanged (/history).")
                    print(f"Switched to {agent.backend.label()}. The conversation continues.")
                    if agent.is_cloud():
                        print(f"{DIM}{CLOUD_NOTE}{RESET}")
                    offer_unload(before, session.agent.backend.spec)
                except Exception as e:
                    print(f"{RED}Could not switch: {e}{RESET}")
            elif cmd in ("history", "chats"):
                listed = store.list(30)
                show_history(listed)
                if listed:
                    print(f"{DIM}/open N to continue one, /delete N to remove it{RESET}")
            elif cmd in ("open", "delete"):
                if not listed:
                    listed = store.list(30)
                if not arg.isdigit() or not 1 <= int(arg) <= len(listed):
                    print(f"{RED}Use /history first, then /{cmd} with a number from the list.{RESET}")
                    continue
                chat = listed[int(arg) - 1]
                if cmd == "open":
                    try:
                        loaded = session.open(chat["id"])
                    except Exception as e:
                        print(f"{RED}Could not open chat: {e}{RESET}")
                        continue
                    print(f"{BOLD}Continuing:{RESET} {loaded.get('title')} {DIM}({agent.backend.label()}){RESET}")
                    show_transcript(loaded.get("transcript", []))
                else:
                    a = tty_input(f"Delete \"{chat.get('title')}\"? This can't be undone. [y/n] ")
                    if (a or "").strip().lower() in ("y", "yes"):
                        session.delete(chat["id"])
                        listed = store.list(30)
                        print("Deleted.")
                    else:
                        print("Kept.")
            elif cmd == "voice":
                agent.voice = not agent.voice
                if agent.voice:
                    from . import voice
                    mic = voice.has_microphone()
                print(f"Voice {'on' if agent.voice else 'off'}")
                if agent.voice:
                    print(f"{DIM}Press Enter on an empty line to talk.{RESET}" if mic else
                          f"{YELLOW}Replies will be spoken, but there is no microphone: "
                          f"{voice.microphone_help()}{RESET}")
            elif cmd == "sudo":
                toggle_sudo(agent.executor)
            elif cmd == "hints":
                hints = not hints
                print(f"Command hints {'on' if hints else 'off'}.")
            elif cmd in ("new", "reset"):
                session.new()
                print("New chat started. The previous one is saved; see /history.")
            else:
                print(HELP)
            continue

        try:
            reply = session.ask(text)
        except CloudConsentNeeded:
            print(f"{RED}This chat has local tool output that hasn't been sent to the cloud. "
                  f"Use /model to switch to a local model, or switch again to choose.{RESET}")
            continue
        except KeyboardInterrupt:
            print(f"\n{RED}Interrupted.{RESET}")
            continue
        except Exception as e:
            from .agent import explain_error
            print(f"{RED}Error: {explain_error(e, agent.backend)}{RESET}")
            continue
        print(f"\n{BOLD}assistant>{RESET} {fmt(reply)}")
        if agent.voice:
            from . import voice
            try:
                voice.speak(reply)
            except (VoiceUnavailable, OSError) as e:
                print(f"{RED}Can't speak the reply: {e}{RESET}")


if __name__ == "__main__":
    main()
