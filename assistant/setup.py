"""Guided setup: `linux-assistant --setup` (install.sh runs it at the end of a fresh install).

1. A local model: checks Ollama, recommends a model that fits this machine, downloads it.
2. Cloud models: asks for an API key per provider (hidden input), checks it with the provider,
   lets the user pick a model, and saves both to the project's .env (mode 0600).
3. Which model new chats start with.

Keys are never printed, logged or sent anywhere except the provider they belong to."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time

import httpx

from . import providers
from .providers import PROVIDERS, Provider

# Swapped out by the tests.
ask = input
secret = getpass.getpass
say = print

if sys.stdout.isatty():
    B, DIM, G, Y, R, N = "\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[31m", "\033[0m"
else:
    B = DIM = G = Y = R = N = ""

OLLAMA_INSTALL = "curl -fsSL https://ollama.com/install.sh | sh"

# Local models that call tools reliably, from a comparison on real tasks (docs/CONFIGURATION.md).
# (name, download GB, memory needed GB, why)
LOCAL_MODELS = [
    ("gemma4:26b", 18, 32, "best all-rounder in our tests, careful, can see pictures"),
    ("qwen3-coder:30b", 19, 32, "the fastest, good with commands, no pictures"),
    ("gpt-oss:120b", 65, 96, "the most thorough, slower, for big machines"),
    ("gpt-oss:20b", 14, 24, "good reasoning for mid-size machines"),
    ("gemma4:12b", 8, 16, "for 16 GB machines, can see pictures"),
    ("gemma4:e4b", 10, 12, "small; less reliable at running commands"),
    ("qwen3:4b", 3, 7, "for 8 GB machines: simple tasks only, slow without a GPU"),
]
PREFERENCE = ["gemma4:26b", "gpt-oss:20b", "gemma4:12b", "gemma4:e4b", "qwen3:4b"]


def yes(prompt: str, default: bool = False) -> bool:
    a = ask(prompt + (" [Y/n] " if default else " [y/N] ")).strip().lower()
    return default if not a else a in ("y", "yes")


def heading(text: str) -> None:
    say(f"\n{B}── {text} {'─' * max(0, 60 - len(text))}{N}")


# --- This machine ---------------------------------------------------------------------------------

def memory_gb() -> float:
    from .agent import memory_gb as total
    return total()


def gpu_info() -> str:
    """e.g. 'NVIDIA GeForce RTX 4090, 24 GB' or '' (only reported, never required)."""
    if not shutil.which("nvidia-smi"):
        return ""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=10).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError):
        return ""
    if not out:
        return ""
    name, _, mem = out[0].partition(",")
    mem = mem.strip()
    return f"{name.strip()}, {round(int(mem) / 1024)} GB" if mem.isdigit() else name.strip()


def recommended(ram: float) -> tuple[list, str | None]:
    """Models that fit in this much memory, and the one to suggest."""
    fits = [m for m in LOCAL_MODELS if m[2] <= ram + 1]
    names = [m[0] for m in fits]
    best = next((n for n in PREFERENCE if n in names), None)
    return fits, best


def models_dir_free_gb() -> float:
    for d in (os.environ.get("OLLAMA_MODELS"), os.path.expanduser("~/.ollama/models"),
              "/usr/share/ollama/.ollama/models", "/var/lib/ollama", os.path.expanduser("~")):
        if d and os.path.isdir(d):
            return shutil.disk_usage(d).free / 1e9
    return 0.0


# --- Ollama ---------------------------------------------------------------------------------------

def ollama_url() -> str:
    from .agent import OLLAMA_URL
    return OLLAMA_URL


def ollama_http(timeout: float | None = 5) -> httpx.Client:
    return httpx.Client(base_url=ollama_url(), timeout=timeout)


def ollama_state() -> str:
    """'running', 'installed' (but not answering) or 'missing'."""
    try:
        with ollama_http(3) as http:
            http.get("/api/version").raise_for_status()
        return "running"
    except httpx.HTTPError:
        return "installed" if shutil.which("ollama") else "missing"


def local_tool_models() -> list[str]:
    """Installed Ollama models that can call tools."""
    out = []
    try:
        with ollama_http(10) as http:
            for m in http.get("/api/tags").json().get("models", []):
                caps = http.post("/api/show", json={"model": m["name"]}).json().get("capabilities") or []
                if "tools" in caps:
                    out.append(m["name"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    return out


def wait_for_ollama(seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ollama_state() == "running":
            return True
        time.sleep(1)
    return False


def pull(model: str) -> bool:
    """Download a model through Ollama's API, with a progress line. Ctrl-C pauses it (Ollama
    keeps what it has, so the next pull continues)."""
    totals: dict[str, tuple[int, int]] = {}
    last = ""
    try:
        with ollama_http(None) as http, http.stream("POST", "/api/pull",
                                                    json={"model": model, "stream": True}) as r:
            if r.status_code >= 400:
                r.read()
                say(f"{R}Ollama couldn't download {model}: {r.text[:200]}{N}")
                return False
            for line in r.iter_lines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("error"):
                    say(f"\n{R}Ollama couldn't download {model}: {ev['error']}{N}")
                    return False
                if ev.get("digest") and ev.get("total"):
                    totals[ev["digest"]] = (int(ev.get("completed") or 0), int(ev["total"]))
                done = sum(c for c, _ in totals.values())
                total = sum(t for _, t in totals.values())
                if total:
                    text = (f"  downloading {model}: {done / 1e9:5.1f} of {total / 1e9:.1f} GB "
                            f"({100 * done // total}%)")
                else:
                    text = f"  {ev.get('status', '')}"
                if text != last and sys.stdout.isatty():
                    sys.stdout.write("\r" + text.ljust(70))
                    sys.stdout.flush()
                last = text
                if ev.get("status") == "success":
                    say(f"\r  {G}✓{N} {model} downloaded".ljust(72))
                    return True
    except KeyboardInterrupt:
        say(f"\n{Y}Download paused. Run setup again (or `ollama pull {model}`) to continue "
            f"where it stopped.{N}")
        return False
    except httpx.HTTPError as e:
        say(f"\n{R}Lost contact with Ollama while downloading ({type(e).__name__}).{N}")
        return False
    say(f"\n{R}The download ended without finishing. Try again later.{N}")
    return False


def setup_local(env_path: str) -> str | None:
    """Returns the local model spec that is ready to use, or None."""
    heading("1. A local model (private: runs on this computer, free)")
    say("Local models keep everything on this machine. They need a fair amount of memory and\n"
        "disk space, and are slower and less capable than the big cloud models.")
    ram, gpu = memory_gb(), gpu_info()
    say(f"This computer: {ram:.0f} GB memory" + (f", GPU: {gpu}" if gpu else ", no NVIDIA GPU found")
        + ".")
    state = ollama_state()
    if state == "missing":
        say(f"\nLocal models run in {B}Ollama{N} (https://ollama.com), which isn't installed.")
        say(f"Its official installer is:  {B}{OLLAMA_INSTALL}{N}\n"
            "It downloads Ollama, installs it system-wide (it asks for your password via sudo)\n"
            "and starts it as a background service.")
        if not yes("Run the official Ollama installer now?"):
            say("Skipped. Install it later from https://ollama.com/download, then run "
                "`linux-assistant --setup` again.")
            return None
        if subprocess.run(["sh", "-c", OLLAMA_INSTALL]).returncode != 0:
            say(f"{R}The Ollama installer failed. See https://ollama.com/download.{N}")
            return None
        say("Waiting for Ollama to start…")
        state = "running" if wait_for_ollama(30) else "installed"
    while state == "installed":
        say(f"\n{Y}Ollama is installed but not running.{N} Start it in another terminal with:\n"
            f"  {B}systemctl start ollama{N}   (if it was installed as a service), or\n"
            f"  {B}ollama serve{N}")
        if ask("Press Enter once it's running, or type s to skip local models: ").strip().lower() == "s":
            return None
        state = "running" if wait_for_ollama(5) else "installed"

    have = local_tool_models()
    fits, best = recommended(ram)
    if have:
        shown = ", ".join(have[:6]) + (f" and {len(have) - 6} more" if len(have) > 6 else "")
        say(f"\nAlready installed and able to run commands: {shown}")
    if not fits:
        say(f"{Y}This computer has too little memory for a local model that can run commands "
            f"reliably. A cloud model (next step) will work much better.{N}")
        if not have and not yes("Choose a local model anyway?"):
            return None
    elif ram < 12:
        say(f"{Y}With {ram:.0f} GB of memory, a local model can only handle simple tasks and is "
            f"slow without a GPU (often a minute or more per step). A cloud model (next step) "
            f"works much better; a local one is still useful for keeping things private.{N}")
    if fits:
        say("\nRecommended for this computer:")
    for i, (name, gb, need, why) in enumerate(fits, 1):
        tags = (f" {G}(installed){N}" if name in have else "") + (f" {B}← suggested{N}" if name == best else "")
        say(f"  {B}{i}{N}  {name:<16} {gb:>3} GB download, needs ~{need} GB memory · {why}{tags}")
    # Suggest the recommended model; if it isn't installed but others are, keep what's there.
    default = (best if best in have or not have else have[0]) or ""
    hint = f"Enter = {default}" if default else "Enter = skip"
    while True:
        a = ask(f"Pick a number, type another Ollama model name, or s to skip ({hint}): ").strip()
        if a.lower() == "s" or (not a and not default):
            return f"ollama:{have[0]}" if have else None
        name = default if not a else fits[int(a) - 1][0] if a.isdigit() and 1 <= int(a) <= len(fits) else a
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-/]*(:[A-Za-z0-9._\-]+)?", name):
            say(f"{R}That isn't a model name.{N}")
            continue
        break
    if name not in have:
        size = next((m[1] for m in LOCAL_MODELS if m[0] == name), None)
        free = models_dir_free_gb()
        if size and free and free < size + 2:
            say(f"{Y}Only {free:.0f} GB of disk space is free; {name} needs about {size} GB.{N}")
            if not yes("Try anyway?"):
                return f"ollama:{have[0]}" if have else None
        say(f"Downloading {name}" + (f" (about {size} GB; this can take a while)" if size else "")
            + ". Ctrl-C pauses it.")
        if not pull(name):
            return f"ollama:{have[0]}" if have else None
        if name not in local_tool_models():
            say(f"{Y}{name} can't run commands (no tool support in Ollama), so the assistant "
                f"can't use it. Pick one from the list instead.{N}")
            return f"ollama:{have[0]}" if have else None
    providers.write_env({"LA_OLLAMA_MODEL": name}, env_path)
    say(f"{G}✓{N} Local model ready: {name}")
    return f"ollama:{name}"


# --- Cloud providers -------------------------------------------------------------------------------

_OPENAI_SKIP = re.compile(r"-pro\b|deep-research|instruct|audio|search|-\d{4}-\d{2}-\d{2}$|-\d{4}$")


def model_choices(p: Provider, found: list | None) -> list[str]:
    if p.name == "claude":
        from .agent import CLAUDE_MODELS
        return list(CLAUDE_MODELS)
    found = found or []
    if p.name == "openai":
        found = [m for m in found if not _OPENAI_SKIP.search(m)]
    return found[:8]


def choose_model(p: Provider, found: list | None, env_path: str) -> str | None:
    options = model_choices(p, found)
    current = providers.get_model(p, env_path)
    default = current if current and (current in options or not options) else (options[0] if options else "")
    if options:
        say(f"  Models you can use with {p.label}:")
        for i, m in enumerate(options, 1):
            say(f"    {B}{i}{N}  {m}" + (f"  {B}← suggested{N}" if m == default else ""))
    else:
        say(f"Type the id of the {p.label} model to use (see the provider's model list).")
    while True:
        a = ask("  Pick a number or type a model id" + (f" (Enter = {default})" if default else "")
                + ": ").strip()
        if not a and default:
            return default
        if a.isdigit() and 1 <= int(a) <= len(options):
            return options[int(a) - 1]
        if a and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:\-/@]{0,120}", a):
            return a
        say(f"{R}Please pick a number from the list or type a model id.{N}")


def setup_provider(p: Provider, env_path: str) -> str | None:
    """Ask for, check and save one provider's key and model. Returns the model spec."""
    say(f"\n{B}{p.label}{N}")
    say(f"  1. Open {B}{p.key_url}{N} and sign in (or create an account).")
    say("  2. Create an API key and copy it. Billing is per use and separate from any chat\n"
        "     subscription (ChatGPT Plus, Claude Pro, Gemini Advanced do not include API use).")
    saved = providers.read_env(env_path).get(p.key_env)
    shell = os.environ.get(p.key_env)
    if saved or shell:
        say(f"  A key is already {'saved' if saved else 'set in your shell'}. Press Enter to keep "
            "it, or paste a new one.")
    for _ in range(3):
        key = secret("  Paste the API key (it stays hidden): ").strip()
        keep = not key and bool(saved or shell)
        if not key and not keep:
            say("  Skipped.")
            return None
        key = key or saved or shell
        if len(key) < 16 or len(key) > 400 or not key.isascii() or any(c.isspace() for c in key):
            say(f"  {R}That doesn't look like an API key (it should be one long line of letters "
                f"and digits). Try again.{N}")
            continue
        if not key.startswith(p.key_prefix):
            say(f"  {Y}Note: {p.label} keys usually start with “{p.key_prefix}”.{N}")
        say(f"  Checking the key with {p.label}…")
        result = providers.check_key(p, key)
        if result.status == "ok":
            say(f"  {G}✓{N} The key works.")
            break
        say(f"  {R}{result.message}{N}")
        if result.status == "unknown" and yes("  Save it anyway?"):
            break
    else:
        say("  Skipped after three tries. Run `linux-assistant --setup` again when you have the key.")
        return None
    model = choose_model(p, result.models, env_path)
    updates = {} if keep and not saved else {p.key_env: key}
    if model and (p.api == "openai" or model != p.default_model):
        updates[p.model_env] = model
    if updates:
        providers.write_env(updates, env_path)
    say(f"  {G}✓{N} Saved in {env_path} (only you can read this file).")
    if shell and shell != key:
        say(f"  {Y}Your shell also sets {p.key_env} (for example in ~/.bashrc or ~/.profile), and "
            f"that one wins over the saved key. Remove or update that line, then open a new "
            f"terminal.{N}")
    return f"{p.name}:{model}"


def setup_cloud(env_path: str) -> list[str]:
    heading("2. Cloud models (smarter and faster; need an account and an API key)")
    say("With a cloud model, what you ask, plus the output of commands it runs and files it\n"
        "reads, is sent to that provider. Recognisable secrets are hidden, and anything that\n"
        "looks like personal data (ID numbers, card numbers, pictures) is stopped for you to\n"
        "confirm first. You can switch between local and cloud models at any time.")
    names = list(PROVIDERS)
    for i, n in enumerate(names, 1):
        p = PROVIDERS[n]
        status = f"{G}key saved{N}" if providers.get_key(p, env_path) else f"{DIM}not set up{N}"
        say(f"  {B}{i}{N}  {p.label:<36} {status}")
    while True:
        a = ask("Which do you want to set up? Numbers separated by commas, or Enter to skip: ").strip()
        if not a:
            return []
        picks = [x.strip() for x in a.split(",") if x.strip()]
        if all(x.isdigit() and 1 <= int(x) <= len(names) for x in picks):
            break
        say(f"{R}Use numbers from the list, e.g. 1 or 1,2.{N}")
    specs = []
    for x in dict.fromkeys(picks):
        spec = setup_provider(PROVIDERS[names[int(x) - 1]], env_path)
        if spec:
            specs.append(spec)
    return specs


# --- Putting it together ---------------------------------------------------------------------------

def choose_default(local: str | None, cloud: list[str], env_path: str) -> str | None:
    ready = ([local] if local else []) + cloud
    for p in providers.configured(env_path):          # set up in an earlier run
        spec = f"{p.name}:{providers.get_model(p, env_path)}"
        if spec not in ready:
            ready.append(spec)
    if not ready:
        return None
    heading("3. Which model should new chats start with?")
    for i, spec in enumerate(ready, 1):
        where = "local, private" if spec.startswith("ollama:") else "cloud"
        say(f"  {B}{i}{N}  {spec.split(':', 1)[1]}  {DIM}({where}){N}")
    while True:
        a = ask("Pick a number (Enter = 1): ").strip() or "1"
        if a.isdigit() and 1 <= int(a) <= len(ready):
            return ready[int(a) - 1]


def run(env_path: str | None = None) -> int:
    env_path = env_path or providers.ENV_FILE
    if not sys.stdin.isatty() and ask is input:
        say("Setup asks questions, so run it in a terminal:  linux-assistant --setup")
        return 2
    say(f"{B}Linux Assistant setup{N}")
    say("This sets up the AI models the assistant uses. You need at least one: a local model\n"
        "(private and free) or a cloud model (needs an API key). You can do both, and run this\n"
        "again any time with:  linux-assistant --setup")
    try:
        local = setup_local(env_path)
        cloud = setup_cloud(env_path)
        default = choose_default(local, cloud, env_path)
    except (KeyboardInterrupt, EOFError):
        say(f"\n{Y}Setup stopped. Anything already saved is kept; run "
            f"`linux-assistant --setup` to finish.{N}")
        return 1
    from .history import remember_model, save_setting
    save_setting("setup_done", True)
    heading("Done")
    if not default:
        say(f"{Y}No model is ready yet.{N} Run `linux-assistant --setup` again once you have "
            "Ollama or an API key.")
        return 1
    remember_model(default)
    say(f"New chats start with {B}{default.split(':', 1)[1]}{N}. Switch any time with /models in "
        "the terminal or the model menu in the web UI.")
    say(f"\n  Start:  {B}linux-assistant{N}         (terminal)\n"
        f"          {B}linux-assistant --web{N}   (browser)\n"
        f"  Guide:  docs/USAGE.md    Safety: docs/SAFETY.md")
    return 0


def needs_setup() -> bool:
    """True on a first run with nothing to talk to: no setup done, no cloud key, no local model."""
    from .history import load_settings
    if load_settings().get("setup_done") or providers.configured():
        return False
    return not local_tool_models()
