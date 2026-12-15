"""Guided setup, cloud providers and the OpenAI-compatible back end.

Everything here uses fake keys (built at runtime), a temporary .env and fake HTTP servers
(httpx.MockTransport): no network, no real credentials, nothing installed."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from assistant import agent as agent_mod
from assistant import providers, setup
from assistant.tools import Hooks

ROOT = Path(__file__).resolve().parent.parent


def fake_key(prefix="sk-"):
    return prefix + "FAKE0" * 8


def mock_client(handler):
    """A replacement for providers.client / setup.ollama_http that talks to `handler`."""
    def make(*args, **kwargs):
        base = args[0] if args and isinstance(args[0], str) else kwargs.get("base_url", "http://fake")
        return httpx.Client(base_url=base, transport=httpx.MockTransport(handler))
    return make


class TmpEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.env = str(root / ".env")
        clean = {k: v for k, v in os.environ.items()
                 if k not in {p.key_env for p in providers.PROVIDERS.values()}
                 and k not in {p.model_env for p in providers.PROVIDERS.values()}
                 and k != "LA_OLLAMA_MODEL"}
        for p in [mock.patch.dict(os.environ, clean, clear=True),
                  mock.patch.object(agent_mod, "ENV_FILE", self.env),
                  mock.patch.object(providers, "ENV_FILE", self.env),
                  mock.patch("assistant.history.SETTINGS", root / "settings.json"),
                  mock.patch("assistant.history.STATE_DIR", root),
                  mock.patch("assistant.tools.AUDIT_LOG", root / "audit.log")]:
            p.start()
            self.addCleanup(p.stop)


class EnvFile(TmpEnv):
    def test_keeps_other_lines_and_is_private(self):
        Path(self.env).write_text("# my notes\nANTHROPIC_API_KEY=old\nOTHER=1\nexport OPENAI_API_KEY=x\n")
        os.chmod(self.env, 0o644)
        providers.write_env({"ANTHROPIC_API_KEY": "new", "LA_OPENAI_MODEL": "m1"}, self.env)
        text = Path(self.env).read_text()
        self.assertIn("# my notes\n", text)
        self.assertIn("ANTHROPIC_API_KEY=new\n", text)
        self.assertIn("OTHER=1\n", text)
        self.assertIn("export OPENAI_API_KEY=x\n", text)
        self.assertIn("LA_OPENAI_MODEL=m1\n", text)
        self.assertNotIn("old", text)
        self.assertEqual(stat.S_IMODE(os.stat(self.env).st_mode), 0o600)
        self.assertEqual(providers.read_env(self.env)["OPENAI_API_KEY"], "x")

    def test_new_file_is_private_and_rejects_line_breaks(self):
        providers.write_env({"OPENAI_API_KEY": "abc"}, self.env)
        self.assertEqual(stat.S_IMODE(os.stat(self.env).st_mode), 0o600)
        for bad in [{"OPENAI_API_KEY": "a\nEVIL=1"}, {"BAD KEY": "x"}, {"X": "a\rb"}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                providers.write_env(bad, self.env)
        self.assertNotIn("EVIL", Path(self.env).read_text())

    def test_environment_wins_over_file(self):
        p = providers.PROVIDERS["openai"]
        providers.write_env({"OPENAI_API_KEY": "from-file", "LA_OPENAI_MODEL": "m"}, self.env)
        self.assertEqual(providers.get_key(p, self.env), "from-file")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "from-shell"}):
            self.assertEqual(providers.get_key(p, self.env), "from-shell")
        self.assertEqual([x.name for x in providers.configured(self.env)], ["openai"])


class KeyChecks(TmpEnv):
    def test_ok_lists_usable_models_newest_first(self):
        seen = []

        def handler(req):
            seen.append((req.url.path, req.headers.get("authorization")))
            return httpx.Response(200, json={"data": [
                {"id": "gpt-old", "created": 1}, {"id": "gpt-new", "created": 9},
                {"id": "text-embedding-3", "created": 10}, {"id": "whisper-1", "created": 5},
                {"id": "gpt-4o-mini-tts", "created": 8}, {"id": "dall-e-3", "created": 7}]})
        with mock.patch.object(providers, "client", mock_client(handler)):
            r = providers.check_key(providers.PROVIDERS["openai"], fake_key())
        self.assertEqual(r.status, "ok")
        self.assertEqual(r.models, ["gpt-new", "gpt-old"])
        self.assertEqual(seen, [("/v1/models", "Bearer " + fake_key())])

    def test_rejected_and_unreachable(self):
        p = providers.PROVIDERS["claude"]
        with mock.patch.object(providers, "client", mock_client(lambda r: httpx.Response(401))):
            r = providers.check_key(p, fake_key("sk-ant-"))
        self.assertEqual(r.status, "rejected")
        self.assertNotIn(fake_key("sk-ant-"), r.message)

        def down(req):
            raise httpx.ConnectError("no network")
        with mock.patch.object(providers, "client", mock_client(down)):
            self.assertEqual(providers.check_key(p, fake_key("sk-ant-")).status, "unknown")

    def test_anthropic_uses_its_own_header(self):
        got = {}

        def handler(req):
            got.update(req.headers)
            return httpx.Response(200, json={"data": [{"id": "claude-opus-5-5"}]})
        with mock.patch.object(providers, "client", mock_client(handler)):
            providers.check_key(providers.PROVIDERS["claude"], fake_key("sk-ant-"))
        self.assertEqual(got["x-api-key"], fake_key("sk-ant-"))
        self.assertNotIn("authorization", got)

    def test_openrouter_checks_the_key_endpoint_and_keeps_tool_models(self):
        paths = []

        def handler(req):
            paths.append(req.url.path)
            if req.url.path.endswith("/key"):
                return httpx.Response(200, json={"data": {}})
            return httpx.Response(200, json={"data": [
                {"id": "a/tools", "created": 2, "supported_parameters": ["tools"]},
                {"id": "b/notools", "created": 3, "supported_parameters": []}]})
        with mock.patch.object(providers, "client", mock_client(handler)):
            r = providers.check_key(providers.PROVIDERS["openrouter"], fake_key("sk-or-"))
        self.assertEqual(paths, ["/api/v1/key", "/api/v1/models"])
        self.assertEqual(r.models, ["a/tools"])

    def test_gemini_names(self):
        data = {"data": [{"id": "models/gemini-9-flash"}, {"id": "models/text-embedding-004"},
                         {"id": "models/imagen-3"}]}
        self.assertEqual(providers.chat_models(providers.PROVIDERS["gemini"], data), ["gemini-9-flash"])


def chat_reply(message, finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": finish}]})


class OpenAICompatible(TmpEnv):
    def setUp(self):
        super().setUp()
        providers.write_env({"OPENAI_API_KEY": fake_key(), "LA_OPENAI_MODEL": "gpt-test"}, self.env)
        self.requests = []
        self.replies = []

        def handler(req):
            self.requests.append(json.loads(req.content))
            self.headers = req.headers
            return self.replies.pop(0)
        p = mock.patch.object(providers, "client", mock_client(handler))
        p.start()
        self.addCleanup(p.stop)

    def test_short_name_uses_chosen_model(self):
        b = agent_mod.make_backend("openai")
        self.assertEqual(b.spec, "openai:gpt-test")
        self.assertIn("gpt-test", b.label())
        specs = [m["spec"] for m in agent_mod.list_models()]
        self.assertIn("openai:gpt-test", specs)
        self.assertNotIn("gemini:", " ".join(specs))   # not set up, so not offered

    def test_tool_call_round_trip(self):
        self.replies = [
            chat_reply({"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_PROVIDER1", "type": "function", "extra_content": {"sig": "keep-me"},
                 "function": {"name": "run_command", "arguments": json.dumps({"command": "df -h ~"})}}]},
                "tool_calls"),
            chat_reply({"role": "assistant", "content": "You have plenty of space."})]
        ran = []
        a = agent_mod.Agent("openai", Hooks(approve=lambda *x: True, privacy=lambda f: True))
        with mock.patch.object(a.executor, "run", lambda n, args: (ran.append(args), ("42G free", False))[1]):
            reply = a.ask("how much disk space?")
        self.assertEqual(reply, "You have plenty of space.")
        self.assertEqual(ran, [{"command": "df -h ~"}])
        self.assertEqual(self.headers["authorization"], "Bearer " + fake_key())
        second = self.requests[1]["messages"]
        self.assertEqual(second[0]["role"], "system")
        call = second[2]["tool_calls"][0]
        self.assertEqual(call["extra_content"], {"sig": "keep-me"})   # replayed as received
        self.assertTrue(call["id"].startswith("toolu_cloud_"))         # but with our id
        self.assertEqual(second[3], {"role": "tool", "tool_call_id": call["id"], "content": "42G free"})
        # The history stays valid for other models too.
        agent_mod.check_history(a.history)
        claude_view = agent_mod.ClaudeBackend.to_api(a.history)
        self.assertEqual(claude_view[1]["content"][0]["id"], call["id"])

    def test_pictures_and_other_models_turns(self):
        png = {"media_type": "image/png", "data": "iVBORw0KGgo="}
        hist = [{"role": "user", "text": "what is this?", "images": [png]},
                {"role": "assistant", "text": "", "model": "claude:x", "claude": [{"type": "text"}],
                 "tool_calls": [{"id": "toolu_1", "name": "read_file", "args": {"path": "/a"}}]},
                {"role": "tool_results", "results": [{"id": "toolu_1", "name": "read_file",
                                                      "content": "x", "is_error": False}]}]
        msgs = agent_mod.make_backend("openai").to_api(hist)
        self.assertEqual(msgs[0]["content"][1]["image_url"]["url"], "data:image/png;base64,iVBORw0KGgo=")
        self.assertEqual(msgs[1]["tool_calls"][0]["function"],
                         {"name": "read_file", "arguments": '{"path": "/a"}'})
        self.assertIsNone(msgs[1]["content"])

    def test_cloud_safety_applies(self):
        self.replies = [chat_reply({"role": "assistant", "content": "ok"})]
        asked = []
        a = agent_mod.Agent("openai", Hooks(approve=lambda *x: True,
                                            privacy=lambda f: asked.append(f) or False))
        self.assertTrue(a.is_cloud())
        self.assertEqual(a.executor.cloud, "OpenAI")
        out = a.ask("my SSN is 123-45-6789")
        self.assertTrue(asked)
        self.assertIn("Not sent", out)
        self.assertEqual(self.requests, [])     # nothing reached the provider

    def test_rejected_key_message(self):
        self.replies = [httpx.Response(401, json={"error": "bad key"})]
        a = agent_mod.Agent("openai", Hooks(approve=lambda *x: True, privacy=lambda f: True))
        with self.assertRaises(agent_mod.ProviderError) as cm:
            a.ask("hi")
        msg = agent_mod.explain_error(cm.exception, a.backend)
        self.assertIn("--setup", msg)
        self.assertNotIn(fake_key(), msg)

    def test_missing_key(self):
        Path(self.env).write_text("LA_GEMINI_MODEL=gemini-x\n")
        b = agent_mod.make_backend("gemini:gemini-x")
        with self.assertRaises(agent_mod.ProviderError) as cm:
            b.step("sys", [{"role": "user", "text": "hi"}])
        self.assertIn("GEMINI_API_KEY", str(cm.exception))

    def test_saved_raw_messages_are_checked(self):
        good = {"role": "assistant", "text": "", "model": "openai:m", "claude": None, "tool_calls": [],
                "openai": {"provider": "openai", "message": {"role": "assistant"}}}
        agent_mod.check_history([{"role": "user", "text": "x"}, good])
        with self.assertRaises(ValueError):
            agent_mod.check_history([{"role": "user", "text": "x"}, {**good, "openai": "junk"}])

    def test_local_shortcut_uses_setup_choice(self):
        providers.write_env({"LA_OLLAMA_MODEL": "gemma4:26b"}, self.env)
        self.assertEqual(agent_mod.normalize_spec("local"), "ollama:gemma4:26b")


class FakeOllama:
    """Just enough of Ollama's API for the setup wizard."""

    def __init__(self, installed=()):
        self.installed = list(installed)
        self.pulled = []

    def __call__(self, req):
        path = req.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.0-test"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n} for n in self.installed]})
        if path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools"]})
        if path == "/api/pull":
            name = json.loads(req.content)["model"]
            self.pulled.append(name)
            self.installed.append(name)
            lines = [{"status": "pulling manifest"},
                     {"status": "pulling abc", "digest": "abc", "total": 100, "completed": 50},
                     {"status": "pulling abc", "digest": "abc", "total": 100, "completed": 100},
                     {"status": "success"}]
            return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())
        return httpx.Response(404)


class Wizard(TmpEnv):
    def setUp(self):
        super().setUp()
        self.out = []
        self.answers = []
        self.secrets = []
        self.ollama = FakeOllama()
        self.cloud_status = 200
        for target, name, value in [
                (setup, "say", lambda *a, **k: self.out.append(" ".join(map(str, a)))),
                (setup, "ask", lambda prompt: (self.out.append(prompt), self.answers.pop(0))[1]),
                (setup, "secret", lambda prompt: self.secrets.pop(0)),
                (setup, "ollama_http", mock_client(self.ollama)),
                (setup, "memory_gb", lambda: 128.0),
                (setup, "gpu_info", lambda: ""),
                (setup, "models_dir_free_gb", lambda: 500.0),
                (providers, "client", mock_client(self.cloud))]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(setup.subprocess, "run", side_effect=AssertionError("ran a command"))
        p.start()
        self.addCleanup(p.stop)

    def cloud(self, req):
        if self.cloud_status != 200:
            return httpx.Response(self.cloud_status)
        return httpx.Response(200, json={"data": [{"id": "gpt-best", "created": 3},
                                                  {"id": "gpt-other", "created": 2}]})

    def transcript(self):
        return "\n".join(self.out)

    def test_full_setup(self):
        self.answers = ["",        # local: take the suggested model
                        "2",       # cloud: OpenAI
                        "",        # its suggested model
                        "1"]       # start new chats with the local model
        self.secrets = [fake_key()]
        self.assertEqual(setup.run(self.env), 0)
        self.assertEqual(self.ollama.pulled, ["gemma4:26b"])
        env = providers.read_env(self.env)
        self.assertEqual(env["OPENAI_API_KEY"], fake_key())
        self.assertEqual(env["LA_OPENAI_MODEL"], "gpt-best")
        self.assertEqual(env["LA_OLLAMA_MODEL"], "gemma4:26b")
        self.assertEqual(stat.S_IMODE(os.stat(self.env).st_mode), 0o600)
        from assistant import history
        self.assertEqual(history.load_settings()["model"], "ollama:gemma4:26b")
        self.assertTrue(history.load_settings()["setup_done"])
        self.assertNotIn("FAKE0", self.transcript())        # the key is never shown
        self.assertIn("https://platform.openai.com/api-keys", self.transcript())

    def test_wrong_key_three_times_saves_nothing(self):
        self.ollama.installed = ["qwen3-coder:30b"]
        self.cloud_status = 401
        self.answers = ["s", "1", "1"]
        self.secrets = [fake_key("sk-ant-")] * 3
        setup.run(self.env)
        self.assertNotIn("ANTHROPIC_API_KEY", providers.read_env(self.env))
        self.assertIn("rejected the key", self.transcript())
        self.assertIn("Skipped after three tries", self.transcript())
        from assistant import history
        self.assertEqual(history.load_settings()["model"], "ollama:qwen3-coder:30b")

    def test_not_a_key(self):
        self.answers = ["s", "2"]
        self.secrets = ["hello world", ""]
        setup.run(self.env)
        self.assertIn("doesn't look like an API key", self.transcript())
        self.assertEqual(providers.read_env(self.env), {})

    def test_shell_key_conflict_is_explained(self):
        self.answers = ["s", "2", "", "1"]
        self.secrets = [fake_key()]
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-an-old-key-from-bashrc-000"}):
            setup.run(self.env)
        self.assertIn("wins over the saved key", self.transcript())

    def test_no_ollama_and_declined_installs_nothing(self):
        def down(req):
            raise httpx.ConnectError("refused")
        with mock.patch.object(setup, "ollama_http", mock_client(down)), \
                mock.patch.object(setup.shutil, "which", lambda c: None):
            self.answers = ["n", ""]
            self.assertEqual(setup.run(self.env), 1)      # nothing ready, but nothing broken
        self.assertIn(setup.OLLAMA_INSTALL, self.transcript())
        self.assertIn("No model is ready yet", self.transcript())

    def test_suggests_the_recommended_model_when_installed(self):
        self.ollama.installed = ["gpt-oss:120b", "gemma4:26b"]
        self.answers = ["", "", "1"]
        setup.run(self.env)
        self.assertEqual(self.ollama.pulled, [])
        self.assertEqual(providers.read_env(self.env)["LA_OLLAMA_MODEL"], "gemma4:26b")

    def test_recommendations_fit_memory(self):
        self.assertEqual(setup.recommended(128)[1], "gemma4:26b")
        self.assertIn("gpt-oss:120b", [m[0] for m in setup.recommended(128)[0]])
        self.assertNotIn("gpt-oss:120b", [m[0] for m in setup.recommended(64)[0]])
        self.assertEqual(setup.recommended(24)[1], "gpt-oss:20b")
        self.assertEqual(setup.recommended(16)[1], "gemma4:12b")
        self.assertEqual(setup.recommended(4), ([], None))

    def test_small_pc_gets_a_small_model_and_a_warning(self):
        self.assertEqual(setup.recommended(7.6)[1], "qwen3:4b")    # an "8 GB" PC reports ~7.6
        with mock.patch.object(setup, "memory_gb", lambda: 7.6):
            self.answers = ["s", "", ]
            setup.run(self.env)
        self.assertIn("only handle simple tasks", self.transcript())
        self.assertIn("qwen3:4b", self.transcript())

    def test_installer_runs_setup(self):
        text = (ROOT / "install.sh").read_text()
        self.assertIn("--no-setup", text)
        self.assertIn('linux-assistant" --setup', text)
        self.assertNotIn("cat .env", text)


if __name__ == "__main__":
    unittest.main()


class LocalContext(TmpEnv):
    def test_default_follows_memory(self):
        for ram, ctx in [(7.6, 8192), (15.5, 16384), (31, 32768), (0, 32768)]:
            with self.subTest(ram=ram), mock.patch.object(agent_mod, "memory_gb", lambda: ram):
                self.assertEqual(agent_mod.ollama_context(), ctx)

    def test_setting_overrides_and_is_clamped(self):
        providers.write_env({"LA_OLLAMA_CTX": "12000"}, self.env)
        self.assertEqual(agent_mod.ollama_context(), 12000)
        with mock.patch.dict(os.environ, {"LA_OLLAMA_CTX": "10"}):
            self.assertEqual(agent_mod.ollama_context(), 2048)
        with mock.patch.dict(os.environ, {"LA_OLLAMA_CTX": "lots"}), \
                mock.patch.object(agent_mod, "memory_gb", lambda: 7.6):
            self.assertEqual(agent_mod.ollama_context(), 8192)

    def test_sent_to_ollama(self):
        sent = []

        def handler(req):
            sent.append(json.loads(req.content))
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "hi"}})
        b = agent_mod.OllamaBackend("qwen3:4b")
        b.http = httpx.Client(base_url="http://fake", transport=httpx.MockTransport(handler))
        with mock.patch.object(agent_mod, "memory_gb", lambda: 7.6):
            b.step("sys", [{"role": "user", "text": "hi"}])
        b.http.close()
        self.assertEqual(sent[0]["options"]["num_ctx"], 8192)


class ModelNameCase(unittest.TestCase):
    def test_loaded_model_found_whatever_the_case(self):
        def handler(req):
            if req.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"name": "Qwen3:4b", "size": 4_200_000_000}]})
            return httpx.Response(200, json={})
        real = httpx.Client
        fake = lambda **kw: real(base_url="http://fake", transport=httpx.MockTransport(handler))
        with mock.patch.object(agent_mod.httpx, "Client", fake):
            self.assertEqual(agent_mod.unload_offer("ollama:qwen3:4b", "claude"),
                             {"model": "qwen3:4b", "gb": 4.2})
            agent_mod.unload_model("qwen3:4b")          # no "not loaded" error
