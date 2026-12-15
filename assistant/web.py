"""Local web UI: chat, approvals, model picking and push-to-talk voice in the browser.

Binds to 127.0.0.1 only. To use it from another computer, tunnel it:
    ssh -L 8765:localhost:8765 <this-machine>
"""

import asyncio
import contextlib
import itertools
import os
import secrets
import tempfile
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

from .agent import CloudConsentNeeded, ImagesUnsupported, list_models, unload_model, unload_offer
from . import images as imagelib
from .history import (RETENTION_CHOICES, STATE_DIR, ChatStore, Session, default_model,
                      retention_days, save_setting)
from .tools import SUDO_DISCLAIMER, Hooks, audit

STATIC = Path(__file__).parent / "static"
MAX_AUDIO = 25 * 1024 * 1024


class Bridge:
    """Lets the blocking agent thread ask the browser questions and wait for answers."""

    def __init__(self, ws: WebSocket, loop: asyncio.AbstractEventLoop):
        self.ws, self.loop = ws, loop
        self.ids = itertools.count(1)
        self.pending: dict[int, list] = {}   # id -> [Event, answer]
        self.closed = False

    def send(self, msg: dict) -> None:
        """Best effort: once the page is gone, the turn carries on and is saved; it just isn't shown."""
        if self.closed:
            return
        try:
            asyncio.run_coroutine_threadsafe(self.ws.send_json(msg), self.loop).result(timeout=10)
        except Exception:
            self.close()

    def ask(self, msg: dict, timeout: float = 600):
        if self.closed:
            return None   # nobody to ask: treated as "no"
        rid = next(self.ids)
        slot = [threading.Event(), None]
        self.pending[rid] = slot
        self.send({**msg, "id": rid})
        slot[0].wait(timeout)
        self.pending.pop(rid, None)
        return slot[1]

    def answer(self, rid: int, value) -> None:
        slot = self.pending.get(rid)
        if slot:
            slot[1] = value
            slot[0].set()

    def close(self) -> None:
        """The page went away: decline everything still waiting and anything asked later."""
        self.closed = True
        for slot in list(self.pending.values()):
            slot[0].set()

    def hooks(self) -> Hooks:
        return Hooks(
            approve=lambda summary, detail, reason: bool(self.ask(
                {"type": "approve_req", "summary": summary, "detail": detail, "reason": reason})),
            event=lambda kind, payload: self.send({"type": "event", "kind": kind, "payload": payload}),
            password=self.ask_password,
            privacy=lambda findings: self.ask({"type": "privacy_req", "findings": findings}) is True,
        )

    def ask_password(self, command: str, warning: str) -> str | None:
        """Ask the page for the sudo password for this one command. The answer is used once and
        never logged, stored or shown to the model."""
        value = self.ask({"type": "password_req", "command": command, "warning": warning})
        return value if isinstance(value, str) and value else None


KEY_FILE = STATE_DIR / "web_key"
PAIR_SECONDS = 60
LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def web_key(new: bool = False, path: Path | None = None) -> str:
    """The web UI's key: made once, kept in a private file (0600, inside a 0700 folder) and reused
    on every launch so the page can be bookmarked. new=True replaces it (e.g. after it leaked).
    A file that isn't a plain file owned by you and private is replaced as well."""
    import stat
    path = path or KEY_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not new:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as f:
                info = os.fstat(f.fileno())
                key = f.read().strip()
            if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and not info.st_mode & 0o077 and len(key) >= 32 and key.isascii()
                    and all(c.isalnum() or c in "-_" for c in key)):
                return key
        except OSError:
            pass
    key = secrets.token_urlsafe(32)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".web_key-")   # created 0600
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    os.replace(tmp, path)
    return key


def create_app(model: str | None, port: int, token: str, store: ChatStore | None = None,
               local_only: bool = False) -> FastAPI:
    app = FastAPI()
    store = store or ChatStore()
    # Chats older than the chosen retention (if any) are removed at startup; pinned ones stay.
    with contextlib.suppress(OSError):
        store.prune(retention_days())
    # One-time pairing codes: the app opens the browser with one, and the page trades it for the
    # key, so the key itself never shows up in a command line, a window title or history.
    app.state.pair_codes = {}

    def new_pairing_code() -> str:
        import time
        code = secrets.token_urlsafe(24)
        app.state.pair_codes[code] = time.monotonic() + PAIR_SECONDS
        return code
    app.state.new_pairing_code = new_pairing_code
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}

    if local_only:
        @app.middleware("http")
        async def only_this_computer(request: Request, call_next):
            if not request.client or request.client.host not in LOOPBACK:
                return Response("This assistant only accepts connections from its own computer.",
                                status_code=403)
            return await call_next(request)

    def from_here(conn) -> bool:
        return not local_only or bool(conn.client and conn.client.host in LOOPBACK)

    def authorized(headers, supplied: str | None) -> bool:
        # Host: blocks DNS-rebinding pages. Origin: blocks other sites open in your browser.
        # Token: blocks other programs and users on this machine, which can forge headers.
        return (headers.get("host") in hosts and headers.get("origin") in origins
                and supplied is not None and secrets.compare_digest(supplied, token))

    def check(request: Request) -> None:
        if not authorized(request.headers, request.headers.get("x-la-token")):
            raise HTTPException(403, "not authorized")

    @app.post("/pair")
    async def pair(request: Request):
        import time
        try:
            code = str((await request.json()).get("code", ""))
        except (ValueError, AttributeError):
            code = ""
        expiry = app.state.pair_codes.pop(code, None)     # any attempt uses the code up
        if request.headers.get("host") not in hosts or request.headers.get("origin") not in origins:
            raise HTTPException(403, "not authorized")
        if expiry is None or time.monotonic() > expiry:
            raise HTTPException(403, "pairing code expired or already used")
        return {"key": token}

    @app.get("/ping")
    def ping(request: Request):
        # Lets the page tell "server down" apart from "key from an earlier launch". Browsers send
        # no Origin on same-site GETs; the custom header itself can't be sent cross-site.
        supplied = request.headers.get("x-la-token") or ""
        ok = request.headers.get("host") in hosts and secrets.compare_digest(supplied, token)
        return {"key_ok": ok}

    @app.get("/")
    def index(request: Request):
        if request.headers.get("host") not in hosts:
            raise HTTPException(403, "not authorized")
        # no-cache: after an update the browser fetches the new page instead of reusing an old one.
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.post("/transcribe")
    async def transcribe(request: Request, audio: UploadFile = File(...)):
        check(request)
        from . import voice
        data = await audio.read(MAX_AUDIO + 1)
        if len(data) > MAX_AUDIO:
            raise HTTPException(413, "recording too long")
        suffix = Path(audio.filename or "a.webm").suffix
        fd, path = tempfile.mkstemp(suffix=suffix if suffix.isascii() and len(suffix) <= 8 else ".webm")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            text = await asyncio.to_thread(voice.transcribe, path)
        except voice.VoiceUnavailable as e:
            raise HTTPException(503, str(e))
        finally:
            os.unlink(path)
        return {"text": text}

    @app.post("/tts")
    async def tts(request: Request):
        check(request)
        from . import voice
        body = await request.json()
        text = str(body.get("text", "") if isinstance(body, dict) else "")[:2000]
        try:
            wav = await asyncio.to_thread(voice.synthesize, text)
        except voice.VoiceUnavailable as e:
            raise HTTPException(503, str(e))
        return Response(wav, media_type="audio/wav")

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        if not from_here(ws) or not authorized(ws.headers, ws.query_params.get("t")):
            await ws.close(code=1008)
            return
        await ws.accept()
        bridge = Bridge(ws, asyncio.get_running_loop())
        session = Session(store, model or default_model(), bridge.hooks())
        busy = False
        models = await asyncio.to_thread(list_models)

        async def status():
            await ws.send_json({"type": "status", "model": session.agent.backend.spec,
                                "label": session.agent.backend.label(), "busy": busy,
                                "voice": session.agent.voice, "chat_id": session.chat["id"],
                                "sudo": session.agent.executor.sudo_enabled,
                                "sudo_note": SUDO_DISCLAIMER, "retention_days": retention_days(),
                                "pictures": await asyncio.to_thread(session.agent.backend_sees_images)})

        async def chats():
            await ws.send_json({"type": "chats", "items": await asyncio.to_thread(store.list)})

        def run(text: str, images: list, thumbs: list):
            try:
                reply = session.ask(text, images, thumbs)
                bridge.send({"type": "reply", "text": reply})
            except CloudConsentNeeded as e:
                bridge.send({"type": "consent_req", "spec": session.agent.backend.spec,
                             "label": session.agent.backend.label(), "summary": e.summary,
                             "pending_text": text})
            except (ImagesUnsupported, imagelib.BadImage) as e:
                bridge.send({"type": "error", "text": f"Picture not sent: {e}"})
            except Exception as e:
                from .agent import explain_error
                bridge.send({"type": "error", "text": explain_error(e, session.agent.backend)})

        await ws.send_json({"type": "models", "items": models})
        await status()
        await chats()
        try:
            while True:
                msg = await ws.receive_json()
                kind = msg.get("type")
                pics = msg.get("images") if kind == "ask" else None
                if kind == "ask" and not busy and (str(msg.get("text", "")).strip() or pics):
                    pics = pics if isinstance(pics, list) else []
                    thumbs = msg.get("thumbs") if isinstance(msg.get("thumbs"), list) else []
                    if len(pics) > imagelib.MAX_IMAGES or len(thumbs) > len(pics):
                        await ws.send_json({"type": "error", "text": f"Attach at most {imagelib.MAX_IMAGES} pictures per message."})
                        continue
                    busy = True
                    await status()
                    task = asyncio.create_task(asyncio.to_thread(run, str(msg.get("text", "")).strip(),
                                                                 pics, thumbs))

                    async def refresh():
                        try:
                            await status()
                            await chats()
                        except Exception:
                            pass   # the page has gone

                    def done(_t):
                        nonlocal busy
                        busy = False
                        asyncio.ensure_future(refresh())
                    task.add_done_callback(done)
                elif kind == "approve":
                    bridge.answer(int(msg["id"]), msg.get("value") is True)
                elif kind == "model" and not busy:
                    # Switch model mid-chat: the conversation carries over to the new model.
                    spec = str(msg.get("spec"))
                    if spec not in {m["spec"] for m in models}:
                        models = await asyncio.to_thread(list_models)   # maybe newly pulled
                    if spec in {m["spec"] for m in models}:
                        try:
                            before, chat_before = session.agent.backend.spec, session.chat["id"]
                            consent = msg.get("consent") if msg.get("consent") in ("send", "fresh") else None
                            label = await asyncio.to_thread(session.set_model, spec, consent)
                            if session.chat["id"] != chat_before:   # "fresh": a new cloud chat
                                await ws.send_json({"type": "chat_loaded", "id": session.chat["id"],
                                                    "transcript": []})
                            if spec != before:
                                await ws.send_json({"type": "model_changed", "label": label,
                                                    "cloud": session.agent.is_cloud()})
                                offer = await asyncio.to_thread(unload_offer, before,
                                                                session.agent.backend.spec)
                                if offer:
                                    await ws.send_json({"type": "unload_offer", **offer})
                        except CloudConsentNeeded as e:
                            await ws.send_json({"type": "consent_req", "spec": spec,
                                                "label": next(m["label"] for m in models if m["spec"] == spec),
                                                "summary": e.summary})
                        except Exception as e:
                            await ws.send_json({"type": "error", "text": f"Could not switch model: {e}"})
                    else:
                        await ws.send_json({"type": "error", "text": f"Unknown model {spec}"})
                    await status()
                    await chats()
                elif kind == "unload":
                    name = str(msg.get("model", ""))
                    try:
                        if session.agent.backend.spec == f"ollama:{name}":
                            raise ValueError("it is the model this chat is using")
                        await asyncio.to_thread(unload_model, name)
                        await ws.send_json({"type": "unloaded", "model": name})
                    except Exception as e:
                        await ws.send_json({"type": "error", "text": f"Could not unload {name}: {e}"})
                elif kind == "password":
                    value = msg.get("value")
                    bridge.answer(int(msg["id"]), value if isinstance(value, str) else None)
                elif kind == "sudo":
                    # Turning on needs the page's explicit acceptance; turning off always works.
                    on = msg.get("on") is True and msg.get("accepted") == "I accept the risk"
                    session.agent.executor.sudo_enabled = on and not busy
                    audit({"event": "sudo_mode", "on": session.agent.executor.sudo_enabled,
                           "via": "web"})
                    await status()
                elif kind == "voice":
                    session.agent.voice = bool(msg.get("on"))
                    await status()
                elif kind == "reset" and not busy:
                    session.new()
                    await status()
                elif kind == "list_chats":
                    await chats()
                elif kind == "open_chat" and not busy:
                    try:
                        chat = await asyncio.to_thread(session.open, str(msg.get("id")))
                        await ws.send_json({"type": "chat_loaded", "id": chat["id"],
                                            "transcript": chat["transcript"]})
                    except Exception as e:
                        await ws.send_json({"type": "error", "text": f"Could not open chat: {e}"})
                    await status()
                elif kind == "search_chats":
                    q = str(msg.get("q", ""))[:200]
                    hits = await asyncio.to_thread(store.search, q)
                    await ws.send_json({"type": "search_results", "q": q, "items": hits})
                elif kind in ("rename_chat", "pin_chat") and not busy:
                    try:
                        await asyncio.to_thread(
                            session.update_meta, str(msg.get("id")),
                            title=str(msg.get("title", "")) if kind == "rename_chat" else None,
                            pinned=(msg.get("pinned") is True) if kind == "pin_chat" else None)
                    except Exception as e:
                        await ws.send_json({"type": "error", "text": f"Could not change the chat: {e}"})
                    await chats()
                elif kind == "retention" and not busy:
                    days = msg.get("days")
                    if days in RETENTION_CHOICES:
                        await asyncio.to_thread(save_setting, "retention_days", days)
                        removed = await asyncio.to_thread(store.prune, days, session.chat["id"])
                        audit({"event": "retention", "days": days, "deleted": removed})
                        if removed:
                            await ws.send_json({"type": "event", "kind": "notice", "payload": {
                                "text": f"Deleted {removed} chat(s) older than {days} days (pinned chats are kept)."}})
                    await chats()
                    await status()
                elif kind == "delete_chat" and not busy:
                    try:
                        was_current = session.chat["id"] == msg.get("id")
                        await asyncio.to_thread(session.delete, str(msg.get("id")))
                        if was_current:
                            await ws.send_json({"type": "chat_loaded", "id": session.chat["id"],
                                                "transcript": []})
                    except Exception as e:
                        await ws.send_json({"type": "error", "text": f"Could not delete chat: {e}"})
                    await chats()
                    await status()
        except WebSocketDisconnect:
            bridge.close()

    return app


def open_browser(url: str) -> bool:
    """Open url in the user's default browser. The browser gets a minimal environment, so it
    never inherits the API key or other secrets from this process."""
    import shutil
    import subprocess
    from .tools import minimal_env
    opener = shutil.which("xdg-open")
    if not opener or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        subprocess.Popen([opener, url], env=minimal_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError:
        return False


def port_in_use(port: int) -> bool:
    import socket
    with socket.socket() as s:
        # Same option uvicorn uses, so connections left over from a server that just stopped
        # (TIME_WAIT) don't count as "in use"; a server still listening does.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return False
        except OSError:
            return True


def serve(model: str | None, port: int, new_key: bool = False, browser: bool = True) -> None:
    base = f"http://127.0.0.1:{port}/"
    if port_in_use(port):
        print(f"Port {port} is already in use, most likely by the assistant itself, still running in "
              f"another terminal.\n  If so, just open {base} in your browser, or stop that one "
              f"(Ctrl+C in its terminal) and start this again.\n  To run a second copy, add "
              f"--port {port + 1}.")
        raise SystemExit(1)
    token = web_key(new=new_key)
    app = create_app(model, port, token, local_only=True)
    print(f"Linux assistant web UI, for this computer only:  {base}")
    # "error": hides uvicorn's "Invalid HTTP request" notes, which are just browsers trying
    # https:// on this plain-http port first.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error",
                                           ws_max_size=40 * 1024 * 1024))

    def launch():
        import time
        for _ in range(200):                     # only once *this* server is really listening
            if server.started:
                break
            if server.should_exit:
                return
            time.sleep(0.05)
        else:
            return
        if browser and open_browser(f"{base}#pair={app.state.new_pairing_code()}"):
            print("Opened it in your browser. Leave this running while you use it (Ctrl+C stops it).")
        else:
            # No desktop (e.g. over SSH) or --no-browser: the person at this terminal gets the link.
            print(f"Open this once in a browser on this computer; it remembers the key:\n"
                  f"  {base}#{token}\nAfter that, {base} is enough. Ctrl+C stops it.")
        if new_key:
            print("A new key was made: browsers that had the old one will be paired again.")

    threading.Thread(target=launch, daemon=True).start()

    def warm_up_voice():
        # Load speech recognition now, so the first spoken request doesn't wait for it.
        try:
            from . import voice
            voice._whisper()
        except Exception:
            pass   # voice extras not installed: the mic button explains when used
    threading.Thread(target=warm_up_voice, daemon=True).start()
    # Listens on the loopback address only, and refuses anything not from this computer.
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    print("Web UI stopped.")
