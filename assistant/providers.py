"""Cloud model providers: which ones exist, where their keys live, and how to check a key.

Keys are read from the environment or the project's .env file (mode 0600). Nothing here ever
prints, logs or returns a key."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass

import httpx

ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")


@dataclass(frozen=True)
class Provider:
    name: str          # used in model specs: "<name>:<model>"
    label: str
    key_env: str
    model_env: str
    base_url: str
    key_url: str       # where the user creates a key
    key_prefix: str    # what keys usually start with (a hint only)
    api: str           # "anthropic" or "openai" (OpenAI-compatible chat completions)
    default_model: str = ""


PROVIDERS: dict[str, Provider] = {p.name: p for p in [
    Provider("claude", "Anthropic Claude", "ANTHROPIC_API_KEY", "LA_CLAUDE_MODEL",
             "https://api.anthropic.com", "https://console.anthropic.com/settings/keys",
             "sk-ant-", "anthropic", "claude-opus-5-5"),
    Provider("openai", "OpenAI", "OPENAI_API_KEY", "LA_OPENAI_MODEL",
             "https://api.openai.com/v1", "https://platform.openai.com/api-keys", "sk-", "openai"),
    Provider("gemini", "Google Gemini", "GEMINI_API_KEY", "LA_GEMINI_MODEL",
             "https://generativelanguage.googleapis.com/v1beta/openai",
             "https://aistudio.google.com/apikey", "AIza", "openai"),
    Provider("openrouter", "OpenRouter (many models, one key)", "OPENROUTER_API_KEY",
             "LA_OPENROUTER_MODEL", "https://openrouter.ai/api/v1", "https://openrouter.ai/keys",
             "sk-or-", "openai"),
]}

CLOUD_KINDS = set(PROVIDERS)


def is_cloud_spec(spec: str) -> bool:
    return spec.split(":", 1)[0] in CLOUD_KINDS


# --- The .env file --------------------------------------------------------------------------------

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def read_env(path: str = ENV_FILE) -> dict[str, str]:
    """KEY=value pairs from the .env file (empty values left out)."""
    out: dict[str, str] = {}
    try:
        with open(path) as f:
            for line in f:
                m = _LINE.match(line)
                if m and not line.lstrip().startswith("#"):
                    value = m.group(2).strip().strip("'\"")
                    if value:
                        out[m.group(1)] = value
    except OSError:
        pass
    return out


def write_env(updates: dict[str, str], path: str = ENV_FILE) -> None:
    """Set KEY=value lines in the .env file, keeping every other line and comment. Written to
    a private temporary file and renamed, so the file is never briefly readable by others."""
    for k, v in updates.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) or "\n" in v or "\r" in v:
            raise ValueError("invalid .env entry")
    lines: list[str] = []
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = ["# Linux Assistant settings and API keys. Keep this file private (chmod 600).",
                 "# Written by `linux-assistant --setup`; you can also edit it by hand."]
    left = dict(updates)
    for i, line in enumerate(lines):
        m = _LINE.match(line)
        if m and not line.lstrip().startswith("#") and m.group(1) in left:
            lines[i] = f"{m.group(1)}={left.pop(m.group(1))}"
    lines += [f"{k}={v}" for k, v in left.items()]
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".env.", suffix=".tmp")   # created 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def get_key(provider: Provider, path: str = ENV_FILE) -> str | None:
    """The key to use: the environment wins over .env (same rule as the rest of the app)."""
    return os.environ.get(provider.key_env) or read_env(path).get(provider.key_env)


def get_model(provider: Provider, path: str = ENV_FILE) -> str:
    return (os.environ.get(provider.model_env) or read_env(path).get(provider.model_env)
            or provider.default_model)


def configured(path: str = ENV_FILE) -> list[Provider]:
    """Providers that have a key and (for the OpenAI-style ones) a chosen model."""
    return [p for p in PROVIDERS.values() if get_key(p, path) and get_model(p, path)]


# --- Checking a key -------------------------------------------------------------------------------

def client(base_url: str, timeout: float = 20) -> httpx.Client:
    """All HTTP for providers goes through here (tests swap in a fake transport)."""
    return httpx.Client(base_url=base_url, timeout=timeout)


def auth_headers(provider: Provider, key: str) -> dict[str, str]:
    if provider.api == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    headers = {"Authorization": f"Bearer {key}"}
    if provider.name == "openrouter":
        headers["X-Title"] = "Linux Assistant"
    return headers


@dataclass
class KeyCheck:
    status: str              # "ok", "rejected" or "unknown"
    message: str = ""
    models: list | None = None


_SKIP = re.compile(r"embed|whisper|tts|dall-e|image|audio|realtime|transcribe|moderation|search|"
                   r"aqa|imagen|veo|babbage|davinci|computer-use|-live|codex", re.I)


def chat_models(provider: Provider, data: dict) -> list[str]:
    """Model ids from a provider's /models answer that can chat with tools, best first."""
    items = data.get("data") or data.get("models") or []
    rows = []
    for m in items:
        mid = str(m.get("id") or m.get("name") or "").removeprefix("models/")
        if not mid or _SKIP.search(mid):
            continue
        if provider.name == "openrouter" and "tools" not in (m.get("supported_parameters") or []):
            continue
        if provider.name == "gemini" and "gemini" not in mid:
            continue
        if provider.name == "openai" and not re.match(r"(gpt-|o\d)", mid):
            continue
        rows.append((m.get("created") or 0, mid))
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return list(dict.fromkeys(mid for _, mid in rows))


def check_key(provider: Provider, key: str) -> KeyCheck:
    """Ask the provider whether the key works, with a free request (listing models)."""
    path = "/v1/models" if provider.api == "anthropic" else "/models"
    if provider.name == "openrouter":
        path = "/key"        # /models is public there, so it can't tell a bad key
    try:
        with client(provider.base_url) as http:
            r = http.get(path, headers=auth_headers(provider, key))
            if r.status_code in (401, 403):
                return KeyCheck("rejected", f"{provider.label} rejected the key "
                                f"(HTTP {r.status_code}). Check that you copied all of it.")
            if r.status_code == 400 and provider.name == "gemini" and "API key" in r.text:
                return KeyCheck("rejected", "Google rejected the key. Check that you copied all of it.")
            if r.status_code >= 400:
                return KeyCheck("unknown", f"{provider.label} answered HTTP {r.status_code}; the "
                                "key could not be confirmed.")
            if provider.name == "openrouter":
                r = http.get("/models")
                if r.status_code >= 400:
                    return KeyCheck("ok", models=[])
            if provider.api == "anthropic":
                return KeyCheck("ok", models=[m.get("id") for m in r.json().get("data", [])])
            return KeyCheck("ok", models=chat_models(provider, r.json()))
    except (httpx.HTTPError, ValueError) as e:
        return KeyCheck("unknown", f"Could not reach {provider.label} ({type(e).__name__}). "
                        "Check your internet connection.")
