"""Local web UI: chat, approvals, model picking and push-to-talk voice in the browser.

Binds to 127.0.0.1 only. To use it from another computer, tunnel it:
    ssh -L 8765:localhost:8765 <this-machine>
"""

import asyncio
import itertools
import os
import secrets
import tempfile
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

from .agent import CloudConsentNeeded, list_models, unload_model, unload_offer
from .history import ChatStore, Session, default_model
from .tools import Hooks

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
        )


def create_app(model: str | None, port: int, token: str, store: ChatStore | None = None) -> FastAPI:
    app = FastAPI()
    store = store or ChatStore()
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}

    def authorized(headers, supplied: str | None) -> bool:
        # Host: blocks DNS-rebinding pages. Origin: blocks other sites open in your browser.
        # Token: blocks other programs and users on this machine, which can forge headers.
        return (headers.get("host") in hosts and headers.get("origin") in origins
                and supplied is not None and secrets.compare_digest(supplied, token))

    def check(request: Request) -> None:
        if not authorized(request.headers, request.headers.get("x-la-token")):
            raise HTTPException(403, "not authorized")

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
        return FileResponse(STATIC / "index.html")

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
        if not authorized(ws.headers, ws.query_params.get("t")):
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
                                "voice": session.agent.voice, "chat_id": session.chat["id"]})

        async def chats():
            await ws.send_json({"type": "chats", "items": await asyncio.to_thread(store.list)})

        def run(text: str):
            try:
                reply = session.ask(text)
                bridge.send({"type": "reply", "text": reply})
            except CloudConsentNeeded as e:
                bridge.send({"type": "consent_req", "spec": session.agent.backend.spec,
                             "label": session.agent.backend.label(), "summary": e.summary,
                             "pending_text": text})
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
                if kind == "ask" and not busy and msg.get("text", "").strip():
                    busy = True
                    await status()
                    task = asyncio.create_task(asyncio.to_thread(run, msg["text"].strip()))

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


def serve(model: str | None, port: int) -> None:
    token = secrets.token_urlsafe(24)   # new every launch; lives in the URL fragment only
    print(f"Linux assistant web UI (open this exact link; it contains this session's key):\n"
          f"  http://127.0.0.1:{port}/#{token}")
    uvicorn.run(create_app(model, port, token), host="127.0.0.1", port=port, log_level="warning")
