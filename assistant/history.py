"""Saved conversations: a store of chat files plus a Session that records and resumes them."""
from __future__ import annotations


import contextlib
import datetime
import fcntl
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

from . import images as imagelib
from .agent import DEFAULT_MODEL, Agent, CloudConsentNeeded, normalize_spec
from .providers import is_cloud_spec
from .tools import Hooks

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "linux-assistant"
CHAT_DIR = STATE_DIR / "chats"
SETTINGS = STATE_DIR / "settings.json"
ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def load_settings() -> dict:
    try:
        data = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_setting(key: str, value) -> None:
    """Change one setting, keeping the others."""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _atomic_write(SETTINGS, json.dumps({**load_settings(), key: value}))
    except OSError:
        pass


RETENTION_CHOICES = (0, 30, 90, 180, 365)     # days; 0 keeps chats forever


def retention_days() -> int:
    days = load_settings().get("retention_days", 0)
    return days if days in RETENTION_CHOICES else 0


def default_model() -> str:
    """The model picked last, so new chats start with it."""
    model = load_settings().get("model")
    return model if isinstance(model, str) and model else DEFAULT_MODEL


def _atomic_write(path: Path, data: str) -> None:
    """Write via a uniquely named temporary file (0600) in the same folder, then rename."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def remember_model(spec: str) -> None:
    save_setting("model", spec)


ON_DISK = "_on_disk"   # in-memory only: this chat dict was read from or written to disk


class ChatConflict(Exception):
    """The chat was changed by another window since this one loaded it."""


class ChatDeleted(Exception):
    """The chat was deleted (in another window) after this one loaded it."""


TRANSCRIPT_KINDS = {"user", "reply", "error", "step", "exit", "text", "notice", "approval", "model"}


def check_chat(chat, chat_id: str | None = None) -> dict:
    """Raise ValueError unless chat has the shape this program writes."""
    if not isinstance(chat, dict):
        raise ValueError("chat file does not hold a chat")
    if not isinstance(chat.get("id"), str) or (chat_id and chat["id"] != chat_id):
        raise ValueError("chat file has the wrong id")
    for k in ("title", "created", "updated"):
        if not isinstance(chat.get(k, ""), str):
            raise ValueError(f"chat file has an invalid {k}")
    if not isinstance(chat.get("rev", 0), int) or not isinstance(chat.get("state", {}), dict):
        raise ValueError("chat file is damaged")
    if not isinstance(chat.get("pinned", False), bool):
        raise ValueError("chat file has an invalid pinned flag")
    transcript = chat.get("transcript")
    if not isinstance(transcript, list) or not all(
            isinstance(e, dict) and e.get("kind") in TRANSCRIPT_KINDS
            and all(isinstance(e.get(k, ""), str) for k in ("text", "summary", "detail", "reason",
                                                           "label", "purpose", "command"))
            for e in transcript):
        raise ValueError("chat file has an invalid transcript")
    for e in transcript:
        if "images" in e:
            if not isinstance(e["images"], list) or len(e["images"]) > imagelib.MAX_IMAGES:
                raise ValueError("chat file has invalid pictures")
            for t in e["images"]:
                imagelib.check_thumb(t)
    return chat


def _chat_text(chat: dict) -> str:
    """What a search looks through: the title and the messages (not tool output)."""
    parts = [chat.get("title", "")]
    parts += [e.get("text", "") for e in chat.get("transcript", []) if e.get("kind") in ("user", "reply")]
    return "\n".join(parts)


class ChatStore:
    """One JSON file per chat, readable only by you (0600 in a 0700 folder)."""

    def __init__(self, root: Path = CHAT_DIR):
        self.root = Path(root)
        # path -> (mtime_ns, size, list item, search text): only changed files are read again,
        # so the list stays quick however many chats pile up.
        self._cache: dict = {}

    def _path(self, chat_id: str) -> Path:
        if not ID_RE.match(chat_id or ""):   # ids come from the browser: no path tricks
            raise ValueError(f"bad chat id {chat_id!r}")
        return self.root / f"{chat_id}.json"

    @staticmethod
    def new_id() -> str:
        return datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)

    @contextlib.contextmanager
    def _locked(self):
        """One writer at a time across windows and processes."""
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read(self, path: Path) -> dict | None:
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    def _entries(self) -> list[tuple[dict, str]]:
        out, seen = [], set()
        for p in self.root.glob("*.json"):
            try:
                st = p.stat()
            except OSError:
                continue
            seen.add(p)
            hit = self._cache.get(p)
            if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
                out.append((hit[2], hit[3]))
                continue
            try:
                chat = check_chat(json.loads(p.read_text()), p.stem)
            except (OSError, ValueError):
                continue
            item = {k: chat.get(k) for k in ("id", "title", "created", "updated", "model", "model_label")}
            item["model"] = item["model"] or chat.get("backend")   # chats saved before model picking
            item["pinned"] = bool(chat.get("pinned"))
            text = _chat_text(chat)
            self._cache[p] = (st.st_mtime_ns, st.st_size, item, text)
            out.append((item, text))
        for p in set(self._cache) - seen:
            del self._cache[p]
        return out

    def list(self, limit: int = 5000) -> list[dict]:
        items = [dict(i) for i, _ in self._entries()]
        items.sort(key=lambda c: c.get("updated") or "", reverse=True)
        return items[:limit]

    def search(self, query: str, limit: int = 100) -> list[dict]:
        """Chats whose title or messages contain every word of the query: [{"id", "snippet"}]."""
        words = [w for w in query.lower().split() if w][:8]
        if not words:
            return []
        hits = []
        for item, text in self._entries():
            low = text.lower()
            if all(w in low for w in words):
                at = low.find(words[0])
                start = max(0, at - 40)
                if start:                       # begin at a word, not in the middle of one
                    space = text.find(" ", start, at)
                    start = space + 1 if space != -1 else at
                snippet = ("…" if start else "") + " ".join(text[start:at + 80].split())
                hits.append({"id": item["id"], "snippet": snippet[:140], "updated": item.get("updated") or ""})
        hits.sort(key=lambda h: h["updated"], reverse=True)
        return [{"id": h["id"], "snippet": h["snippet"]} for h in hits[:limit]]

    def update_meta(self, chat_id: str, title: str | None = None, pinned: bool | None = None) -> None:
        """Rename or pin a saved chat without moving it in the list."""
        path = self._path(chat_id)
        with self._locked():
            chat = self._read(path)
            if chat is None:
                raise ChatDeleted(chat_id)
            check_chat(chat, chat_id)
            if title is not None:
                chat["title"] = title
            if pinned is not None:
                chat["pinned"] = pinned
            chat["rev"] = chat.get("rev", 0) + 1
            _atomic_write(path, json.dumps(chat))

    def prune(self, days: int, keep: str | None = None) -> int:
        """Delete chats not touched for more than `days` days. Pinned chats, and `keep` (the open
        chat), always stay. Returns how many were deleted."""
        if days <= 0:
            return 0
        cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(timespec="seconds")
        old = [i["id"] for i, _ in self._entries()
               if not i.get("pinned") and i["id"] != keep and (i.get("updated") or "") < cutoff]
        for chat_id in old:
            self.delete(chat_id)
        return len(old)

    def load(self, chat_id: str) -> dict:
        try:
            data = json.loads(self._path(chat_id).read_text())
        except json.JSONDecodeError as e:
            raise ValueError(f"chat file is damaged: {e}") from None
        chat = check_chat(data, chat_id)
        # Chats saved before revisions existed have rev 0, same as a never-saved chat. Remember
        # that this one came from disk, so a stale window can't recreate it after a delete.
        chat[ON_DISK] = True
        return chat

    def save(self, chat: dict) -> None:
        """Save if nobody else changed or deleted the chat since it was loaded (chat["rev"])."""
        path = self._path(chat["id"])
        rev = chat.get("rev", 0)
        with self._locked():
            on_disk = None
            with contextlib.suppress(ValueError):
                on_disk = self._read(path)
            if on_disk is None and (rev > 0 or chat.get(ON_DISK)):
                raise ChatDeleted(chat["id"])
            disk_rev = on_disk.get("rev", 0) if isinstance(on_disk, dict) else 0
            if on_disk is not None and disk_rev != rev:
                raise ChatConflict(chat["id"])
            stored = {k: v for k, v in chat.items() if k != ON_DISK}
            _atomic_write(path, json.dumps({**stored, "rev": rev + 1}))
            chat["rev"] = rev + 1
            chat[ON_DISK] = True

    def delete(self, chat_id: str) -> None:
        path = self._path(chat_id)
        with self._locked():
            path.unlink(missing_ok=True)


class Session:
    """An Agent plus the chat it is writing to. Records what the user sees, so a saved chat can
    be shown again, and the model's own history, so it can be continued."""

    def __init__(self, store: ChatStore, model: str, hooks: Hooks, voice: bool = False):
        self.store = store
        self.base = hooks
        self.agent = Agent(model, self._recording_hooks(), voice=voice)
        self.chat = self._blank()

    def _blank(self) -> dict:
        return {"id": ChatStore.new_id(), "rev": 0, "title": "", "created": _now(),
                "updated": _now(), "model": self.agent.backend.spec,
                "model_label": self.agent.backend.label(), "transcript": [], "state": {}}

    def _record(self, entry: dict) -> None:
        self.chat["transcript"].append(entry)

    def _recording_hooks(self) -> Hooks:
        base = self.base

        def approve(summary, detail, reason):
            ok = base.approve(summary, detail, reason)
            self._record({"kind": "approval", "summary": summary, "detail": detail,
                          "reason": reason, "ok": bool(ok)})
            return ok

        def event(kind, payload):
            if kind == "tool_start":
                self._record({"kind": "step", "purpose": payload.get("purpose", ""),
                              "command": payload.get("command", "")})
            elif kind == "tool_end" and payload.get("code") not in (0, None):
                self._record({"kind": "exit", "code": payload["code"]})
            elif kind in ("text", "notice"):
                self._record({"kind": kind, "text": payload.get("text", "")})
            base.event(kind, payload)

        # The sudo password goes straight through: never recorded in the chat.
        return Hooks(approve=approve, event=event, password=base.password, privacy=base.privacy)

    def _save(self) -> None:
        if not any(e["kind"] == "user" for e in self.chat["transcript"]):
            return   # don't litter the list with empty chats
        self.chat["updated"] = _now()
        self.chat["model"] = self.agent.backend.spec
        self.chat["model_label"] = self.agent.backend.label()
        self.chat["state"] = self.agent.export_state()
        if self.chat.get("unsaved"):
            return
        try:
            self.store.save(self.chat)
        except ChatDeleted:
            # Deleted in another window: don't bring it back.
            self.chat["unsaved"] = True
            self.base.event("notice", {"text": "This chat was deleted in another window, so it "
                                               "is no longer saved. Start a new chat to keep saving."})
        except ChatConflict:
            # Another window added turns: keep both by saving this one as a copy.
            old_title = self.chat["title"]
            self.chat.pop(ON_DISK, None)
            self.chat.update(id=ChatStore.new_id(), rev=0,
                             title=(old_title[:50] + " (copy)") if old_title else "(copy)")
            self.store.save(self.chat)
            self.base.event("notice", {"text": f"\"{old_title}\" was changed in another window; "
                                               "this conversation was saved as a copy so neither "
                                               "loses any turns."})

    def ask(self, text: str, images: list | None = None, thumbs: list | None = None) -> str:
        if self.agent.is_cloud() and self.agent.local_only_results():
            raise CloudConsentNeeded(self.agent.cloud_summary())
        images = [imagelib.check(p) for p in images or []][:imagelib.MAX_IMAGES]
        if images and not self.agent.backend_sees_images():
            from .agent import ImagesUnsupported
            raise ImagesUnsupported(self.agent.backend.label())
        if not self.chat["title"]:
            title = text or ("Picture" if images else "")
            self.chat["title"] = title if len(title) <= 60 else title[:57] + "…"
        entry = {"kind": "user", "text": text}
        if images:
            entry["images"] = [imagelib.check_thumb(t) for t in (thumbs or [])][:len(images)]
        self._record(entry)
        try:
            reply = self.agent.ask(text, images or None)
        except Exception as e:
            self._record({"kind": "error", "text": f"{type(e).__name__}: {e}"})
            self._save()
            raise
        self._record({"kind": "reply", "text": reply})
        self._save()
        return reply

    def new(self) -> None:
        """Start a new chat with the current model; the old one stays saved."""
        self.agent.reset()
        self.chat = self._blank()

    def set_model(self, spec: str, consent: str | None = None) -> str:
        """Switch model in the middle of this chat; the conversation continues.

        Moving to a cloud model when local models have run tools needs consent, because their
        output (file contents, command output) has so far stayed on this machine:
        consent="send" sends the whole conversation, consent="fresh" starts a new cloud chat and
        leaves this one as it is. Without consent, raises CloudConsentNeeded."""
        spec = normalize_spec(spec)
        pending = is_cloud_spec(spec) and bool(self.agent.local_only_results())
        if spec == self.agent.backend.spec and not (pending and consent):
            return self.agent.backend.label()
        if pending:
            if consent == "fresh":
                self.new()
            elif consent == "send":
                self.agent.allow_cloud()
                self._record({"kind": "notice", "text": "You agreed to send this conversation, "
                              "including output from local tools, to the cloud model."})
            else:
                raise CloudConsentNeeded(self.agent.cloud_summary())
        changed = spec != self.agent.backend.spec
        self.agent.set_model(spec)
        label = self.agent.backend.label()
        if self.chat["transcript"] and changed:
            self._record({"kind": "model", "spec": spec, "label": label})
        self.chat["model"], self.chat["model_label"] = spec, label
        remember_model(spec)
        self._save()
        return label

    def open(self, chat_id: str) -> dict:
        chat = self.store.load(chat_id)
        if chat.get("state"):
            self.agent.load_state(chat["state"])
        else:
            self.agent.reset()
            self.agent.set_model(chat.get("model") or default_model())
        self.chat = chat
        return chat

    def delete(self, chat_id: str) -> None:
        self.store.delete(chat_id)
        if self.chat["id"] == chat_id:
            self.new()

    def update_meta(self, chat_id: str, title: str | None = None, pinned: bool | None = None) -> None:
        if title is not None:
            title = " ".join(str(title).split())[:80]
            if not title:
                raise ValueError("the name can't be empty")
        if chat_id == self.chat["id"]:
            # The open chat: change it here too, so its next save doesn't look like a conflict.
            if title is not None:
                self.chat["title"] = title
            if pinned is not None:
                self.chat["pinned"] = bool(pinned)
            if not self.chat.get(ON_DISK) or self.chat.get("unsaved"):
                return          # not saved yet: the change goes in with its first save
        self.store.update_meta(chat_id, title=title, pinned=None if pinned is None else bool(pinned))
        if chat_id == self.chat["id"]:
            self.chat["rev"] += 1
