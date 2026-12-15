"""Regression tests for the hardening review (CLAUDE-CODE-HANDOFF.md, items 1-8).

Run with:  .venv/bin/python -m unittest discover -s tests -v
No real sudo, no model calls: back ends are faked and files live in temporary folders.
"""

import datetime
import json
import os
import stat
import shutil
import tempfile
import itertools
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from assistant import agent as agent_mod
from assistant import history, safety, tools, voice
from assistant.agent import INTERRUPTED, ClaudeBackend, CloudConsentNeeded, check_history
from assistant.history import ChatStore, Session, check_chat
from test_history import FAKE_MODELS, Base

ROOT = Path(__file__).resolve().parent.parent


def setUpModule():
    """No test may write to the real audit log, whatever it forgets to patch."""
    d = tempfile.mkdtemp()
    p = mock.patch.object(tools, "AUDIT_LOG", Path(d) / "audit.log")
    p.start()
    unittest.addModuleCleanup(p.stop)
    unittest.addModuleCleanup(shutil.rmtree, d, True)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(tools, "AUDIT_LOG", self.dir / "audit.log")
        p.start()
        self.addCleanup(p.stop)
        self.asked = []
        self.answer = False
        self.ex = tools.Executor(tools.Hooks(
            approve=lambda s, d, r: self.asked.append((s, d, r)) or self.answer), cwd=self.dir)

    def run_cmd(self, command):
        return self.ex.run("run_command", {"command": command, "purpose": "test"})


# --- 1. Command approvals ----------------------------------------------------------------------

class ReadOnlyCommands(TmpCase):
    def test_shell_features_need_approval(self):
        for c in ["ls $HOME", "ls `pwd`", "cat <(ls)", "ls > f", "ls >> f", "ls &", "ls || true",
                  "ls; rm f", "awk '{print}' f", "sed -n 1p f", "env rm f", "bash -c ls",
                  "find . -exec rm {} ;", "find . -delete", "sort -o out f", "tail -f log",
                  "systemctl restart ssh", "dpkg -i x.deb", "pip install x", "snap install x",
                  "ip link set eth0 down", "ss -K", "hostname newname", "date -s 12:00",
                  "nvidia-smi -pm 1", "rg --pre ./x foo", "/tmp/ls", "ls {a,b}", "uniq in out",
                  "tree -o out", "journalctl --vacuum-size=1M", "sudo ls", "echo a\\", "ls ~root"]:
            with self.subTest(c=c):
                self.assertEqual(safety.classify(c)[0], safety.ASK, c)

    def test_safe_commands_still_run_freely(self):
        for c in ["ls -la", "find . -name '*.py' | head -5", "df -h /; nproc", "cd /usr && ls",
                  "grep -c x f 2>/dev/null", "cat f 2>&1 | wc -l", "systemctl status ssh",
                  "dpkg -l | grep vim", "ip addr show", "nvidia-smi --query-gpu=name --format=csv"]:
            with self.subTest(c=c):
                self.assertEqual(safety.classify(c), (safety.SAFE, "read-only"))

    def test_runs_without_a_shell(self):
        marker = self.dir / "pwned"
        out, err = self.run_cmd(f"echo 'a; touch {marker}' 'b && touch {marker}'")
        self.assertFalse(err)
        self.assertIn(f"a; touch {marker} b && touch {marker}", out)
        self.assertFalse(marker.exists())
        self.assertEqual(self.asked, [])
        with mock.patch("subprocess.Popen", wraps=__import__("subprocess").Popen) as popen:
            self.run_cmd("ls | head -1")
        argvs = [c.args[0] for c in popen.call_args_list]
        self.assertEqual([a[0] for a in argvs], ["/usr/bin/ls", "/usr/bin/head"])

    def test_wildcards_are_checked_after_expansion(self):
        (self.dir / "-delete").write_text("")
        (self.dir / "keep.txt").write_text("x")
        out, err = self.run_cmd("find *")
        self.assertTrue(err)                      # expanded to `find -delete keep.txt`: asks
        self.assertIn("-delete", self.asked[-1][2])
        self.assertTrue((self.dir / "keep.txt").exists())

    def test_wildcards_expand(self):
        (self.dir / "a.txt").write_text("")
        (self.dir / "b.txt").write_text("")
        out, err = self.run_cmd("ls *.txt")
        self.assertFalse(err)
        self.assertIn("a.txt", out)
        self.assertIn("b.txt", out)

    def test_cd_is_tracked_without_a_shell(self):
        (self.dir / "sub").mkdir()
        self.run_cmd("cd sub")
        self.assertEqual(self.ex.cwd, self.dir / "sub")

    def test_only_trusted_executables(self):
        fake = self.dir / "ls"
        fake.write_text("#!/bin/sh\necho fake\n")
        fake.chmod(0o755)
        with self.assertRaises(safety.NotReadOnly):
            safety.trusted_executable(str(fake))   # not in a system folder, not owned by root
        self.assertEqual(safety.trusted_executable("ls"), "/usr/bin/ls")

    def test_destructive_refused_even_before_approval(self):
        self.answer = True
        out, err = self.run_cmd("rm -rf /")
        self.assertIn("Refused", out)
        self.assertEqual(self.asked, [])

    def test_approved_shell_command_runs(self):
        self.answer = True
        out, err = self.run_cmd(f"touch {self.dir}/made && cd {self.dir}")
        self.assertFalse(err)
        self.assertTrue((self.dir / "made").exists())
        self.assertIn("needs a shell or may change something", self.asked[-1][2])


# --- 2. Credentials ------------------------------------------------------------------------------

class Credentials(TmpCase):
    def test_commands_get_a_minimal_environment(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-fake-key-123456789",
                                          "SOME_OTHER_VAR": "visible?"}):
            env = tools.minimal_env()
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertNotIn("SOME_OTHER_VAR", env)
            out, _ = self.run_cmd("printenv")
            self.assertNotIn("sk-ant-fake", out)
            self.assertNotIn("SOME_OTHER_VAR", out)
            self.answer = True
            out, _ = self.run_cmd("echo $ANTHROPIC_API_KEY$SOME_OTHER_VAR")   # approved shell path
            self.assertNotIn("sk-ant-fake", out)
            self.assertNotIn("visible?", out)

    def test_no_password_plumbing(self):
        self.assertNotIn("sudo_password", tools.Hooks.__dataclass_fields__)
        self.assertFalse(hasattr(self.ex, "_sudo_pw"))
        self.answer = True
        with mock.patch.object(tools, "_run_pipeline",
                               return_value=(1, "", "sudo: a password is required\n")) as run:
            out, err = self.run_cmd("sudo apt-get install -y htop")
        argv, _, _ = run.call_args.args[0][0]
        self.assertIn('command sudo -n "$@"', argv[2])
        self.assertNotIn("LA_SUDO_PW", run.call_args.args[2])
        self.assertNotIn("SUDO_ASKPASS", run.call_args.args[2])
        self.assertIn("pkexec", out)


# --- 3. Cloud data -------------------------------------------------------------------------------

class SecretsAndRedaction(TmpCase):
    def test_secret_files_need_approval_to_read(self):
        env = self.dir / ".env"
        env.write_text("ANTHROPIC_API_KEY=sk-ant-fake-0000000000000\n")
        out, err = self.ex.run("read_file", {"path": str(env)})
        self.assertTrue(err)
        self.assertIn("declined", out)
        self.assertIn("passwords, keys or tokens", self.asked[-1][2])
        self.assertEqual(safety.classify(f"cat {env}")[0], safety.ASK)
        self.assertEqual(safety.classify("grep -r token ~")[0], safety.ASK)

    def test_reads_outside_usual_folders_ask(self):
        out, err = self.ex.run("read_file", {"path": "/var/lib/dpkg/status"})
        self.assertTrue(err)
        self.assertIn("outside the folders", self.asked[-1][2])

    def test_cloud_note_in_approvals(self):
        self.ex.cloud = True
        self.ex.run("read_file", {"path": "/var/lib/dpkg/status"})
        self.assertIn("sent to the cloud model", self.asked[-1][2])

    def test_output_is_redacted(self):
        f = self.dir / "config.ini"
        f.write_text("user = bob\napi_key = abcd1234secret\n"
                     "url = https://bob:hunter22@example.com/x\n"
                     "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAB3Nza\n-----END OPENSSH PRIVATE KEY-----\n")
        out, err = self.ex.run("read_file", {"path": str(f)})
        self.assertFalse(err)
        for secret in ("abcd1234secret", "hunter22", "AAAAB3Nza"):
            self.assertNotIn(secret, out)
        self.assertIn("user = bob", out)
        with mock.patch.dict(os.environ, {"MY_SERVICE_TOKEN": "zzfaketoken99"}):
            self.assertEqual(safety.redact("t=zzfaketoken99"), "t=[REDACTED MY_SERVICE_TOKEN]")


class CloudConsent(Base):
    def local_session_with_tool_output(self):
        s = self.session("ollama:qwen3-coder:30b")
        s.agent.backend.script = [("t1", "run_command", {"command": "echo private", "purpose": "x"})]
        s.ask("run something locally")
        return s

    def test_switch_to_cloud_needs_consent(self):
        s = self.local_session_with_tool_output()
        before = list(s.agent.history)
        with self.assertRaises(CloudConsentNeeded) as cm:
            s.set_model("claude")
        self.assertEqual(cm.exception.summary["results"], 1)
        self.assertIn("echo private", cm.exception.summary["items"][0])
        self.assertEqual(s.agent.backend.spec, "ollama:qwen3-coder:30b")   # unchanged
        self.assertEqual(s.agent.history, before)

    def test_fresh_cloud_chat_leaves_local_chat_intact(self):
        s = self.local_session_with_tool_output()
        local_id = s.chat["id"]
        s.set_model("claude", consent="fresh")
        self.assertNotEqual(s.chat["id"], local_id)
        self.assertEqual(s.agent.history, [])
        self.assertEqual(s.agent.backend.spec, "claude:claude-opus-5-5")
        saved = self.store.load(local_id)
        self.assertEqual(saved["model"], "ollama:qwen3-coder:30b")
        self.assertEqual(len(saved["state"]["history"]), 4)

    def test_send_consent_then_new_local_output_asks_again(self):
        s = self.local_session_with_tool_output()
        s.set_model("claude", consent="send")
        self.assertEqual(s.ask("continue in the cloud"), "answer #2")
        s.set_model("ollama:qwen3-coder:30b")
        s.agent.backend.script = [("t2", "read_file", {"path": "/etc/hostname"})]
        s.ask("more local work")
        with self.assertRaises(CloudConsentNeeded) as cm:
            s.set_model("claude")
        self.assertEqual(cm.exception.summary["results"], 1)   # only the new result

    def test_agent_refuses_to_send_unconsented_output(self):
        s = self.local_session_with_tool_output()
        s.agent.set_model("claude")          # bypassing the session's check
        with self.assertRaises(CloudConsentNeeded):
            s.agent.ask("hi")

    def test_consent_over_websocket(self):
        s = self.local_session_with_tool_output()
        with mock.patch("assistant.web.list_models", return_value=FAKE_MODELS):
            from assistant.web import create_app
            client = TestClient(create_app("ollama:qwen3-coder:30b", 8765, "tok", store=self.store),
                                base_url="http://127.0.0.1:8765")
            with client.websocket_connect("ws://127.0.0.1:8765/ws?t=tok",
                                          headers={"origin": "http://127.0.0.1:8765"}) as ws:
                def until(kind):
                    while (m := ws.receive_json())["type"] != kind:
                        pass
                    return m
                ws.send_json({"type": "open_chat", "id": s.chat["id"]})
                until("chat_loaded")
                ws.send_json({"type": "model", "spec": "claude:claude-opus-5-5"})
                req = until("consent_req")
                self.assertEqual(req["summary"]["results"], 1)
                ws.send_json({"type": "model", "spec": "claude:claude-opus-5-5", "consent": "fresh"})
                self.assertEqual(until("chat_loaded")["transcript"], [])
                self.assertTrue(until("model_changed")["cloud"])


# --- 4. File writes ------------------------------------------------------------------------------

class FileWrites(TmpCase):
    def setUp(self):
        super().setUp()
        self.ws = self.dir / "workspace"
        p = mock.patch.object(tools, "WORKSPACE", self.ws)
        p.start()
        self.addCleanup(p.stop)

    def write(self, path, content):
        return self.ex.run("write_file", {"path": str(path), "content": content})

    def test_new_file_in_workspace_is_automatic(self):
        out, err = self.write(self.ws / "notes" / "a.txt", "hello")
        self.assertFalse(err)
        self.assertEqual(self.asked, [])
        self.assertEqual((self.ws / "notes" / "a.txt").read_text(), "hello")

    def test_new_file_elsewhere_asks_with_content(self):
        target = self.dir / "elsewhere.txt"
        out, err = self.write(target, "line1\nline2\n")
        self.assertTrue(err)
        self.assertFalse(target.exists())
        summary, detail, reason = self.asked[-1]
        self.assertIn("outside the assistant workspace", reason)
        self.assertIn("New file: 2 lines", detail)
        self.assertIn("line2", detail)

    def test_overwrite_shows_a_diff(self):
        target = self.ws / "a.txt"
        self.ws.mkdir()
        target.write_text("old line\nsame\n")
        out, err = self.write(target, "new line\nsame\n")
        self.assertTrue(err)
        detail = self.asked[-1][1]
        self.assertIn("-old line", detail)
        self.assertIn("+new line", detail)
        self.assertEqual(target.read_text(), "old line\nsame\n")

    def test_credentials_are_never_written(self):
        self.answer = True
        for name in (".env", "server.pem", "id_ed25519"):
            with self.subTest(name=name):
                out, err = self.write(self.ws / name, "x")
                self.assertTrue(err)
                self.assertIn("Refused", out)
                self.assertFalse((self.ws / name).exists())
        self.assertEqual(self.asked, [])

    def test_startup_files_get_a_warning(self):
        self.write(Path.home() / ".bashrc", "evil\n")   # declined: nothing is written
        self.assertIn("run automatically", self.asked[-1][2])


# --- 5. Chat persistence -------------------------------------------------------------------------

class Persistence(Base):
    def test_stale_window_does_not_lose_turns(self):
        a = self.session()
        a.ask("first")
        chat_id = a.chat["id"]
        b = self.session()
        b.open(chat_id)
        a.ask("from window A")
        b.ask("from window B")        # B's copy is stale
        original = self.store.load(chat_id)
        texts = [e.get("text") for e in original["transcript"] if e["kind"] == "user"]
        self.assertEqual(texts, ["first", "from window A"])
        copy = self.store.load(b.chat["id"])
        self.assertNotEqual(b.chat["id"], chat_id)
        self.assertIn("(copy)", copy["title"])
        self.assertEqual([e.get("text") for e in copy["transcript"] if e["kind"] == "user"],
                         ["first", "from window B"])
        self.assertTrue(any("copy" in (n or "") for n in self.notices))

    def test_deleted_chat_is_not_recreated(self):
        a = self.session()
        a.ask("first")
        chat_id = a.chat["id"]
        b = self.session()
        b.delete(chat_id)
        a.ask("still typing in the deleted chat")
        self.assertEqual(self.store.list(), [])
        self.assertTrue(any("deleted in another window" in (n or "") for n in self.notices))

    def test_atomic_save_keeps_old_file_on_failure(self):
        s = self.session()
        s.ask("first")
        path = self.store.root / f"{s.chat['id']}.json"
        before = path.read_text()
        with mock.patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            s.ask("second")
        self.assertEqual(path.read_text(), before)
        self.assertEqual([p.name for p in self.store.root.iterdir() if p.name.endswith(".tmp")], [])

    def test_invalid_shapes_rejected(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        good_id = ChatStore.new_id()
        bad = [[], "text", 42, {"id": "20990101-000000-abcdef"}, {"id": good_id, "transcript": "x"},
               {"id": good_id, "transcript": [{"kind": "user", "text": 5}]},
               {"id": good_id, "transcript": [], "state": []}]
        for data in bad:
            with self.subTest(data=data):
                (self.store.root / f"{good_id}.json").write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    self.store.load(good_id)
                self.assertEqual(self.store.list(), [])
                with self.assertRaises(ValueError):
                    self.session().open(good_id)

    def test_invalid_history_rejected(self):
        s = self.session()
        s.ask("x")
        chat = s.chat
        chat["state"]["history"] = [{"role": "assistant", "tool_calls": "nope"}]
        self.store.save(chat)
        with self.assertRaises(ValueError):
            self.session().open(chat["id"])

    def test_bad_settings_file(self):
        from assistant import history
        for content in ("[]", "\"x\"", "{\"model\": 5}", "not json"):
            with self.subTest(content=content):
                history.SETTINGS.write_text(content)
                self.assertEqual(history.default_model(), agent_mod.DEFAULT_MODEL)

    def test_check_chat_accepts_what_we_write(self):
        s = self.session()
        s.ask("x")
        check_chat(self.store.load(s.chat["id"]))


# --- 6. Interrupted tool turns ---------------------------------------------------------------

class InterruptedTurns(Base):
    def test_disconnect_mid_turn_keeps_history_valid(self):
        s = self.session("ollama:qwen3-coder:30b")
        s.agent.backend.script = [("t1", "run_command", {"command": "echo hi", "purpose": "x"})]

        def failing_event(kind, payload):
            if kind == "tool_start":
                raise ConnectionError("page closed")
        s.base = mock.Mock(event=failing_event)
        s.agent.executor.hooks.event = failing_event
        s.agent.hooks.event = failing_event
        orig = s.agent.executor.run
        s.agent.executor.run = lambda name, args: (_ for _ in ()).throw(ConnectionError("page closed"))
        with self.assertRaises(ConnectionError):
            s.ask("run it")
        s.agent.executor.run = orig
        saved = self.store.load(s.chat["id"])["state"]["history"]
        self.assertEqual([e["role"] for e in saved], ["user", "assistant", "tool_results"])
        self.assertEqual(saved[2]["results"][0]["id"], "t1")
        self.assertEqual(saved[2]["results"][0]["content"], INTERRUPTED)
        # And the chat can carry on afterwards.
        s2 = self.session()
        s2.open(s.chat["id"])
        self.assertEqual(s2.ask("again"), "answer #2")

    def test_old_broken_history_is_repaired_on_load(self):
        broken = [{"role": "user", "text": "x"},
                  {"role": "assistant", "text": "", "model": "ollama:x", "claude": None,
                   "tool_calls": [{"id": "a", "name": "run_command", "args": {}},
                                  {"id": "b", "name": "run_command", "args": {}}]},
                  {"role": "tool_results", "results": [{"id": "a", "name": "run_command",
                                                        "content": "ok", "is_error": False}]},
                  {"role": "assistant", "text": "", "model": "ollama:x", "claude": None,
                   "tool_calls": [{"id": "c", "name": "run_command", "args": {}}]}]
        fixed = check_history(broken)
        msgs = ClaudeBackend.to_api(fixed)
        uses = [b["id"] for m in msgs if m["role"] == "assistant" for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "tool_use"]
        results = [b["tool_use_id"] for m in msgs if m["role"] == "user" and isinstance(m["content"], list)
                   for b in m["content"] if b.get("type") == "tool_result"]
        self.assertEqual(uses, results)

    def test_closed_page_declines_approvals(self):
        from assistant.web import Bridge
        b = Bridge(mock.Mock(), mock.Mock())
        b.close()
        self.assertFalse(b.hooks().approve("x", "y", "z"))
        b.send({"type": "event"})   # no error once closed


# --- 7. Resource limits and voice ------------------------------------------------------------

class Limits(TmpCase):
    def test_command_output_is_bounded_while_collected(self):
        code, out, err = tools._run_pipeline([(["/usr/bin/head", "-c", "20000000", "/dev/zero"], None, False)],
                                             self.dir, tools.minimal_env(), 30)
        self.assertEqual(code, 0)
        self.assertLess(len(out), 3 * tools.CAPTURE_BYTES)
        self.assertIn("bytes cut", out)

    def test_timeout_kills_the_command(self):
        start = time.time()
        code, _, _ = tools._run_pipeline([(["/usr/bin/sleep", "30"], None, False)],
                                         self.dir, tools.minimal_env(), 1)
        self.assertIsNone(code)
        self.assertLess(time.time() - start, 10)

    def test_read_file_bounds_long_lines_and_skips_binary(self):
        f = self.dir / "long.txt"
        f.write_text("x" * 200_000 + "\nsecond\n")
        out, err = self.ex.run("read_file", {"path": str(f)})
        self.assertFalse(err)
        self.assertIn("[line cut]", out)
        self.assertIn("second", out)
        self.assertLess(len(out), tools.MAX_OUTPUT + 2000)
        b = self.dir / "blob.bin"
        b.write_bytes(b"\0\1\2" * 1000)
        out, _ = self.ex.run("read_file", {"path": str(b)})
        self.assertIn("binary", out)

    def test_read_file_refuses_fifos_without_hanging(self):
        fifo = self.dir / "pipe"
        os.mkfifo(fifo)
        out, err = self.ex.run("read_file", {"path": str(fifo)})
        self.assertTrue(err)
        self.assertIn("not a regular file", out)

    def test_read_file_counts_lines(self):
        f = self.dir / "many.txt"
        f.write_text("".join(f"{i}\n" for i in range(1000)))
        out, _ = self.ex.run("read_file", {"path": str(f), "max_lines": 5})
        self.assertIn("[1000 lines total]", out)


class Voice(unittest.TestCase):
    def test_missing_ffmpeg_is_reported(self):
        with mock.patch("shutil.which", return_value=None), \
                mock.patch.object(agent_mod, "distro_family", return_value="debian"), \
                self.assertRaises(voice.VoiceUnavailable) as cm:
            voice.transcribe("/nonexistent.webm")
        self.assertIn("apt install ffmpeg", str(cm.exception))

    def test_missing_audio_tools(self):
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(voice.VoiceUnavailable):
                voice.record_until_enter()
            with self.assertRaises(voice.VoiceUnavailable):
                voice.speak("hello")
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertFalse(voice.has_microphone())

    def test_recording_path_is_reserved_and_private(self):
        with mock.patch("shutil.which", side_effect=lambda p: "/usr/bin/true" if p == "arecord" else None), \
             mock.patch("builtins.input", return_value=""):
            a = voice.record_until_enter()
            b = voice.record_until_enter()
        try:
            self.assertNotEqual(a, b)
            self.assertEqual(stat.S_IMODE(os.stat(a).st_mode), 0o600)
        finally:
            os.unlink(a)
            os.unlink(b)

    def test_web_reports_unavailable_voice(self):
        from assistant.web import create_app
        with mock.patch("assistant.web.list_models", return_value=[]):
            client = TestClient(create_app("local", 8765, "tok"), base_url="http://127.0.0.1:8765")
        hdr = {"origin": "http://127.0.0.1:8765", "x-la-token": "tok"}
        with mock.patch.object(voice, "transcribe", side_effect=voice.VoiceUnavailable("no ffmpeg")):
            r = client.post("/transcribe", headers=hdr, files={"audio": ("a.webm", b"x")})
        self.assertEqual(r.status_code, 503)
        self.assertIn("no ffmpeg", r.json()["detail"])


# --- 8. Setup ------------------------------------------------------------------------------

class Setup(unittest.TestCase):
    def test_dependency_metadata(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        names = {d.split(">")[0].split("=")[0].split("<")[0] for d in project["dependencies"]}
        self.assertTrue({"anthropic", "httpx", "fastapi", "uvicorn"} <= names)
        self.assertIn("voice", project["optional-dependencies"])
        lock = (ROOT / "requirements-lock.txt").read_text().lower()
        for pkg in ("anthropic==", "fastapi==", "uvicorn==", "httpx==", "faster-whisper==", "piper-tts=="):
            self.assertIn(pkg, lock)


if __name__ == "__main__":
    unittest.main()


# --- Second review: four remaining findings ----------------------------------------------------

def fake_secret():
    """A synthetic API-key-shaped string, built at runtime (never a real credential)."""
    return "sk-ant-" + "FAKE0" * 8


class ChainFolders(TmpCase):
    """Each step is checked in the folder it runs in, after any earlier cd."""

    def test_paths_after_cd_are_checked_in_the_new_folder(self):
        # From a temp folder, `.ssh/config` looks harmless; after `cd ~` it is a key folder.
        for c in ["cd ~ && cat .ssh/config", "cd ~; head .ssh/id_ed25519.pub",
                  "cd / && grep -r token home", "cd ~/.ssh && ls", "cd /no/such/dir; cat x"]:
            with self.subTest(c=c):
                self.assertEqual(safety.read_only_reason(c, cwd=self.dir) is None, False, c)
                with self.assertRaises(safety.NotReadOnly):
                    self.ex._read_only_plan(c)
                out, err = self.run_cmd(c)          # asks; the test declines
                self.assertTrue(err)
                self.assertIn("declined", out)
        self.assertEqual(len(self.asked), 5)

    def test_wildcards_expand_in_the_new_folder(self):
        (self.dir / "sub").mkdir()
        (self.dir / "sub" / "b.txt").write_text("hi\n")
        (self.dir / "top.txt").write_text("x\n")
        plan = self.ex._read_only_plan("cd sub && ls *.txt")
        self.assertEqual(plan[1][1][0][0][1:], ["b.txt"])
        out, err = self.run_cmd("cd sub && ls *.txt")
        self.assertFalse(err, out)
        self.assertIn("b.txt", out)
        self.assertEqual(self.ex.cwd, (self.dir / "sub").resolve())
        self.assertEqual(self.asked, [])

    def test_plain_cd_chains_still_run(self):
        out, err = self.run_cmd("cd /usr && ls")
        self.assertFalse(err, out)
        self.assertIn("bin", out)
        self.assertEqual(self.asked, [])


class LegacyRedaction(Base):
    """Chats saved before redaction existed are cleaned before any replay."""

    def write_chat(self, state, model):
        chat_id = ChatStore.new_id()
        chat = {"id": chat_id, "title": "old", "created": "2025-01-01T00:00:00",
                "updated": "2025-01-01T00:00:00", "model": model, "transcript": [
                    {"kind": "user", "text": "show config"}], "state": state}
        self.store.root.mkdir(parents=True, exist_ok=True)
        (self.store.root / f"{chat_id}.json").write_text(json.dumps(chat))
        return chat_id

    def leaked(self, history):
        blob = json.dumps(history)
        return fake_secret() in blob or "hunter2-fake-pw" in blob

    def test_old_claude_chat(self):
        leak = f"API_KEY={fake_secret()}\npassword=hunter2-fake-pw\n"
        chat_id = self.write_chat({"backend": "claude", "model": "claude-opus-5-5", "messages": [
            {"role": "user", "content": "show config"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "read_file",
                                               "input": {"path": "/tmp/app.conf"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                          "content": leak}]},
            {"role": "assistant", "content": [{"type": "text", "text": "done"}]}]},
            "claude:claude-opus-5-5")
        s = self.session()
        s.open(chat_id)
        self.assertFalse(self.leaked(s.agent.history))
        s.ask("continue")
        self.assertFalse(self.leaked(s.agent.backend.seen))
        self.assertIn("REDACTED", json.dumps(s.agent.backend.seen))
        self.assertFalse(self.leaked(json.loads((self.store.root / f"{chat_id}.json").read_text())))

    def test_old_ollama_chat(self):
        leak = f"token: {fake_secret()}\npassword=hunter2-fake-pw\n"
        chat_id = self.write_chat({"backend": "local", "model": "qwen3-coder:30b", "messages": [
            {"role": "user", "content": "show config"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "run_command", "arguments": {"command": "cat app.conf"}}}]},
            {"role": "tool", "content": leak},
            {"role": "assistant", "content": "done"}]}, "ollama:qwen3-coder:30b")
        s = self.session("ollama:qwen3-coder:30b")
        s.open(chat_id)
        self.assertFalse(self.leaked(s.agent.history))
        # The local-to-cloud consent check still applies to the (now redacted) old output.
        with self.assertRaises(CloudConsentNeeded):
            s.set_model("claude")
        s.set_model("claude", consent="send")
        s.ask("continue in the cloud")
        self.assertEqual(s.agent.backend.spec, "claude:claude-opus-5-5")
        self.assertFalse(self.leaked(s.agent.backend.seen))
        self.assertIn("REDACTED", json.dumps(s.agent.backend.seen))


class LegacyDelete(Base):
    def test_deleted_legacy_chat_is_not_recreated(self):
        a = self.session()
        a.ask("first")
        chat_id = a.chat["id"]
        path = self.store.root / f"{chat_id}.json"
        data = json.loads(path.read_text())
        data.pop("rev")                       # as saved before revisions existed
        path.write_text(json.dumps(data))
        b = self.session()
        b.open(chat_id)                       # load
        self.assertEqual(b.chat.get("rev", 0), 0)
        self.session().delete(chat_id)        # delete in another window
        b.ask("still typing in the stale window")   # stale save
        self.assertFalse(path.exists())
        self.assertEqual(self.store.list(), [])
        self.assertTrue(any("deleted in another window" in (n or "") for n in self.notices))

    def test_legacy_chat_still_saves_normally(self):
        a = self.session()
        a.ask("first")
        path = self.store.root / f"{a.chat['id']}.json"
        data = json.loads(path.read_text())
        data.pop("rev")
        path.write_text(json.dumps(data))
        b = self.session()
        b.open(a.chat["id"])
        b.ask("more")
        saved = json.loads(path.read_text())
        self.assertEqual(saved["rev"], 1)
        self.assertNotIn("_on_disk", saved)
        self.assertEqual(sum(e["kind"] == "user" for e in saved["transcript"]), 2)


class TerminalPrompts(unittest.TestCase):
    def test_control_characters_are_shown_not_obeyed(self):
        import contextlib
        import io
        from assistant import cli
        evil = "harmless\x1b[2J\x1b[1A\rls -la‮txt.exe\x07\x9b31m"
        buf = io.StringIO()
        with mock.patch.object(cli, "tty_input", return_value="n"), contextlib.redirect_stdout(buf):
            self.assertFalse(cli.approve(evil, "rm -rf ~/x\r# just ls\x1b[8m", evil))
        shown = buf.getvalue()
        for raw in ["\x1b[2J", "\x1b[1A", "\r", "‮", "\x07", "\x9b", "\x1b[8m"]:
            self.assertNotIn(raw, shown)
        self.assertIn("\\x1b[2J", shown)
        self.assertIn("\\u202e", shown)
        self.assertIn("rm -rf ~/x\\x0d# just ls", shown)   # both parts on one visible line

    def test_executor_passes_the_command_unchanged(self):
        seen = []
        ex = tools.Executor(tools.Hooks(approve=lambda s, d, r: seen.append(d) or False))
        cmd = "printf 'a\\tb' | tr a b > /dev/null; echo $HOME"
        ex.run("run_command", {"command": cmd, "purpose": "x"})
        self.assertEqual(seen, [cmd])


# --- Third review: seven more findings ---------------------------------------------------------

class ParserBypasses(TmpCase):
    def ask(self, c):
        return safety.read_only_reason(c, cwd=self.dir)

    def test_abbreviated_long_options(self):
        for c in ["sort --o=out f", "sort --outp=out f", "sort --compress=gzip f", "tail --fol log",
                  "date --se=12:00", "ss --ki", "journalctl --vac=1M", "journalctl --rot",
                  "tree --out=x", "file --comp x", "systemctl --no status"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in ["sort -n f", "journalctl --since today", "tail -n 5 f", "systemctl --no-pager status x"]:
            with self.subTest(c=c):
                self.assertIsNone(self.ask(c), c)

    def test_pip_global_options(self):
        for c in ["pip3 --python=/tmp/payload list", "pip --python /tmp/p list", "pip3 --pyth=/tmp/p list",
                  "pip3 --log=/tmp/x list", "pip list --log /tmp/x", "pip3 --cache-dir=/tmp/c list",
                  "pip3 list --path /tmp", "pip3 install x", "pip3 --isolated list", "pip3",
                  "pip list -o"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in ["pip3 list", "pip3 list --format=json", "pip3 show requests", "pip3 freeze",
                  "pip3 --version"]:
            with self.subTest(c=c):
                self.assertIsNone(self.ask(c), c)

    def test_recursive_grep_roots(self):
        home = os.path.expanduser("~")
        for c in [f"grep -R --regexp=. {home} /dev/null", f"grep -r -e token {home}",
                  f"grep -rf /dev/null {home}", f"grep --rec x {home}", f"grep -d recurse x {home}",
                  f"grep --directories=recurse x {home}", f"rg --files {home}", f"rg -e x {home}",
                  "grep -f/root/.ssh/id_rsa x /dev/null"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in ["grep -rn TODO .", "grep -R --regexp=TODO src", "rg -e x .", "grep -e home f"]:
            with self.subTest(c=c):
                self.assertIsNone(self.ask(c), c)

    def test_ps_environments(self):
        for c in ["ps eww", "ps axe", "ps auxe", "ps e -o pid", "cat /proc/1/environ",
                  "cat /proc/self/environ"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in ["ps aux", "ps -ef", "ps -eo pid,user,comm", "ps -o user,pid", "ps --sort=-pcpu -e",
                  "ps -u alice"]:
            with self.subTest(c=c):
                self.assertIsNone(self.ask(c), c)

    def test_apt_cache_writes(self):
        for c in ["apt-cache gencaches", "apt-cache -o Dir::Cache=/tmp/x policy",
                  "apt-cache -oDir::Cache=/tmp/x policy", "apt-cache --option=a=b show x",
                  "apt-cache -c /tmp/apt.conf show x", "apt-cache -p /tmp/pkg show x",
                  "apt-cache --pkg-cache=/tmp/p show x", "apt-cache --gen show x"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in ["apt-cache policy python3", "apt-cache search editor", "apt-cache show -a vim",
                  "apt-cache depends vim"]:
            with self.subTest(c=c):
                self.assertIsNone(self.ask(c), c)

    def test_pipeline_length_is_limited(self):
        ok = " | ".join(["cat"] * safety.MAX_COMMANDS)
        self.assertIsNone(self.ask("echo hi | " + " | ".join(["cat"] * (safety.MAX_COMMANDS - 1))))
        self.assertIsNotNone(self.ask(ok + " | cat"))
        self.assertIsNotNone(self.ask("; ".join(["true"] * (safety.MAX_COMMANDS + 1))))
        self.assertIsNotNone(self.ask(" | ".join(["cat"] * 5000)))
        out, err = self.run_cmd(" | ".join(["cat"] * 2000))
        self.assertIn("declined", out)      # asked instead of starting 2000 processes


class ReadScanLimit(TmpCase):
    def test_huge_start_line_stops_at_the_cap(self):
        p = self.dir / "many.txt"
        p.write_bytes(b"x\n" * 600_000)          # 1.2 MB
        with mock.patch.object(tools, "MAX_READ_SCAN", 100_000), \
                mock.patch.object(tools, "READ_ROOTS", [str(self.dir)]):
            out, err = self.ex.run("read_file", {"path": str(p), "start_line": 10_000_000})
        self.assertTrue(err)
        self.assertIn("without reaching line 10000000", out)

    def test_single_huge_line_stops_at_the_cap(self):
        p = self.dir / "oneline.txt"
        p.write_bytes(b"a" * 3_000_000)          # one 3 MB line, no newline
        read = []
        real_open = open

        def counting_open(*a, **k):
            f = real_open(*a, **k)
            orig = f.readline
            f.readline = lambda n=-1: (lambda r: read.append(len(r)) or r)(orig(n))
            return f
        with mock.patch.object(tools, "MAX_READ_SCAN", 200_000), \
                mock.patch.object(tools, "READ_ROOTS", [str(self.dir)]), \
                mock.patch("builtins.open", counting_open):
            out, err = self.ex.run("read_file", {"path": str(p)})
        self.assertFalse(err, out)
        self.assertIn("[line cut]", out)
        self.assertIn("1+ lines total", out)
        self.assertLess(sum(read), 200_000 + 70_000)   # stopped near the cap, not at EOF

    def test_normal_reads_unchanged(self):
        p = self.dir / "small.txt"
        p.write_text("a\nb\nc\n")
        with mock.patch.object(tools, "READ_ROOTS", [str(self.dir)]):
            out, err = self.ex.run("read_file", {"path": str(p), "start_line": 2, "max_lines": 1})
        self.assertFalse(err)
        self.assertIn("2\tb", out)
        self.assertIn("[3 lines total]", out)


class CdFailsAtRuntime(TmpCase):
    def test_vanished_folder_stops_the_plan(self):
        gone = self.dir / "gone"
        gone.mkdir()
        marker = self.dir / "ran"
        command = "cd gone; ls; cd ..; ls"
        plan = self.ex._read_only_plan(command)      # planned while the folder exists
        gone.rmdir()                                 # ...then it disappears
        started = []
        real = tools._run_pipeline

        def spy(steps, cwd, env, timeout):
            started.append((steps, cwd))
            marker.touch()
            return real(steps, cwd, env, timeout)
        with mock.patch.object(tools, "_run_pipeline", spy):
            code, out, err = self.ex._run_plan(plan, 5)
        self.assertEqual(code, 1)
        self.assertIn("no longer exists", err)
        self.assertEqual(started, [])                # no later command ran
        self.assertFalse(marker.exists())
        self.assertEqual(self.ex.cwd, self.dir)      # working folder unchanged

    def test_vanished_folder_through_run_command(self):
        gone = self.dir / "gone"
        gone.mkdir()
        real_plan = self.ex._read_only_plan

        def plan_then_remove(command):
            plan = real_plan(command)
            gone.rmdir()
            return plan
        with mock.patch.object(self.ex, "_read_only_plan", plan_then_remove), \
                mock.patch.object(tools, "_run_pipeline") as pipeline:
            out, err = self.run_cmd("cd gone; ls")
        self.assertTrue(err)
        self.assertIn("no longer exists", out)
        pipeline.assert_not_called()
        self.assertEqual(self.ex.cwd, self.dir)
        self.assertEqual(self.asked, [])


# --- Fourth review: strict option grammars -----------------------------------------------------

class StrictGrammars(TmpCase):
    def ask(self, c):
        return safety.read_only_reason(c, cwd=self.dir)

    def check(self, needs_approval, runs_freely):
        for c in needs_approval:
            with self.subTest(asks=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in runs_freely:
            with self.subTest(free=c):
                self.assertIsNone(self.ask(c), c)

    def test_systemctl_option_values_cannot_hide_the_verb(self):
        self.check(["systemctl -M show restart ssh", "systemctl --machine show restart ssh",
                    "systemctl -H show stop x", "systemctl --host=h status x",
                    "systemctl --root /tmp show x", "systemctl -t show restart x",
                    "systemctl --type show start x", "systemctl -p show restart x",
                    "systemctl -t -M show", "systemctl --now status x", "systemctl --no status x"],
                   ["systemctl status ssh", "systemctl --no-pager status ssh",
                    "systemctl -t service list-units", "systemctl --type=service list-units",
                    "systemctl show -p ActiveState ssh", "systemctl --user list-timers",
                    "systemctl is-active ssh", "systemctl --version"])

    def test_ip_batch_and_unknown_options(self):
        self.check(["ip -batch addr", "ip -b addr", "ip -baddr", "ip --batch addr", "ip -force -b x",
                    "ip -n other link set x down", "ip -netns x addr", "ip link set eth0 down",
                    "ip -c=always link set x up", "ip addr flush dev x"],
                   ["ip addr", "ip -br addr", "ip -4 -o addr show", "ip -j route", "ip route get 1.1.1.1",
                    "ip -color=auto link", "ip -s link show"])

    def test_ss_diag_and_filter_files(self):
        self.check(["ss -D /tmp/out", "ss -tD /tmp/out", "ss --diag=/tmp/out", "ss --dia /tmp/out",
                    "ss -F filter", "ss -K"],
                   ["ss -tlnp", "ss -s", "ss -tan state established"])

    def test_nvidia_smi_exact_options(self):
        self.check(["nvidia-smi -den 1", "nvidia-smi -pm 1", "nvidia-smi -dm 1", "nvidia-smi -i 0 -pl 100",
                    "nvidia-smi -i -pm", "nvidia-smi -r", "nvidia-smi -f /tmp/log", "nvidia-smi -e 0",
                    "nvidia-smi -ac 1,2", "nvidia-smi -c 3"],
                   ["nvidia-smi", "nvidia-smi -L", "nvidia-smi -q -d MEMORY", "nvidia-smi -i 0 -q",
                    "nvidia-smi --query-gpu=name,memory.used --format=csv", "nvidia-smi topo -m"])

    def test_dash_operands_after_double_dash_are_checked(self):
        ssh = Path.home() / ".ssh"
        self.check(["cat -- -key/../../" + str(ssh.relative_to("/")) + "/id_ed25519",
                    "cat -- -x/../.env", "head -- -/.env", f"grep -r -e needle -- {Path.home()}",
                    "grep -r -e needle -- -vault/../../../../../" + str(Path.home().relative_to("/"))],
                   ["cat -- -notes.txt", "grep -r -e needle -- -src"])

    def test_dash_named_symlink_to_a_key_is_checked(self):
        link = self.dir / "-key"
        link.symlink_to(Path.home() / ".ssh" / "id_ed25519")   # target need not exist
        self.assertIsNotNone(self.ask("cat -- -key"))
        out, err = self.run_cmd("cat -- -key")
        self.assertIn("declined", out)

    def test_values_glued_to_short_options_are_checked(self):
        self.check(["file -f.env", "date -f.env", "grep -f.env x", "grep -rf.env x",
                    "file -m/root/magic x", f"jq -L{Path.home()}/.ssh . f"],
                   ["grep -n5 x f", "head -n5 f", "ls -la", "cut -d= -f2 f"])

    def test_file_cannot_run_decompressors(self):
        self.check(["file -z x", "file -Z x", "file -S x", "file -Sz x", "file --uncompress x",
                    "file --no-sandbox x", "file --uncom x", "file -C -m m"],
                   ["file x", "file -b --mime-type x", "file -L x"])

    def test_auto_run_commands_use_system_programs_only(self):
        env = tools.minimal_env(system_only=True)
        self.assertNotIn(".local/bin", env["PATH"])
        self.assertNotIn("/usr/local", env["PATH"])
        seen = []
        with mock.patch.object(tools, "_run_pipeline",
                               lambda steps, cwd, env, t: seen.append(env["PATH"]) or (0, "", "")):
            self.run_cmd("ls")
        self.assertEqual(seen, ["/usr/sbin:/usr/bin:/sbin:/bin"])
        self.assertIn(".local/bin", tools.minimal_env()["PATH"])   # approved commands keep it

    def test_option_values_cannot_hide_subcommands(self):
        self.check(["flatpak --installation list install APP", "flatpak --installation=x install APP",
                    "flatpak --arch list install x", "snap --color list install x",
                    "apt-cache -t show gencaches", "pip --format list install x",
                    "pip3 --exclude list install x", "flatpak --instal=x list"],
                   ["flatpak list", "flatpak --installation=default list", "flatpak list --app",
                    "flatpak --user info org.x.App", "snap list", "snap list --all",
                    "apt-cache -t noble policy vim", "pip list --format json", "pip3 list --format=json"])

    def test_network_lookups_ask_and_mark_outside_content(self):
        self.check(["snap find editor", "snap info firefox", "flatpak search gimp",
                    "flatpak remote-ls flathub", "pip list --outdated", "pip3 list -o",
                    "pip list --uptodate"], ["snap list", "flatpak remotes"])
        for c in ["snap find x", "snap info x", "flatpak search x", "flatpak remote-ls r",
                  "pip3 list --outdated", "pip list -o"]:
            with self.subTest(c=c):
                self.assertTrue(safety.fetches_remote(c), c)
        self.assertFalse(safety.fetches_remote("snap list"))
        self.answer = True
        with mock.patch.object(tools.Executor, "_run_shell", return_value=(0, "results", "")):
            self.run_cmd("snap find editor")
        self.assertTrue(self.ex.outside_sources)

    def test_read_cap_is_exact(self):
        cap = 100_000
        for name, data in [("long", b"a" * 3_000_000), ("lines", b"x" * 100 + b"\n" * 500_000),
                           ("mixed", (b"y" * 70_000 + b"\n") * 40)]:
            p = self.dir / name
            p.write_bytes(data)
            read = []
            real_open = open

            def counting_open(*a, **k):
                f = real_open(*a, **k)
                for meth in ("read", "readline"):
                    orig = getattr(f, meth)
                    setattr(f, meth, (lambda o: lambda n=-1: (lambda r: read.append(len(r)) or r)(o(n)))(orig))
                return f
            with self.subTest(name=name), mock.patch.object(tools, "MAX_READ_SCAN", cap), \
                    mock.patch.object(tools, "READ_ROOTS", [str(self.dir)]), \
                    mock.patch("builtins.open", counting_open):
                self.ex.run("read_file", {"path": str(p), "start_line": 10**9})
                self.assertLessEqual(sum(read), cap)


# --- Fifth review: recommended set -------------------------------------------------------------

class FifthReview(TmpCase):
    ask = StrictGrammars.ask
    check = StrictGrammars.check

    def test_file_lists_from_other_files_ask(self):
        self.check(["sort --files0-from=- ", "printf x | sort --files0-from -", "sort --files0=list",
                    "wc --files0-from=list", "du --files0-from=list", "find -files0-from list",
                    "file -f list", "file --files-from list", "md5sum -c sums", "sha256sum --check s",
                    "sha1sum -c s", "mimetype --namefile list", "mimetype --stdin"],
                   ["sort f", "wc -l f", "du -sh .", "find . -name x", "file f", "sha256sum f",
                    "md5sum f g", "mimetype f"])

    def test_sort_temporary_directory_asks(self):
        self.check(["sort -T /tmp f", "sort -T/tmp f", "sort --temporary-directory=/tmp f",
                    "sort --temp=/tmp f", "sort -S 1K -T . f"], ["sort -S 1M f", "sort -rn f"])

    def test_proc_pid_is_private(self):
        self.check(["cat /proc/1/cmdline", "cat /proc/self/cmdline", "cat /proc/1/environ",
                    "ls /proc/1", "grep -aR x /proc/1", "grep -r x /proc", "rg x /proc/self",
                    "cat /proc/thread-self/cmdline", "cd /proc/1 && cat cmdline"],
                   ["cat /proc/cpuinfo", "cat /proc/meminfo", "head /proc/loadavg", "ls /proc/sys"])

    def test_systemctl_show_environment_asks(self):
        self.check(["systemctl show ssh", "systemctl --user show x", "systemctl show -p Environment x",
                    "systemctl show --property=Environment x", "systemctl show -pEnvironment x",
                    "systemctl show -p ActiveState,EnvironmentFiles x", "systemctl show -P Environment x"],
                   ["systemctl show -p ActiveState ssh", "systemctl show --property=MainPID,ActiveState x",
                    "systemctl show -P ActiveState x", "systemctl status ssh"])

    def test_lspci_lookups_and_polling_modes_ask(self):
        self.check(["lspci -q", "lspci -Q", "lspci -qq", "lspci -vq", "lspci -O net.domain=x",
                    "free -s 1", "free --seconds=1", "free -c 3", "lsof -r", "lsof -r1", "lsof +r 2",
                    "lsof -nPr", "ss -E", "ss --events", "nvidia-smi -l 1", "nvidia-smi --loop=1",
                    "nvidia-smi -lms 100", "nvidia-smi --query-gpu=name --format=csv -l 1"],
                   ["lspci", "lspci -nn", "lspci -vk", "free -h", "lsof -i :8080", "lsof -cfirefox",
                    "lsof -p 1234", "lsof -nP -iTCP", "ss -tlnp", "nvidia-smi -q"])

    def test_pip_runs_isolated(self):
        env = tools.minimal_env(system_only=True)
        self.assertEqual(env["PYTHONNOUSERSITE"], "1")
        self.assertEqual(env["PIP_NO_INDEX"], "1")
        self.assertEqual(env["PIP_DISABLE_PIP_VERSION_CHECK"], "1")
        self.assertEqual(env["PIP_CONFIG_FILE"], os.devnull)
        self.assertNotIn("PYTHONNOUSERSITE", tools.minimal_env())   # approved commands unchanged
        # A sitecustomize.py in the user site must not run: check with the real interpreter.
        import subprocess
        py = "/usr/bin/python3"      # the interpreter system pip runs on (not the venv's)
        if not os.path.exists(py):
            self.skipTest("no system python3")
        home = self.dir / "home"
        site = subprocess.run([py, "-c", "import site; print(site.getusersitepackages())"],
                              env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True).stdout.strip()
        Path(site).mkdir(parents=True)
        marker = self.dir / "ran"
        (Path(site) / "usercustomize.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
        env = tools.minimal_env(home=home, system_only=True)
        subprocess.run([py, "-c", "pass"], env=env, check=True)
        self.assertFalse(marker.exists())
        subprocess.run([py, "-c", "pass"], env=dict(env, PYTHONNOUSERSITE=""), check=True)
        self.assertTrue(marker.exists())          # the test setup itself works

    def test_swapped_cd_target_stops_the_plan(self):
        real = self.dir / "safe"
        other = self.dir / "other"
        real.mkdir()
        other.mkdir()
        (other / "config").write_text("secret\n")
        plan = self.ex._read_only_plan("cd safe; cat config")
        real.rmdir()
        real.symlink_to(other)                    # swapped for a link after planning
        with mock.patch.object(tools, "_run_pipeline") as pipeline:
            code, out, err = self.ex._run_plan(plan, 5)
        self.assertEqual(code, 1)
        self.assertIn("replaced", err)
        pipeline.assert_not_called()
        self.assertEqual(self.ex.cwd, self.dir)

    def test_replaced_cd_target_same_path_stops_the_plan(self):
        d = self.dir / "safe"
        d.mkdir()
        plan = self.ex._read_only_plan("cd safe; ls")
        d.rename(self.dir / "old")
        d.mkdir()                                 # a different folder at the same path
        with mock.patch.object(tools, "_run_pipeline") as pipeline:
            code, out, err = self.ex._run_plan(plan, 5)
        self.assertEqual(code, 1)
        pipeline.assert_not_called()

    def test_unchanged_cd_still_runs(self):
        (self.dir / "safe").mkdir()
        out, err = self.run_cmd("cd safe; pwd")
        self.assertFalse(err, out)
        self.assertIn("safe", out)


# --- Terminal line editing and API-key error messages ------------------------------------------

class LineEditing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_tab_completes_commands_only(self):
        from assistant import cli
        self.assertEqual([cli.complete_command("/mo", i) for i in range(3)], ["/models", "/model ", None])
        self.assertEqual(cli.complete_command("/h", 0), "/history")
        self.assertIsNone(cli.complete_command("show", 0))

    def test_prompt_colours_are_zero_width(self):
        from assistant import cli
        p = cli.readline_prompt("\033[32myou>\033[0m ")
        self.assertEqual(p, "\001\033[32m\002you>\001\033[0m\002 ")

    def test_no_line_editing_without_a_terminal(self):
        from assistant import cli
        with mock.patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            self.assertFalse(cli.setup_line_editing())

    def test_history_is_private_and_skips_blanks_and_repeats(self):
        import readline
        from assistant import cli
        path = self.dir / "state" / "input_history"
        path.parent.mkdir()
        readline.clear_history()
        self.addCleanup(readline.clear_history)
        with mock.patch.object(cli, "history_file", return_value=path):
            for line in ["df -h", "", "df -h", "free -m"]:
                readline.add_history(line)
                cli.save_history(line)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        items = [readline.get_history_item(i) for i in range(1, readline.get_current_history_length() + 1)]
        self.assertEqual(items, ["df -h", "free -m"])
        self.assertIn("free -m", path.read_text())

    def test_up_arrow_recalls_earlier_request_in_a_real_terminal(self):
        """Drive the real prompt through a pseudo-terminal: type a line, then press Up + Enter."""
        import pty
        import select
        import subprocess
        import sys
        state = self.dir / "state"
        script = ("import sys; from assistant import cli\n"
                  "assert cli.setup_line_editing()\n"
                  "for _ in range(2):\n"
                  "    t = input(cli.readline_prompt('\\033[32myou>\\033[0m ')).strip(); cli.save_history(t)\n"
                  "    print('GOT[' + t + ']', flush=True)\n")
        master, slave = pty.openpty()
        env = dict(os.environ, XDG_STATE_HOME=str(state), HOME=str(self.dir), TERM="xterm")
        proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave, stderr=slave,
                                cwd=str(ROOT), env=env, close_fds=True)
        os.close(slave)
        out = b""

        def read_until(token, timeout=10, times=1):
            nonlocal out
            end = time.time() + timeout
            while out.count(token) < times and time.time() < end:
                if select.select([master], [], [], 0.2)[0]:
                    try:
                        out += os.read(master, 4096)
                    except OSError:
                        break
            return out.count(token) >= times
        try:
            self.assertTrue(read_until(b"you>"))
            os.write(master, b"free -h\r")
            self.assertTrue(read_until(b"GOT[free -h]"))
            self.assertTrue(read_until(b"you>", times=2))
            os.write(master, b"\x1b[A\r")            # Up arrow, then Enter
            self.assertTrue(read_until(b"GOT[free -h]", times=2), out)
        finally:
            proc.wait(10)
            os.close(master)
        self.assertNotIn(b"^[[A", out)
        hist = state / "linux-assistant" / "input_history"
        self.assertEqual(stat.S_IMODE(hist.stat().st_mode), 0o600)


class KeyErrors(unittest.TestCase):
    class AuthenticationError(Exception):
        pass

    def backend(self, source):
        return type("B", (), {"key_source": source})()

    def test_key_from_shell_environment_is_named(self):
        e = self.AuthenticationError("401 invalid x-api-key")
        msg = agent_mod.explain_error(e, self.backend("env"))
        self.assertIn("rejected the API key", msg)
        self.assertIn("~/.bashrc", msg)
        self.assertIn("unset ANTHROPIC_API_KEY", msg)
        self.assertIn(".env", msg)

    def test_key_from_env_file_and_missing_key(self):
        e = self.AuthenticationError("401")
        self.assertIn(agent_mod.ENV_FILE, agent_mod.explain_error(e, self.backend("file")))
        self.assertIn("no key was found", agent_mod.explain_error(e, self.backend("none")))

    def test_other_errors_unchanged(self):
        self.assertEqual(agent_mod.explain_error(ValueError("boom")), "ValueError: boom")

    def test_key_source_detection_never_reads_the_value(self):
        fake = "sk-ant-" + "FAKE1" * 8
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": fake}):
            self.assertEqual(agent_mod.key_source(), "env")
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(agent_mod, "ENV_FILE", "/nonexistent/.env"):
            self.assertEqual(agent_mod.key_source(), "none")
        with tempfile.NamedTemporaryFile() as f, mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(agent_mod, "ENV_FILE", f.name):
            self.assertEqual(agent_mod.key_source(), "file")
        msg = agent_mod.explain_error(self.AuthenticationError(f"bad key {fake[:10]}"), self.backend("env"))
        self.assertNotIn(fake, msg)

    def test_claude_backend_records_where_its_key_came_from(self):
        fake = "sk-ant-" + "FAKE2" * 8
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": fake}):
            b = ClaudeBackend("claude-opus-5-5")
        self.assertEqual(b.key_source, "env")


class TerminalApprovals(unittest.TestCase):
    """Approvals are read from the controlling terminal; this broke on Python 3.12 because a
    text-mode "r+" open of /dev/tty needs a seekable file, so every approval was declined."""

    def run_in_pty(self, script, keys):
        import fcntl
        import pty
        import select
        import subprocess
        import sys
        import termios
        master, slave = pty.openpty()

        def make_controlling_terminal():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave, stderr=slave,
                                cwd=str(ROOT), preexec_fn=make_controlling_terminal, close_fds=True)
        os.close(slave)
        out, sent = b"", False
        end = time.time() + 15
        while time.time() < end:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if not sent and b"[y/n]" in out:
                os.write(master, keys)
                sent = True
            if proc.poll() is not None and not select.select([master], [], [], 0.1)[0]:
                break
        proc.wait(10)
        os.close(master)
        return out

    def test_yes_is_read_from_the_terminal(self):
        out = self.run_in_pty("from assistant import cli\n"
                              "print('RESULT', cli.approve('Check memory', 'top -bn1', 'test'))", b"y\r")
        self.assertIn(b"RESULT True", out, out)
        self.assertNotIn(b"No terminal", out)

    def test_no_is_read_from_the_terminal(self):
        out = self.run_in_pty("from assistant import cli\n"
                              "print('RESULT', cli.approve('x', 'rm f', 'test'))", b"n\r")
        self.assertIn(b"RESULT False", out, out)

    def test_piped_input_is_never_an_approval(self):
        import subprocess
        import sys
        r = subprocess.run([sys.executable, "-c", "from assistant import cli\n"
                            "print('RESULT', cli.approve('x', 'rm f', 'test'))"],
                           input="y\n", capture_output=True, text=True, cwd=str(ROOT),
                           start_new_session=True)   # no controlling terminal
        self.assertIn("RESULT False", r.stdout)
        self.assertIn("No terminal", r.stdout)


class EverydayReadsRunFreely(TmpCase):
    def test_top_batch_snapshot(self):
        for c in ["top -bn1", "top -b -n 1", "top -bn1 | head -15", "top -bn1 -o %MEM",
                  "free -h; echo; uptime; nproc; echo; top -bn1 | head -15",
                  "cat /sys/class/thermal/thermal_zone*/type /sys/class/thermal/thermal_zone*/temp"]:
            with self.subTest(c=c):
                self.assertIsNone(safety.read_only_reason(c, cwd=self.dir), c)
        for c in ["top", "top -b", "top -n 1", "top -bn100", "top -b -n 99", "top -bn1 -k 1",
                  "top -bn1 -r 5"]:
            with self.subTest(c=c):
                self.assertIsNotNone(safety.read_only_reason(c, cwd=self.dir), c)

    def test_tool_description_steers_to_plain_commands(self):
        desc = next(t for t in tools.TOOLS if t["name"] == "run_command")["description"]
        self.assertIn("thermal_zone*", desc)
        self.assertIn("top -bn1", desc)


class PromptHints(unittest.TestCase):
    def run_main(self, inputs):
        import contextlib
        import io
        import sys
        from assistant import cli
        backend = type("B", (), {"label": lambda self: "fake (local)", "spec": "ollama:fake"})()
        agent = type("A", (), {"backend": backend, "voice": False, "is_cloud": lambda self: False})()
        session = type("S", (), {"agent": agent})()
        buf = io.StringIO()
        with mock.patch("assistant.history.Session", return_value=session), \
                mock.patch("assistant.history.ChatStore"), \
                mock.patch("assistant.history.default_model", return_value="ollama:fake"), \
                mock.patch.object(sys, "argv", ["assistant"]), \
                mock.patch("builtins.input", side_effect=inputs), \
                contextlib.redirect_stdout(buf):
            cli.main()
        return buf.getvalue()

    def test_hints_shown_before_every_prompt(self):
        out = self.run_main(["/help", "/help", EOFError()])
        from assistant import cli
        self.assertEqual(out.count(cli.HINTS), 3)       # before each of the three prompts
        for c in ["/models", "/model N", "/history", "/open N", "/new", "/voice", "/help", "/quit"]:
            self.assertIn(c, cli.HINTS)

    def test_hints_can_be_turned_off_and_on(self):
        from assistant import cli
        out = self.run_main(["/hints", "/hints", EOFError()])
        self.assertIn("Command hints off.", out)
        self.assertIn("Command hints on.", out)
        self.assertEqual(out.count(cli.HINTS), 2)       # first prompt, and again after turning on
        self.assertEqual(cli.complete_command("/hin", 0), "/hints")


class DesktopApps(TmpCase):
    """Window apps must not hang the chat: run_command waits for exit, open_app doesn't."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(tools, "APP_STARTUP_WAIT", 0.5)
        p.start()
        self.addCleanup(p.stop)

    def test_run_command_refuses_window_apps_without_asking(self):
        for c in ["libreoffice --writer", "nohup libreoffice x &", "google-chrome https://x.org",
                  "xdg-open f.pdf", "sudo gedit /etc/hosts", "setsid firefox"]:
            with self.subTest(c=c):
                out, err = self.run_cmd(c)
                self.assertTrue(err)
                self.assertIn("open_app", out)
        self.assertEqual(self.asked, [])

    def test_headless_office_commands_still_allowed(self):
        for c in ["soffice --headless --convert-to odt --outdir /tmp x.txt", "libreoffice --version",
                  "which libreoffice", "gio info x"]:
            with self.subTest(c=c):
                self.assertIsNone(safety.starts_desktop_app(c), c)

    def open(self, command):
        return self.ex.run("open_app", {"command": command, "purpose": "test"})

    def test_open_app_returns_while_the_app_keeps_running(self):
        import subprocess
        self.answer = True
        start = time.time()
        out, err = self.open("sleep 4242.5")
        self.assertFalse(err, out)
        self.assertLess(time.time() - start, 3)
        self.assertIn("is running", out)
        r = subprocess.run(["pgrep", "-f", "sleep 4242.5$"], capture_output=True, text=True)
        self.assertTrue(r.stdout.strip(), "the app should still be running")
        for pid in r.stdout.split():
            os.kill(int(pid), 9)

    def test_open_app_reports_an_immediate_failure(self):
        self.answer = True
        out, err = self.open("false")
        self.assertTrue(err)
        self.assertIn("exited at once with code 1", out)
        out, err = self.open("true")
        self.assertFalse(err)
        self.assertIn("handed off", out)

    def test_open_app_needs_approval(self):
        with mock.patch.object(tools.subprocess, "Popen") as popen, \
                mock.patch("shutil.which", return_value="/usr/bin/libreoffice"):
            out, err = self.open("libreoffice --writer")
        self.assertIn("declined", out)
        popen.assert_not_called()
        self.assertEqual(self.asked[0][1], "libreoffice --writer")

    def test_open_app_refusals(self):
        self.answer = True
        out, err = self.open("rm -rf /")
        self.assertIn("Refused", out)
        out, err = self.open("no-such-program-xyz file")
        self.assertIn("not installed", out)
        self.assertEqual(len(self.asked), 0)

    def test_open_app_uses_no_shell(self):
        self.answer = True
        with mock.patch.object(tools.subprocess, "Popen") as popen:
            popen.return_value.wait.side_effect = tools.subprocess.TimeoutExpired("x", 1)
            self.open("echo 'a; rm -rf ~' $HOME")
        argv = popen.call_args[0][0]
        self.assertEqual(argv[1:], ["a; rm -rf ~", "$HOME"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_tools_advertise_open_app(self):
        names = [t["name"] for t in tools.TOOLS]
        self.assertIn("open_app", names)
        run = next(t for t in tools.TOOLS if t["name"] == "run_command")["description"]
        self.assertIn("open_app", run)


class LocalModelSafety(Base):
    def test_overwrite_keeps_a_backup_and_warns_when_much_shorter(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            ws = d / "ws"
            ws.mkdir()
            f = ws / "song.html"
            original = "<!DOCTYPE html>\n" + "<p>வரி</p>\n" * 60
            f.write_text(original)
            asked = []
            ex = tools.Executor(tools.Hooks(approve=lambda s, det, r: asked.append(r) or True,
                                            event=lambda k, p: self.notices.append(p.get("text"))
                                            if k == "notice" else None), cwd=ws)
            with mock.patch.object(tools, "WORKSPACE", ws), \
                    mock.patch.object(tools, "AUDIT_LOG", d / "state" / "audit.log"):
                out, err = ex.run("write_file", {"path": str(f), "content": "<!DOCTYPE html>\n<html lang="})
            self.assertFalse(err, out)
            self.assertIn("much shorter", asked[0])
            self.assertIn("backup", asked[0])
            backups = list((d / "state" / "backups").iterdir())
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), original)
            self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((d / "state" / "backups").stat().st_mode), 0o700)
            self.assertIn(str(backups[0]), out)
            self.assertTrue(any(str(backups[0]) in (n or "") for n in self.notices))

    def test_new_files_need_no_backup(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            ex = tools.Executor(tools.Hooks(approve=lambda *a: True), cwd=d)
            with mock.patch.object(tools, "WORKSPACE", d), \
                    mock.patch.object(tools, "AUDIT_LOG", d / "state" / "audit.log"):
                out, err = ex.run("write_file", {"path": str(d / "new.txt"), "content": "hi"})
            self.assertNotIn("previous version", out)
            self.assertFalse((d / "state" / "backups").exists())

    def test_local_models_show_a_waiting_line(self):
        events = []
        hooks = tools.Hooks(approve=lambda *a: True, event=lambda k, p: events.append((k, p)))
        s = Session(self.store, "ollama:qwen3-coder:30b", hooks)
        s.ask("hello")
        self.assertTrue(any(k == "waiting" and "qwen3-coder" in p["text"] for k, p in events))
        events.clear()
        c = Session(self.store, "claude", hooks)
        c.ask("hello")
        self.assertFalse(any(k == "waiting" for k, _ in events))
        saved = self.store.load(s.chat["id"])
        self.assertFalse(any("thinking" in (e.get("text") or "") for e in saved["transcript"]))


class ShellKeyFallback(unittest.TestCase):
    """An old key exported by ~/.bashrc overrides .env; when Anthropic rejects it, use .env's."""

    def setUp(self):
        import anthropic
        self.anthropic = anthropic
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_file = Path(self.tmp.name) / ".env"
        self.good = "sk-ant-" + "GOOD0" * 8          # synthetic, never real
        self.bad = "sk-ant-" + "BAD00" * 8
        self.env_file.write_text(f"ANTHROPIC_API_KEY={self.good}\n")
        for target, attr, value in [(agent_mod, "ENV_FILE", str(self.env_file)),
                                    (agent_mod, "_shell_key_rejected", False)]:
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": self.bad})
        p.start()
        self.addCleanup(p.stop)

    def fake_create(self, used):
        anthropic = self.anthropic
        reply = mock.Mock(stop_reason="end_turn", content=[])

        def create(client, **kw):
            used.append(client.api_key)
            if client.api_key != self.good:
                resp = mock.Mock(status_code=401, headers={}, request=mock.Mock())
                raise anthropic.AuthenticationError("invalid x-api-key", response=resp, body=None)
            return reply
        return create

    def run_step(self, backend, used):
        create = self.fake_create(used)
        with mock.patch.object(type(backend.client.beta.messages), "create",
                               lambda msgs, **kw: create(backend.client, **kw)):
            return backend.step("sys", [{"role": "user", "text": "hi"}])

    def test_rejected_shell_key_falls_back_to_env_file(self):
        b = ClaudeBackend("claude-opus-5-5")
        used = []
        text, calls, raw = self.run_step(b, used)
        self.assertEqual(used, [self.bad, self.good])
        self.assertEqual(b.key_source, "file")
        self.assertIn("~/.bashrc", b.notice)
        self.assertNotIn(self.good, b.notice)
        self.assertNotIn(self.bad, b.notice)
        # A model switch afterwards goes straight to the .env key.
        b2 = ClaudeBackend("claude-sonnet-5-5")
        used2 = []
        self.run_step(b2, used2)
        self.assertEqual(used2, [self.good])

    def test_no_fallback_when_env_file_has_the_same_key(self):
        self.env_file.write_text(f"ANTHROPIC_API_KEY={self.bad}\n")
        b = ClaudeBackend("claude-opus-5-5")
        with self.assertRaises(self.anthropic.AuthenticationError):
            self.run_step(b, [])

    def test_no_fallback_when_key_came_from_env_file(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.env_file.write_text(f"ANTHROPIC_API_KEY={self.bad}\n")
            b = ClaudeBackend("claude-opus-5-5")
            self.assertEqual(b.key_source, "file")
            with self.assertRaises(self.anthropic.AuthenticationError):
                self.run_step(b, [])

    def test_agent_shows_the_notice_once(self):
        events = []
        a = agent_mod.Agent("claude", tools.Hooks(approve=lambda *x: False,
                                                  event=lambda k, p: events.append((k, p))))
        used = []
        create = self.fake_create(used)
        with mock.patch.object(type(a.backend.client.beta.messages), "create",
                               lambda msgs, **kw: create(a.backend.client, **kw)):
            a.ask("hi")
            a.ask("again")
        notices = [p["text"] for k, p in events if k == "notice"]
        self.assertEqual(len(notices), 1)
        self.assertIn(".env", notices[0])


class OllamaReads(TmpCase):
    def test_list_and_inspect_run_freely(self):
        for c in ["ollama ps", "ollama list", "ollama ls", "ollama show llama3.1:70b",
                  "ollama show --modelfile qwen3-coder:30b", "ollama --version", "ollama ps | head -5"]:
            with self.subTest(c=c):
                self.assertIsNone(safety.read_only_reason(c, cwd=self.dir), c)

    def test_changes_still_ask(self):
        for c in ["ollama run llama3.1:70b", "ollama pull x", "ollama rm x", "ollama stop x",
                  "ollama create x -f M", "ollama push x", "ollama serve", "ollama cp a b",
                  "ollama signin", "ollama launch", "ollama", "ollama --host x ps",
                  "ollama show --modelf x", "/usr/local/bin/ollama ps"]:
            with self.subTest(c=c):
                self.assertIsNotNone(safety.read_only_reason(c, cwd=self.dir), c)

    def test_only_ollama_is_looked_up_in_usr_local_bin(self):
        path = safety.trusted_executable("ollama") if os.path.exists("/usr/local/bin/ollama") else None
        if path:
            self.assertEqual(path, "/usr/local/bin/ollama")
        with mock.patch.object(safety, "EXTRA_TRUSTED", {}):
            with self.assertRaises(safety.NotReadOnly):
                safety.trusted_executable("ollama")
        self.assertNotIn("/usr/local/bin", safety.TRUSTED_DIRS)


class UnloadOnSwitch(Base):
    LOADED = {"llama3.1:70b": 53_000_000_000, "qwen3-coder:30b": 21_000_000_000}

    def test_offer_only_when_leaving_a_loaded_local_model(self):
        with mock.patch.object(agent_mod, "loaded_models", return_value=dict(self.LOADED)):
            self.assertEqual(agent_mod.unload_offer("ollama:llama3.1:70b", "ollama:qwen3-coder:30b"),
                             {"model": "llama3.1:70b", "gb": 53.0})
            self.assertEqual(agent_mod.unload_offer("ollama:qwen3-coder:30b", "claude")["model"],
                             "qwen3-coder:30b")
            self.assertIsNone(agent_mod.unload_offer("claude", "ollama:llama3.1:70b"))
            self.assertIsNone(agent_mod.unload_offer("ollama:llama3.1:70b", "ollama:llama3.1:70b"))
            self.assertIsNone(agent_mod.unload_offer("ollama:llama3.2:latest", "claude"))   # not loaded

    def test_unload_only_touches_loaded_models(self):
        posted = []

        class FakeClient:
            def __init__(self, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def post(self, path, json): posted.append((path, json)); return mock.Mock(status_code=200)
        with mock.patch.object(agent_mod, "loaded_models", return_value=dict(self.LOADED)), \
                mock.patch.object(agent_mod.httpx, "Client", FakeClient):
            agent_mod.unload_model("llama3.1:70b")
            with self.assertRaises(ValueError):
                agent_mod.unload_model("../../api/delete")
        self.assertEqual(posted, [("/api/generate", {"model": "llama3.1:70b", "keep_alive": 0})])

    def run_switch(self, answer):
        import contextlib
        import io
        from assistant import cli
        buf = io.StringIO()
        with mock.patch.object(agent_mod, "loaded_models", return_value=dict(self.LOADED)), \
                mock.patch.object(agent_mod, "unload_model") as unload, \
                mock.patch.object(cli, "tty_input", return_value=answer) as asked, \
                contextlib.redirect_stdout(buf):
            cli.offer_unload("ollama:llama3.1:70b", "ollama:qwen3-coder:30b")
        return buf.getvalue(), unload, asked

    def test_terminal_asks_and_unloads_on_yes(self):
        out, unload, asked = self.run_switch("y")
        self.assertIn("Unload llama3.1:70b", asked.call_args[0][0])
        self.assertIn("53.0 GB", asked.call_args[0][0])
        unload.assert_called_once_with("llama3.1:70b")
        self.assertIn("Unloaded llama3.1:70b", out)

    def test_terminal_keeps_it_on_no(self):
        for answer in ("n", "", None):
            with self.subTest(answer=answer):
                out, unload, _ = self.run_switch(answer)
                unload.assert_not_called()
                self.assertIn("stays loaded", out)

    def test_web_offers_and_unloads(self):
        from assistant import web
        models = FAKE_MODELS + [{"spec": "ollama:llama3.1:70b", "label": "llama3.1:70b", "group": "local"}]
        with mock.patch.object(web, "list_models", return_value=models), \
                mock.patch.object(agent_mod, "loaded_models", return_value=dict(self.LOADED)), \
                mock.patch.object(web, "unload_model") as unload:
            client = TestClient(web.create_app("claude", 8765, "tok", store=self.store),
                                base_url="http://127.0.0.1:8765")
            ws_cm = client.websocket_connect("ws://127.0.0.1:8765/ws?t=tok",
                                             headers={"origin": "http://127.0.0.1:8765"})
            ws = ws_cm.__enter__()
            self.addCleanup(ws_cm.__exit__, None, None, None)
            ws.send_json({"type": "model", "spec": "ollama:llama3.1:70b"})
            ws.send_json({"type": "model", "spec": "ollama:qwen3-coder:30b"})
            seen = []
            while not any(m.get("type") == "unload_offer" for m in seen):
                seen.append(ws.receive_json())
            offer = next(m for m in seen if m["type"] == "unload_offer")
            self.assertEqual(offer["model"], "llama3.1:70b")
            ws.send_json({"type": "unload", "model": "llama3.1:70b"})
            while (m := ws.receive_json()).get("type") != "unloaded":
                pass
            ws.send_json({"type": "unload", "model": "qwen3-coder:30b"})   # the one in use
            while (m := ws.receive_json()).get("type") != "error":
                pass
            self.assertIn("this chat is using", m["text"])
        unload.assert_called_once_with("llama3.1:70b")


class SixthReview(TmpCase):
    def ask(self, c):
        return safety.read_only_reason(c, cwd=self.dir)

    def test_hard_links_ask(self):
        (self.dir / "key").write_text("secret\n")
        os.link(self.dir / "key", self.dir / "note")
        for c in ["cat note", "head note", "grep x note", "cat key"]:
            with self.subTest(c=c):
                self.assertIn("hard links", self.ask(c) or "")
        self.assertIsNone(self.ask("ls -l note"))
        (self.dir / "plain.txt").write_text("hi\n")
        self.assertIsNone(self.ask("cat plain.txt"))
        with mock.patch.object(tools, "READ_ROOTS", [str(self.dir)]):
            self.ex.run("read_file", {"path": str(self.dir / "note")})
        self.assertIn("hard links", self.asked[0][2])

    def test_proc_fd_links_are_private(self):
        f = self.dir / "session"
        f.write_text("token\n")
        fh = open(f)
        self.addCleanup(fh.close)
        link = f"/proc/{os.getpid()}/fd/{fh.fileno()}"
        f.unlink()                                  # deleted but still open
        self.assertTrue(safety.secret_path(link))
        self.assertIsNotNone(self.ask(f"cat {link}"))
        self.assertIsNotNone(self.ask(f"cat /proc/self/fd/{fh.fileno()}"))
        with mock.patch.object(tools, "READ_ROOTS", ["/"]):
            out, err = self.ex.run("read_file", {"path": link})
        self.assertIn("declined", out)

    def test_devices_and_pipes_ask(self):
        os.mkfifo(self.dir / "pipe")
        for c in ["cat pipe", "head -c 10 /dev/urandom", "sort /dev/urandom", "cat /dev/zero",
                  "wc -c /dev/zero", "grep x /dev/urandom", "file -s /dev/sda"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        for c in ["ls -l pipe", "ls /dev", "stat /dev/null", "cat /dev/null", "cat /proc/cpuinfo",
                  "cat /sys/class/thermal/thermal_zone*/temp", "df -h", "find . -type p"]:
            with self.subTest(c=c):
                self.assertIsNone(self.ask(c), c)
        out, err = self.run_cmd("cat pipe")           # asks (declined) instead of blocking forever
        self.assertIn("declined", out)

    def test_network_folders_ask_and_mark_outside(self):
        mnt = self.dir / "mnt"
        mnt.mkdir()
        (mnt / "notes.txt").write_text("remote\n")
        mounts = [(str(mnt), "fuse.sshfs"), ("/", "ext4")]
        with mock.patch.object(safety, "_mounts", return_value=mounts):
            self.assertTrue(safety.network_path(mnt / "notes.txt"))
            self.assertFalse(safety.network_path(self.dir))
            for c in ["cat mnt/notes.txt", "ls mnt", "grep -r x mnt", "cd mnt && ls"]:
                with self.subTest(c=c):
                    self.assertIn("network", self.ask(c) or "", c)
            with mock.patch.object(tools, "READ_ROOTS", [str(self.dir)]):
                self.answer = True
                out, err = self.ex.run("read_file", {"path": str(mnt / "notes.txt")})
            self.assertIn("network", self.asked[-1][2])
            self.assertTrue(any("network" in x for x in self.ex.outside_sources))

    def test_real_mount_table_is_read(self):
        self.assertTrue(any(m == "/" for m, _ in safety._mounts()))

    def test_lsof_portmapper_lookup_asks(self):
        for c in ["lsof +M", "lsof +M -i", "lsof -n +M"]:
            with self.subTest(c=c):
                self.assertIsNotNone(self.ask(c), c)
        self.assertIsNone(self.ask("lsof -M -i :8080"))


class OtherDistros(TmpCase):
    def test_family_detection(self):
        cases = {"ubuntu": ({"ID": "ubuntu", "ID_LIKE": "debian"}, "debian"),
                 "mint": ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, "debian"),
                 "fedora": ({"ID": "fedora"}, "fedora"),
                 "rocky": ({"ID": "rocky", "ID_LIKE": "rhel centos fedora"}, "fedora"),
                 "tumbleweed": ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, "suse"),
                 "arch": ({"ID": "arch"}, "arch"),
                 "manjaro": ({"ID": "manjaro", "ID_LIKE": "arch"}, "arch"),
                 "nixos": ({"ID": "nixos"}, None)}
        for name, (info, family) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(agent_mod.distro_family(info), family)

    def test_prompt_names_the_right_package_manager(self):
        for family, word in [("debian", "apt"), ("fedora", "dnf"), ("suse", "zypper"),
                             ("arch", "pacman"), (None, "check which")]:
            with self.subTest(family=family), \
                    mock.patch.object(agent_mod, "distro_family", return_value=family):
                self.assertIn(word, agent_mod.system_prompt(False))

    def test_rpm_and_pacman_queries(self):
        def ask(c):
            with mock.patch.object(safety, "trusted_executable", side_effect=lambda p: "/usr/bin/" + p):
                return safety.read_only_reason(c, cwd=self.dir)
        # A file of our own: system files such as /usr/bin/ls have extra hard links on some
        # systems (e.g. GitHub's Ubuntu runners), which rightly makes the check ask.
        tool = self.dir / "tool"
        tool.write_text("x")
        for c in ["rpm -qa", "rpm -qi bash", f"rpm -qf {tool}", "rpm -q --whatprovides sh",
                  "pacman -Q", "pacman -Qi bash", "pacman -Qdt", f"pacman -Qo {tool}"]:
            with self.subTest(c=c):
                self.assertIsNone(ask(c), c)
        for c in ["rpm -i x.rpm", "rpm -Uvh x.rpm", "rpm -e bash", "rpm --import key",
                  "rpm -qa --pipe sh", "rpm -q --root /mnt bash", "rpm -q --dbpath /x bash",
                  "pacman -S vim", "pacman -Syu", "pacman -R vim", "pacman -U x.pkg",
                  "pacman -Q --dbpath /x", "pacman -Q --root /x", "pacman -Fy"]:
            with self.subTest(c=c):
                self.assertIsNotNone(ask(c), c)


class MicrophoneHelp(unittest.TestCase):
    def dump(self, active):
        return json.dumps([{"id": 55, "type": "PipeWire:Interface:Device", "info": {
            "props": {"device.api": "bluez5", "device.description": "Test Headset"},
            "params": {"EnumProfile": [{"index": 3, "name": "headset-head-unit", "available": "yes"},
                                       {"index": 5, "name": "a2dp-sink", "available": "yes"}],
                       "Profile": [{"index": 9, "name": active}]}}}])

    def test_bluetooth_headset_in_playback_mode_is_explained(self):
        with mock.patch.object(voice.subprocess, "run",
                               return_value=mock.Mock(stdout=self.dump("a2dp-sink"))):
            msg = voice.microphone_help()
        self.assertIn("Test Headset", msg)
        self.assertIn("wpctl set-profile 55 3", msg)

    def test_headset_mode_or_no_tools_gives_general_help(self):
        with mock.patch.object(voice.subprocess, "run",
                               return_value=mock.Mock(stdout=self.dump("headset-head-unit"))):
            self.assertIn("No microphone found", voice.microphone_help())
        with mock.patch.object(voice.subprocess, "run", side_effect=OSError):
            self.assertIn("No microphone found", voice.microphone_help())

    def test_install_hints_follow_the_distribution(self):
        for family, cmd in [("debian", "apt install ffmpeg"), ("fedora", "dnf install ffmpeg-free"),
                            ("suse", "zypper install ffmpeg"), ("arch", "pacman -S ffmpeg"),
                            (None, "your package manager")]:
            with self.subTest(family=family), \
                    mock.patch.object(agent_mod, "distro_family", return_value=family):
                self.assertIn(cmd, voice.install_hint("ffmpeg"))


class FixedWebKey(TmpCase):
    def test_key_is_made_once_private_and_reused(self):
        from assistant import web
        path = self.dir / "state" / "web_key"
        k1 = web.web_key(path=path)
        self.assertGreaterEqual(len(k1), 32)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(path.parent).st_mode & 0o077, 0)
        self.assertEqual(web.web_key(path=path), k1)               # same key next launch
        k2 = web.web_key(new=True, path=path)                      # --new-key
        self.assertNotEqual(k2, k1)
        self.assertEqual(web.web_key(path=path), k2)

    def test_unsafe_key_files_are_replaced(self):
        from assistant import web
        path = self.dir / "web_key"
        path.write_text("x" * 40 + "\n")
        os.chmod(path, 0o644)                                       # readable by others
        self.assertNotEqual(web.web_key(path=path), "x" * 40)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        target = self.dir / "elsewhere"
        target.write_text("y" * 40)
        os.chmod(target, 0o600)
        path.unlink()
        path.symlink_to(target)                                     # a planted link
        self.assertNotEqual(web.web_key(path=path), "y" * 40)
        self.assertFalse(path.is_symlink())
        self.assertEqual(target.read_text(), "y" * 40)             # link target untouched

    def test_assistant_cannot_read_the_key(self):
        key = os.path.expanduser("~/.local/state/linux-assistant/web_key")
        self.assertTrue(safety.secret_path(key))
        self.assertIsNotNone(safety.read_only_reason(f"cat {key}"))

    def test_only_this_computer_is_served(self):
        from assistant import web
        with mock.patch.object(web, "list_models", return_value=FAKE_MODELS):
            from assistant.history import ChatStore
            app = web.create_app("claude", 8765, "k" * 40, store=ChatStore(self.dir / "chats"),
                                 local_only=True)
            other = TestClient(app, base_url="http://127.0.0.1:8765", client=("192.168.1.50", 5000))
            self.assertEqual(other.get("/").status_code, 403)
            self.assertEqual(other.get("/ping", headers={"x-la-token": "k" * 40}).status_code, 403)
            local = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5000))
            self.assertEqual(local.get("/").status_code, 200)
            with self.assertRaises(Exception):
                with other.websocket_connect(f"ws://127.0.0.1:8765/ws?t={'k' * 40}",
                                             headers={"origin": "http://127.0.0.1:8765"}) as ws:
                    ws.receive_json()
            with local.websocket_connect(f"ws://127.0.0.1:8765/ws?t={'k' * 40}",
                                         headers={"origin": "http://127.0.0.1:8765"}) as ws:
                self.assertTrue(ws.receive_json())


class BrowserPairing(TmpCase):
    def app(self):
        from assistant import web
        from assistant.history import ChatStore
        return web.create_app("claude", 8765, "k" * 40, store=ChatStore(self.dir / "chats"),
                              local_only=True)

    def post(self, client, code, origin="http://127.0.0.1:8765"):
        return client.post("/pair", json={"code": code}, headers={"origin": origin})

    def test_code_gives_the_key_once(self):
        app = self.app()
        c = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5000))
        code = app.state.new_pairing_code()
        r = self.post(c, code)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["key"], "k" * 40)
        self.assertEqual(self.post(c, code).status_code, 403)          # single use
        self.assertEqual(self.post(c, "made-up").status_code, 403)

    def test_code_expires(self):
        from assistant import web
        app = self.app()
        c = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5000))
        with mock.patch.object(web, "PAIR_SECONDS", -1):
            code = app.state.new_pairing_code()
        self.assertEqual(self.post(c, code).status_code, 403)

    def test_other_sites_and_computers_cannot_pair(self):
        app = self.app()
        local = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5000))
        code = app.state.new_pairing_code()
        self.assertEqual(self.post(local, code, origin="https://evil.example").status_code, 403)
        self.assertEqual(self.post(local, code).status_code, 403)       # burned by the bad try
        code = app.state.new_pairing_code()
        far = TestClient(app, base_url="http://127.0.0.1:8765", client=("10.0.0.9", 5000))
        self.assertEqual(self.post(far, code).status_code, 403)
        rebound = TestClient(app, base_url="http://evil.example:8765", client=("127.0.0.1", 5000))
        self.assertEqual(self.post(rebound, code).status_code, 403)

    def test_browser_gets_a_pairing_code_not_the_key_and_no_secrets(self):
        from assistant import web
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "ANTHROPIC_API_KEY": "sk-ant-fake-123"}), \
                mock.patch("shutil.which", return_value="/usr/bin/xdg-open"), \
                mock.patch("subprocess.Popen") as popen:
            self.assertTrue(web.open_browser("http://127.0.0.1:8765/#pair=abc"))
        argv, env = popen.call_args[0][0], popen.call_args[1]["env"]
        self.assertEqual(argv, ["/usr/bin/xdg-open", "http://127.0.0.1:8765/#pair=abc"])
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(web.open_browser("http://127.0.0.1:8765/"))   # no desktop


FAKE_SUDO = r"""#!/bin/bash
# Stand-in for sudo: password "right-pw"; remembers authentication per parent process, like the
# real one without a terminal. Never touches real root.
dir="$FAKE_SUDO_DIR"; stamp="$dir/ts-$PPID"
if [ "$1" = "-k" ]; then rm -f "$stamp"; echo "k $PPID" >> "$dir/log"; exit 0; fi
if [ "$1" = "-n" ]; then shift; [ -e "$stamp" ] || { echo "sudo: a password is required" >&2; exit 1; }; exec "$@"; fi
if [ "$1" = "-S" ]; then
  IFS= read -r pw || pw=""
  [ "$pw" = "right-pw" ] || exit 1
  touch "$stamp"; echo "v $PPID" >> "$dir/log"; exit 0
fi
[ -e "$stamp" ] || { echo "sudo: a terminal is required to read the password" >&2; exit 1; }
echo "ran as root: $*" >> "$dir/log"
exec "$@"
"""


class PasswordSudo(TmpCase):
    def setUp(self):
        super().setUp()
        self.fake = self.dir / "fakebin"
        self.fake.mkdir()
        (self.fake / "sudo").write_text(FAKE_SUDO)
        os.chmod(self.fake / "sudo", 0o755)
        real_env = tools.minimal_env

        def env(*a, **k):
            e = real_env(*a, **k)
            e["PATH"] = f"{self.fake}:{e['PATH']}"
            e["FAKE_SUDO_DIR"] = str(self.fake)
            return e
        p = mock.patch.object(tools, "minimal_env", env)
        p.start()
        self.addCleanup(p.stop)
        self.answer = True
        self.typed = []
        self.ex.hooks.password = lambda command, warning: (self.typed.append((command, warning))
                                                           or self.pw)
        self.pw = "right-pw"

    def log(self):
        f = self.fake / "log"
        return f.read_text() if f.exists() else ""

    def test_off_by_default_never_asks_for_a_password(self):
        out, err = self.run_cmd("sudo echo hi")
        self.assertEqual(self.typed, [])
        self.assertIn("password is required", out)
        self.assertNotIn("ran as root", self.log())

    def test_right_password_runs_and_access_is_revoked_after(self):
        self.ex.sudo_enabled = True
        out, err = self.run_cmd("sudo echo installed && sudo echo restarted")
        self.assertFalse(err, out)
        self.assertIn("installed", out)
        self.assertIn("restarted", out)
        self.assertIn("password sudo", self.typed[0][1].lower())
        self.assertIn("YOU ARE TAKING THE RISK", self.typed[0][1])
        log = self.log()
        self.assertEqual(log.count("ran as root"), 2)
        v, k = [l.split()[1] for l in log.splitlines() if l[0] in "vk"]
        self.assertEqual(v, k)                                   # revoked for the same process
        self.assertEqual(list(self.fake.glob("ts-*")), [])       # nothing left unlocked
        out, err = self.run_cmd("sudo echo again")               # next command: asked again
        self.assertEqual(len(self.typed), 2)

    def test_wrong_password_runs_nothing(self):
        self.ex.sudo_enabled = True
        self.pw = "wrong"
        out, err = self.run_cmd("sudo echo should-not-run; echo nor-this")
        self.assertTrue(err)
        self.assertIn("did not accept the password", out)
        self.assertNotIn("nor-this", out)
        self.assertNotIn("ran as root", self.log())

    def test_cancel_or_decline_runs_nothing(self):
        self.ex.sudo_enabled = True
        self.pw = None
        out, err = self.run_cmd("sudo echo x")
        self.assertIn("did not enter the sudo password", out)
        self.answer = False
        self.pw = "right-pw"
        self.typed.clear()
        out, err = self.run_cmd("sudo echo x")
        self.assertEqual(self.typed, [])                         # declined before any password
        self.assertNotIn("ran as root", self.log())

    def test_command_cannot_read_the_password(self):
        self.ex.sudo_enabled = True
        out, err = self.run_cmd("sudo true; ls /proc/$$/fd; for f in /proc/$$/fd/*; do "
                                "cat $f 2>/dev/null </dev/null & sleep 0.1; kill $! 2>/dev/null; done; "
                                "cat /proc/$$/environ | tr '\\0' '\\n'")
        self.assertNotIn("right-pw", out)
        listed = out.split("stdout:\n", 1)[1].split()
        fds = [t for t in listed[:6] if t.isdigit()]
        self.assertTrue(fds and set(fds) <= {"0", "1", "2", "255"}, listed[:6])

    def test_password_never_reaches_model_logs_or_events(self):
        self.ex.sudo_enabled = True
        events = []
        self.ex.hooks.event = lambda kind, payload: events.append(json.dumps(payload))
        out, err = self.run_cmd("sudo printf 'right-%s\\n' pw")   # output that equals it
        self.assertNotIn("right-pw", out)
        self.assertIn("[password removed]", out)
        self.assertFalse(any("right-pw" in e for e in events))
        self.assertNotIn("right-pw", tools.AUDIT_LOG.read_text())

    def test_read_only_commands_never_trigger_a_password(self):
        self.ex.sudo_enabled = True
        self.run_cmd("ls")
        self.assertEqual(self.typed, [])

    def test_model_is_told(self):
        self.assertIn("pkexec", agent_mod.system_prompt(False, sudo=False))
        on = agent_mod.system_prompt(False, sudo=True)
        self.assertIn("turned on password sudo", on)
        self.assertIn("Never ask for the password in chat", on)


class TerminalSudo(unittest.TestCase):
    def run_in_pty(self, script, keys, trigger):
        # Same harness as TerminalApprovals, waiting for a different prompt.
        import fcntl
        import pty
        import select
        import subprocess
        import sys
        import termios
        master, slave = pty.openpty()

        def make_controlling_terminal():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        proc = subprocess.Popen([sys.executable, "-c", script], stdin=slave, stdout=slave,
                                stderr=slave, cwd=str(ROOT), preexec_fn=make_controlling_terminal,
                                close_fds=True)
        os.close(slave)
        out, sent, end = b"", False, time.time() + 15
        while time.time() < end:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if not sent and trigger in out:
                time.sleep(0.2)          # let the prompt switch echo off first
                os.write(master, keys)
                sent = True
            if proc.poll() is not None and not select.select([master], [], [], 0.1)[0]:
                break
        proc.wait(10)
        os.close(master)
        return out

    def test_password_is_read_without_echo(self):
        out = self.run_in_pty("from assistant import cli\n"
                              "pw = cli.sudo_password('sudo apt-get install -y vlc', 'RISK NOTE')\n"
                              "print('LEN', len(pw or ''))", b"s3cret-pw\r", b"sudo password")
        self.assertIn(b"LEN 9", out, out)
        self.assertNotIn(b"s3cret-pw", out)                 # never shown on screen
        self.assertIn(b"RISK NOTE", out)
        self.assertIn(b"sudo apt-get install -y vlc", out)

    def test_empty_password_cancels(self):
        out = self.run_in_pty("from assistant import cli\n"
                              "print('GOT', cli.sudo_password('sudo true', 'w'))", b"\r",
                              b"sudo password")
        self.assertIn(b"GOT None", out, out)
        self.assertIn(b"Cancelled", out)

    def test_turning_on_needs_the_exact_acceptance(self):
        import contextlib
        import io
        from assistant import cli
        ex = tools.Executor(tools.Hooks(approve=lambda *a: False))
        for typed, on in [("yes", False), ("", False), (None, False), ("I accept the risk", True)]:
            ex.sudo_enabled = False
            buf = io.StringIO()
            with mock.patch.object(cli, "tty_input", return_value=typed), \
                    contextlib.redirect_stdout(buf):
                cli.toggle_sudo(ex)
            with self.subTest(typed=typed):
                self.assertEqual(ex.sudo_enabled, on)
                self.assertIn("YOU ARE TAKING THE RISK", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.toggle_sudo(ex)                              # second /sudo turns it off
        self.assertFalse(ex.sudo_enabled)
        self.assertIn("off", buf.getvalue())


class WebSudo(TmpCase):
    def connect(self):
        from assistant import web
        from assistant.history import ChatStore
        p = mock.patch.object(web, "list_models", return_value=FAKE_MODELS)
        p.start()
        self.addCleanup(p.stop)
        self.app = web.create_app("claude", 8765, "tok", store=ChatStore(self.dir / "chats"))
        client = TestClient(self.app, base_url="http://127.0.0.1:8765")
        cm = client.websocket_connect("ws://127.0.0.1:8765/ws?t=tok",
                                      headers={"origin": "http://127.0.0.1:8765"})
        ws = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return ws

    def status(self, ws):
        while (m := ws.receive_json())["type"] != "status":
            pass
        return m

    def test_turning_on_needs_acceptance_and_off_always_works(self):
        ws = self.connect()
        first = self.status(ws)
        self.assertFalse(first["sudo"])
        self.assertIn("YOU ARE TAKING THE RISK", first["sudo_note"])
        ws.send_json({"type": "sudo", "on": True})                       # no acceptance
        self.assertFalse(self.status(ws)["sudo"])
        ws.send_json({"type": "sudo", "on": True, "accepted": "ok"})
        self.assertFalse(self.status(ws)["sudo"])
        ws.send_json({"type": "sudo", "on": True, "accepted": "I accept the risk"})
        self.assertTrue(self.status(ws)["sudo"])
        ws.send_json({"type": "sudo", "on": False})
        self.assertFalse(self.status(ws)["sudo"])
        log = tools.AUDIT_LOG.read_text()
        self.assertIn('"sudo_mode"', log)

    def test_password_answer_reaches_only_the_waiting_command(self):
        from assistant import web
        sent = []
        bridge = web.Bridge.__new__(web.Bridge)
        bridge.ids, bridge.pending, bridge.closed = itertools.count(1), {}, False
        bridge.send = lambda msg: sent.append(msg)
        t = threading.Thread(target=lambda: sent.append(("got", bridge.ask_password("sudo x", "W"))))
        t.start()
        for _ in range(50):
            if sent:
                break
            time.sleep(0.02)
        req = sent[0]
        self.assertEqual((req["type"], req["command"], req["warning"]), ("password_req", "sudo x", "W"))
        bridge.answer(req["id"], "pw-123")
        t.join(5)
        self.assertEqual(sent[-1], ("got", "pw-123"))
        bridge.answer(req["id"], "late")                                 # nothing waiting: ignored
        t2 = threading.Thread(target=lambda: sent.append(("got", bridge.ask_password("sudo y", "W"))))
        t2.start()
        for _ in range(50):
            if len(sent) > 2:
                break
            time.sleep(0.02)
        bridge.answer(sent[2]["id"], None)                               # Cancel
        t2.join(5)
        self.assertEqual(sent[-1], ("got", None))


class SudoNoticeToModel(TmpCase):
    def test_model_is_told_when_sudo_changes_and_only_then(self):
        seen = []

        class B:
            spec, notice = "ollama:stand-in", None
            def label(self): return "stand-in"
            def step(self, system, history):
                seen.append((system, history[-1]["text"]))
                return "ok", [], None
        a = agent_mod.Agent.__new__(agent_mod.Agent)
        a.hooks, a.voice, a.history, a.cloud_ok = tools.Hooks(approve=lambda *x: True), False, [], 0
        a.executor, a.backend, a.sudo_told = tools.Executor(a.hooks), B(), False
        a.is_cloud = lambda: False
        a.ask("hello")
        self.assertNotIn("Note from the app", seen[-1][1])
        a.executor.sudo_enabled = True
        a.ask("now try it")
        self.assertIn("password sudo is now ON", seen[-1][1])
        self.assertIn("YOU CAN", seen[-1][0])
        a.ask("again")
        self.assertNotIn("Note from the app", seen[-1][1])           # told once only
        a.executor.sudo_enabled = False
        a.ask("off now")
        self.assertIn("password sudo is now OFF", seen[-1][1])
        self.assertIn("pkexec", seen[-1][0])


class PersonalDataToCloud(TmpCase):
    SSN = "078-05-1120"

    def make(self, spec="claude:fake", steps=None):
        self.asked, self.seen = [], []
        test = self

        class B:
            notice = None
            def __init__(self): self.spec, self.queue = spec, list(steps or [])
            def label(self): return self.spec
            def step(self, system, history):
                test.seen.append(json.dumps(history))
                return self.queue.pop(0) if self.queue else ("done", [], None)
        hooks = tools.Hooks(approve=lambda *a: True,
                            privacy=lambda f: self.asked.append(f) or self.allow)
        a = agent_mod.Agent("ollama:stand-in", hooks)
        a.backend = B()
        a._sync_cloud()
        self.allow = False
        return a

    def test_detector(self):
        from assistant import privacy
        for text in [f"my ssn is {self.SSN}", "SSN: 078051120", "card 4111 1111 1111 1111",
                     "IBAN DE89 3704 0044 0532 0130 00", "Passport No: X12345678", "DOB: 04/12/1985",
                     "x" * 900, "My passport number is X12345678", "my SSN was 078-05-1120",
                     "account number = 1234567890", "my date of birth is 04/12/1985"]:
            with self.subTest(text=text[:30]):
                self.assertTrue(privacy.scan_text(text))
        for text in ["Filesystem 916G 474G 396G 55% /", "2026-12-12T22:56:10", "call 555-123-4567",
                     "Python 3.12.3", "pid 649950 rss 7303080", "uuid 123e4567-e89b-12d3-a456-426614174000",
                     "4111 1111 1111 1112", "000-12-3456", "The passport is valid",
                     "my account is ready", "the passport office is open 9-5"]:
            with self.subTest(text=text):
                self.assertEqual(privacy.scan_text(text), [])
        found = privacy.scan_text(f"ssn {self.SSN}")
        self.assertNotIn("078", json.dumps(found))               # the warning is masked
        self.assertTrue(privacy.scan_call("run_command", {"command": "tesseract scan.png -"}))
        self.assertTrue(privacy.scan_call("read_file", {"path": "~/Documents/passport_scan.txt"}))
        self.assertEqual(privacy.scan_call("read_file", {"path": "~/notes/todo.txt"}), [])

    def test_message_with_ssn_is_stopped_and_never_sent(self):
        a = self.make()
        reply = a.ask(f"fill in the form, my SSN is {self.SSN}")
        self.assertEqual(self.seen, [])                          # the cloud model got nothing
        self.assertIn("Not sent", reply)
        self.assertEqual(self.asked[0][0]["where"], "your message")
        self.assertFalse(any(self.SSN in json.dumps(e) for e in a.history))
        self.assertIn("sensitive_withheld", tools.AUDIT_LOG.read_text())
        self.assertNotIn(self.SSN, tools.AUDIT_LOG.read_text())

    def test_sent_when_the_user_confirms(self):
        a = self.make()
        self.allow = True
        a.ask(f"my SSN is {self.SSN}, remember it")
        self.assertIn(self.SSN, self.seen[0])
        self.assertIn("sensitive_sent", tools.AUDIT_LOG.read_text())
        a.ask("thanks")                                          # already decided: not asked again
        self.assertEqual(len(self.asked), 1)

    def test_tool_output_with_personal_data_is_withheld(self):
        doc = self.dir / "form.txt"
        doc.write_text(f"Name: Pat\nSocial Security Number: {self.SSN}\n")
        a = self.make(steps=[("", [("c1", "read_file", {"path": str(doc)})], None)])
        a.ask(f"what is in {doc}?")
        self.assertEqual(len(self.asked), 1)
        self.assertIn("read_file", self.asked[0][0]["where"])
        self.assertNotIn(self.SSN, self.seen[-1])
        self.assertIn("Withheld by the app", self.seen[-1])

    def test_local_models_are_not_interrupted(self):
        a = self.make(spec="ollama:stand-in")
        a.ask(f"my SSN is {self.SSN}")
        self.assertEqual(self.asked, [])
        self.assertIn(self.SSN, self.seen[0])                    # stays on this machine

    def test_switching_from_local_to_cloud_checks_the_earlier_chat(self):
        a = self.make(spec="ollama:stand-in")
        a.ask(f"note: SSN {self.SSN}")
        a.backend.spec = "claude:fake"
        a._sync_cloud()
        a.allow_cloud()
        a.ask("now summarize")
        self.assertEqual(len(self.asked), 1)
        self.assertNotIn(self.SSN, self.seen[-1])

    def test_terminal_needs_the_word_send(self):
        import contextlib
        import io
        from assistant import cli
        f = [{"kind": "Social Security number", "masked": "•••••1120", "where": "your message"}]
        for typed, ok in [("send", True), ("yes", False), ("", False), (None, False)]:
            buf = io.StringIO()
            with mock.patch.object(cli, "tty_input", return_value=typed), contextlib.redirect_stdout(buf):
                self.assertEqual(cli.privacy_check(f), ok)
            self.assertIn("STOPPED", buf.getvalue())
            self.assertIn("•••••1120", buf.getvalue())


# --- Pictures, chat organisation, retention ------------------------------------------------------

import base64 as _b64

PNG = {"media_type": "image/png", "data": _b64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 64).decode()}
THUMB = "data:image/jpeg;base64," + _b64.b64encode(b"\xff\xd8\xff" + b"\0" * 32).decode()


class Pictures(Base):
    def test_only_real_pictures_are_accepted(self):
        from assistant import images
        self.assertEqual(images.check(PNG)["media_type"], "image/png")
        bad = [{"media_type": "image/png", "data": _b64.b64encode(b"GIF89a....").decode()},   # wrong type
               {"media_type": "image/svg+xml", "data": PNG["data"]},                          # not allowed
               {"media_type": "image/png", "data": "not base64!"},
               {"media_type": "image/png", "data": "A" * (images.MAX_BYTES * 2)},
               "x", None]
        for b in bad:
            with self.subTest(b=str(b)[:40]), self.assertRaises(images.BadImage):
                images.check(b)
        for t in ["javascript:alert(1)", "data:image/svg+xml;base64,AAAA", "x" * 100]:
            with self.assertRaises(images.BadImage):
                images.check_thumb(t)

    def test_picture_reaches_a_model_that_can_see(self):
        self.hooks.privacy = lambda f: True
        s = self.session()                          # stands in for Claude
        s.ask("what is this?", [PNG], [THUMB])
        sent = s.agent.backend.seen[-1]
        self.assertEqual(sent["images"][0]["media_type"], "image/png")
        self.assertEqual(s.chat["transcript"][0]["images"], [THUMB])
        again = self.store.load(s.chat["id"])       # saved and valid on disk
        self.assertEqual(again["transcript"][0]["images"], [THUMB])

    def test_model_without_vision_refuses_clearly(self):
        s = self.session("ollama:qwen3-coder:30b")
        s.agent.backend.supports_images = lambda: False
        with self.assertRaises(agent_mod.ImagesUnsupported) as e:
            s.ask("what is this?", [PNG], [THUMB])
        self.assertIn("can't look at pictures", str(e.exception))
        self.assertEqual(s.agent.history, [])

    def test_cloud_asks_before_sending_a_picture(self):
        asked = []
        self.hooks.privacy = lambda f: asked.append(f) or False
        s = self.session()
        reply = s.ask("read this card", [PNG], [THUMB])
        self.assertIn("Not sent", reply)
        self.assertIn("picture", asked[0][0]["kind"])
        self.assertIsNone(s.agent.backend.seen)     # the model got nothing

    def test_api_formats_and_only_recent_pictures_resent(self):
        h = []
        for i in range(5):
            h += [{"role": "user", "text": f"pic {i}", "images": [PNG]}, {"role": "assistant", "text": "ok"}]
        claude = agent_mod.ClaudeBackend.to_api(h)
        with_img = [m for m in claude if m["role"] == "user" and isinstance(m["content"], list)
                    and any(b.get("type") == "image" for b in m["content"])]
        self.assertEqual(len(with_img), 3)
        self.assertEqual(with_img[0]["content"][0]["source"],
                         {"type": "base64", "media_type": "image/png", "data": PNG["data"]})
        self.assertIn("not sent again", claude[0]["content"])
        ollama = agent_mod.OllamaBackend.to_api(h)
        self.assertEqual(sum("images" in m for m in ollama), 3)
        self.assertEqual(ollama[-2]["images"], [PNG["data"]])

    def test_saved_history_with_bad_picture_is_rejected(self):
        with self.assertRaises(ValueError):
            agent_mod.check_history([{"role": "user", "text": "x", "images": [{"media_type": "image/png", "data": "AAAA"}]}])


class ChatOrganisation(Base):
    def make(self, title, days_ago=0, pinned=False):
        s = self.session()
        s.ask(title)
        if days_ago or pinned:
            path = self.store.root / f"{s.chat['id']}.json"
            chat = json.loads(path.read_text())
            when = (datetime.datetime.now() - datetime.timedelta(days=days_ago)).isoformat(timespec="seconds")
            chat.update(updated=when, pinned=pinned)
            path.write_text(json.dumps(chat))
        return s.chat["id"]

    def test_search_finds_words_in_titles_and_messages(self):
        a = self.make("install vlc player")
        self.make("check disk space")
        hits = self.store.search("answer VLC")      # "answer #1" is in the reply, VLC in the title
        self.assertEqual([h["id"] for h in hits], [a])
        self.assertEqual(self.store.search("nothing like this"), [])
        self.assertEqual(self.store.search("   "), [])

    def test_list_is_cached_but_sees_changes(self):
        self.make("one")
        self.assertEqual(len(self.store.list()), 1)
        with mock.patch.object(json, "loads", side_effect=AssertionError("re-read")):
            self.assertEqual(len(self.store.list()), 1)      # unchanged files are not read again
        b = self.make("two")
        self.assertEqual(len(self.store.list()), 2)
        self.store.delete(b)
        self.assertEqual(len(self.store.list()), 1)

    def test_rename_and_pin_keep_the_position_and_the_open_chat_saving(self):
        s = self.session()
        s.ask("first")
        before = self.store.list()[0]["updated"]
        s.update_meta(s.chat["id"], title="  My   chat ", pinned=True)
        item = self.store.list()[0]
        self.assertEqual((item["title"], item["pinned"], item["updated"]), ("My chat", True, before))
        s.ask("second")                              # no "changed in another window" copy
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(self.notices, [])
        with self.assertRaises(ValueError):
            s.update_meta(s.chat["id"], title="   ")

    def test_retention_keeps_pinned_and_open_chats(self):
        old = self.make("old", days_ago=100)
        pinned = self.make("old but pinned", days_ago=400, pinned=True)
        recent = self.make("recent", days_ago=10)
        self.assertEqual(self.store.prune(0), 0)                      # "never"
        self.assertEqual(self.store.prune(90), 1)
        ids = {c["id"] for c in self.store.list()}
        self.assertEqual(ids, {pinned, recent})
        self.assertNotIn(old, ids)
        self.assertEqual(self.store.prune(5, keep=recent), 0)

    def test_settings_are_kept_together(self):
        history.save_setting("retention_days", 90)
        history.remember_model("ollama:qwen3-coder:30b")
        self.assertEqual(history.retention_days(), 90)
        self.assertEqual(history.default_model(), "ollama:qwen3-coder:30b")
        history.save_setting("retention_days", 7)                    # not an offered choice
        self.assertEqual(history.retention_days(), 0)

    def test_web_messages(self):
        from assistant import web
        self.make("install vlc player")
        with mock.patch.object(web, "list_models", return_value=FAKE_MODELS):
            app = web.create_app("claude", 8765, "tok", store=self.store)
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        with client.websocket_connect("ws://127.0.0.1:8765/ws?t=tok",
                                      headers={"origin": "http://127.0.0.1:8765"}) as ws:
            def until(kind):
                while (m := ws.receive_json())["type"] != kind:
                    pass
                return m
            st = until("status")
            self.assertEqual((st["retention_days"], st["pictures"]), (0, True))
            ws.send_json({"type": "search_chats", "q": "vlc"})
            self.assertEqual(len(until("search_results")["items"]), 1)
            cid = self.store.list()[0]["id"]
            ws.send_json({"type": "pin_chat", "id": cid, "pinned": True})
            self.assertTrue(until("chats")["items"][0]["pinned"])
            ws.send_json({"type": "rename_chat", "id": cid, "title": "VLC"})
            self.assertEqual(until("chats")["items"][0]["title"], "VLC")
            ws.send_json({"type": "retention", "days": 13})           # not offered: ignored
            until("chats")
            self.assertEqual(until("status")["retention_days"], 0)
            ws.send_json({"type": "retention", "days": 30})
            until("chats")
            self.assertEqual(until("status")["retention_days"], 30)
            ws.send_json({"type": "ask", "text": "", "images": [PNG] * 5})
            self.assertIn("at most", until("error")["text"])
