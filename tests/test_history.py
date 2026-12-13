"""Run with:  .venv/bin/python -m unittest discover -s tests -v"""

import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from assistant import agent as agent_mod
from assistant import history as history_mod
from assistant.agent import ClaudeBackend, OllamaBackend
from assistant.history import ChatStore, Session
from assistant.tools import Hooks


class FakeBackend:
    """Stands in for Claude/Ollama: optionally asks for one command, then replies."""

    def __init__(self, spec):
        self.spec = agent_mod.normalize_spec(spec)
        self.script = []   # tool calls to make before replying
        self.seen = None   # the history passed on the last call

    def label(self):
        return f"fake {self.spec}"

    def step(self, system, history):
        self.seen = list(history)
        if self.script:
            return "", [self.script.pop(0)], None
        n = sum(e["role"] == "user" for e in history)
        return f"answer #{n}", [], None


FAKE_MODELS = [{"spec": "claude:claude-opus-5-5", "label": "Claude Opus 5.5", "group": "cloud"},
               {"spec": "ollama:qwen3-coder:30b", "label": "qwen3-coder:30b", "group": "local"}]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = ChatStore(root / "chats")
        for target, value in [(agent_mod, "make_backend"), ]:
            p = mock.patch.object(target, value, lambda spec: FakeBackend(spec))
            p.start()
            self.addCleanup(p.stop)
        for name, value in [("assistant.tools.AUDIT_LOG", root / "audit.log"),
                            ("assistant.history.SETTINGS", root / "settings.json"),
                            ("assistant.history.STATE_DIR", root)]:
            p = mock.patch(name, value)
            p.start()
            self.addCleanup(p.stop)
        self.notices = []
        self.hooks = Hooks(approve=lambda s, d, r: True,
                           event=lambda k, p: self.notices.append(p.get("text")) if k == "notice" else None)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, model="claude"):
        return Session(self.store, model, self.hooks)


class Store(Base):
    def test_files_are_private(self):
        s = self.session()
        s.ask("hello")
        path = self.store.root / f"{s.chat['id']}.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.root.stat().st_mode), 0o700)

    def test_bad_ids_rejected(self):
        for bad in ["../../etc/passwd", "x", "", "20260101-000000-zzzzzz", "20260101-000000-abcdef/../a"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.store.load(bad)

    def test_list_newest_first(self):
        a = self.session()
        a.ask("first chat")
        b = self.session()
        b.ask("second chat")
        b.chat["updated"] = "2999-01-01T00:00:00"
        self.store.save(b.chat)
        self.assertEqual([c["title"] for c in self.store.list()], ["second chat", "first chat"])


class SessionBehaviour(Base):
    def test_empty_chat_not_saved(self):
        self.session()
        self.assertEqual(self.store.list(), [])

    def test_saves_transcript_and_resumes_history(self):
        s = self.session()
        self.assertEqual(s.ask("what is my disk usage"), "answer #1")
        chat_id = s.chat["id"]
        s.new()
        self.assertEqual(s.agent.history, [])

        loaded = s.open(chat_id)
        self.assertEqual(loaded["title"], "what is my disk usage")
        self.assertEqual([e["kind"] for e in loaded["transcript"]], ["user", "reply"])
        self.assertEqual(len(s.agent.history), 2)                  # model history restored
        self.assertEqual(s.ask("and again"), "answer #2")          # continues, not a fresh start
        self.assertEqual(len(self.store.list()), 1)                # same chat, not a new one

    def test_sudo_approval_recorded_and_never_prompts(self):
        s = self.session()
        s.agent.backend.script = [("t1", "run_command", {"command": "sudo true", "purpose": "test sudo"})]
        with mock.patch("assistant.tools._run_pipeline", return_value=(1, "", "sudo: a password is required\n")) as run:
            s.ask("check sudo")
        script = run.call_args.args[0][0][0][2]
        self.assertIn("command sudo -n", script)          # sudo can never prompt for a password
        self.assertIn("approval", [e["kind"] for e in s.chat["transcript"]])
        result = s.agent.history[2]["results"][0]["content"]
        self.assertIn("pkexec", result)                    # guidance instead of a password prompt

    def test_outside_content_warning_survives_resume(self):
        s = self.session()
        s.agent.executor.outside_sources.append("file: /tmp/x")
        s.ask("read it")
        chat_id = s.chat["id"]
        s.new()
        self.assertEqual(s.agent.executor.outside_sources, [])
        s.open(chat_id)
        self.assertEqual(s.agent.executor.outside_sources, ["file: /tmp/x"])

    def test_delete_current_starts_new(self):
        s = self.session()
        s.ask("temp")
        old = s.chat["id"]
        s.delete(old)
        self.assertEqual(self.store.list(), [])
        self.assertNotEqual(s.chat["id"], old)


class ModelSwitching(Base):
    def test_switch_mid_chat_keeps_conversation(self):
        s = self.session("ollama:qwen3-coder:30b")
        s.agent.backend.script = [("t1", "run_command", {"command": "echo hi", "purpose": "say hi"})]
        s.ask("say hi on the local model")
        label = s.set_model("claude", consent="send")
        self.assertEqual(s.agent.backend.spec, "claude:claude-opus-5-5")
        self.assertEqual(s.ask("now continue on Claude"), "answer #2")
        # Claude was handed the local model's turns, including its command and output.
        roles = [e["role"] for e in s.agent.backend.seen]
        self.assertEqual(roles, ["user", "assistant", "tool_results", "assistant", "user"])
        self.assertIn("hi", s.agent.backend.seen[2]["results"][0]["content"])
        self.assertEqual(s.agent.history[1]["model"], "ollama:qwen3-coder:30b")
        # The switch shows in the transcript, and the chat reopens on the model last used.
        self.assertIn({"kind": "model", "spec": "claude:claude-opus-5-5", "label": label}, s.chat["transcript"])
        chat_id = s.chat["id"]
        s.set_model("ollama:qwen3-coder:30b")
        s.new()
        s.open(chat_id)
        self.assertEqual(s.agent.backend.spec, "ollama:qwen3-coder:30b")
        self.assertEqual(len(s.agent.history), 6)

    def test_same_model_is_not_a_switch(self):
        s = self.session("claude")
        s.set_model("claude:claude-opus-5-5")
        self.assertNotIn("model", [e["kind"] for e in s.chat["transcript"]])

    def test_last_pick_becomes_default(self):
        s = self.session("claude")
        s.set_model("ollama:qwen3-coder:30b")
        self.assertEqual(history_mod.default_model(), "ollama:qwen3-coder:30b")


class Conversion(unittest.TestCase):
    """The shared history converts correctly to each API's format."""

    history = [
        {"role": "user", "text": "list files"},
        {"role": "assistant", "text": "", "model": "ollama:x", "claude": None,
         "tool_calls": [{"id": "toolu_local_1", "name": "run_command", "args": {"command": "ls"}}]},
        {"role": "tool_results", "results": [{"id": "toolu_local_1", "name": "run_command",
                                              "content": "a.txt", "is_error": False}]},
        {"role": "assistant", "text": "One file: a.txt", "model": "ollama:x", "claude": None, "tool_calls": []},
        {"role": "user", "text": "thanks"},
        {"role": "assistant", "text": "You're welcome", "model": "claude:claude-opus-5-5",
         "claude": [{"type": "thinking", "thinking": "", "signature": "sig"},
                    {"type": "text", "text": "You're welcome"}], "tool_calls": []},
        {"role": "user", "text": "bye"},
    ]

    def test_claude_format(self):
        msgs = ClaudeBackend.to_api(self.history)
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user", "assistant", "user", "assistant", "user"])
        self.assertEqual(msgs[1]["content"], [{"type": "tool_use", "id": "toolu_local_1", "name": "run_command",
                                               "input": {"command": "ls"}}])
        self.assertEqual(msgs[2]["content"][0]["tool_use_id"], "toolu_local_1")
        # Claude's own turn is replayed exactly, thinking block and all.
        self.assertEqual(msgs[5]["content"], self.history[5]["claude"])

    def test_claude_merges_back_to_back_user_turns(self):
        msgs = ClaudeBackend.to_api([{"role": "user", "text": "a"}, {"role": "user", "text": "b"}])
        self.assertEqual(msgs, [{"role": "user", "content": [{"type": "text", "text": "a"},
                                                             {"type": "text", "text": "b"}]}])

    def test_ollama_format(self):
        msgs = OllamaBackend.to_api(self.history)
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "tool", "assistant", "user", "assistant", "user"])
        self.assertEqual(msgs[1]["tool_calls"], [{"function": {"name": "run_command", "arguments": {"command": "ls"}}}])
        self.assertEqual(msgs[2], {"role": "tool", "tool_name": "run_command", "content": "a.txt"})
        self.assertEqual(msgs[5]["content"], "You're welcome")     # no thinking blocks leak in


class OldChats(Base):
    """Chats saved before model switching (no version, bare model names, API-native messages)."""

    claude_v1 = {"backend": "claude", "model": "claude-opus-5-5", "cwd": "/", "outside_sources": [],
                 "messages": [
                     {"role": "user", "content": "where am I?"},
                     {"role": "assistant", "content": [
                         {"type": "thinking", "thinking": "", "signature": "s"},
                         {"type": "tool_use", "id": "toolu_1", "name": "run_command", "input": {"command": "pwd"}}]},
                     {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                                   "content": "/home/me", "is_error": False}]},
                     {"role": "assistant", "content": [{"type": "text", "text": "In /home/me"}]}]}
    local_v1 = {"backend": "local", "model": "qwen3-coder:30b", "messages": [
        {"role": "user", "content": "where am I?"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "run_command", "arguments": {"command": "pwd"}}},
            {"function": {"name": "read_file", "arguments": {"path": "a"}}}]},
        {"role": "tool", "tool_name": "run_command", "content": "/home/me"},
        {"role": "tool", "tool_name": "read_file", "content": "hello"},
        {"role": "assistant", "content": "In /home/me"}]}

    def save_old(self, state):
        chat = {"id": ChatStore.new_id(), "title": "old", "created": "2026-12-12T16:59:41",
                "updated": "2026-12-12T16:59:41", "backend": state["backend"],
                "transcript": [{"kind": "user", "text": "where am I?"}], "state": state}
        self.store.save(chat)
        return chat["id"]

    def test_old_claude_chat_opens_with_full_history(self):
        from assistant.agent import upgrade_v1_state
        up = upgrade_v1_state(self.claude_v1)
        self.assertEqual(up["model"], "claude:claude-opus-5-5")
        # Converting back gives exactly what was saved: Claude sees an unchanged history.
        self.assertEqual(ClaudeBackend.to_api(up["history"]), self.claude_v1["messages"])
        s = self.session()
        s.open(self.save_old(self.claude_v1))
        self.assertEqual(s.agent.backend.spec, "claude:claude-opus-5-5")
        self.assertEqual(len(s.agent.history), 4)
        self.assertEqual(s.ask("and now?"), "answer #2")

    def test_old_local_chat_converts(self):
        from assistant.agent import upgrade_v1_state
        up = upgrade_v1_state(self.local_v1)
        self.assertEqual(up["model"], "ollama:qwen3-coder:30b")
        self.assertEqual([e["role"] for e in up["history"]], ["user", "assistant", "tool_results", "assistant"])
        calls, results = up["history"][1]["tool_calls"], up["history"][2]["results"]
        self.assertEqual([r["id"] for r in results], [c["id"] for c in calls])   # ids line up
        self.assertEqual([r["content"] for r in results], ["/home/me", "hello"])

    def test_old_chat_listed_with_model(self):
        self.save_old(self.claude_v1)
        self.assertEqual(self.store.list()[0]["model"], "claude")

    def test_bare_model_names_accepted(self):
        self.assertEqual(agent_mod.normalize_spec("claude-opus-5-5"), "claude:claude-opus-5-5")
        self.assertEqual(agent_mod.normalize_spec("local"), f"ollama:{agent_mod.OLLAMA_MODEL}")


class WebHistory(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch("assistant.web.list_models", return_value=FAKE_MODELS)
        p.start()
        self.addCleanup(p.stop)
        from assistant.web import create_app
        self.client = TestClient(create_app("claude", 8765, "tok", store=self.store),
                                 base_url="http://127.0.0.1:8765")
        self.hdr = {"origin": "http://127.0.0.1:8765"}

    def connect(self):
        return self.client.websocket_connect("ws://127.0.0.1:8765/ws?t=tok", headers=self.hdr)

    def until(self, ws, kind):
        while True:
            m = ws.receive_json()
            if m["type"] == kind:
                return m

    def test_list_open_delete_over_websocket(self):
        s = self.session()
        s.ask("saved earlier")
        with self.connect() as ws:
            items = self.until(ws, "chats")["items"]
            self.assertEqual([c["title"] for c in items], ["saved earlier"])

            ws.send_json({"type": "open_chat", "id": items[0]["id"]})
            loaded = self.until(ws, "chat_loaded")
            self.assertEqual([e["text"] for e in loaded["transcript"]], ["saved earlier", "answer #1"])

            ws.send_json({"type": "open_chat", "id": "../../etc/passwd"})
            self.assertIn("Could not open chat", self.until(ws, "error")["text"])

            ws.send_json({"type": "delete_chat", "id": items[0]["id"]})
            self.assertEqual(self.until(ws, "chats")["items"], [])

    def test_model_picker_over_websocket(self):
        with self.connect() as ws:
            self.assertEqual(self.until(ws, "models")["items"], FAKE_MODELS)
            ws.send_json({"type": "model", "spec": "ollama:qwen3-coder:30b"})
            self.assertEqual(self.until(ws, "model_changed")["label"], "fake ollama:qwen3-coder:30b")
            self.assertEqual(self.until(ws, "status")["model"], "ollama:qwen3-coder:30b")
            ws.send_json({"type": "model", "spec": "ollama:not-installed"})
            self.assertIn("Unknown model", self.until(ws, "error")["text"])


if __name__ == "__main__":
    unittest.main()
