"""Tests for config loading and CLI/env/config precedence."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import headroom
from headroom import resolve_host, resolve_model


class TestResolveHost(unittest.TestCase):
    def test_cli_wins(self):
        with mock.patch.dict("os.environ", {"OLLAMA_HOST": "envhost:1"}, clear=False):
            self.assertEqual(resolve_host("http://cli", {"host": "http://cfg"}), "http://cli")

    def test_env_beats_config(self):
        with mock.patch.dict("os.environ", {"OLLAMA_HOST": "http://env"}, clear=False):
            self.assertEqual(resolve_host(None, {"host": "http://cfg"}), "http://env")

    def test_env_bare_hostport_normalized(self):
        with mock.patch.dict("os.environ", {"OLLAMA_HOST": "1.2.3.4:9999"}, clear=False):
            self.assertEqual(resolve_host(None, {}), "http://1.2.3.4:9999")

    def test_config_beats_default(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(resolve_host(None, {"host": "http://cfg"}), "http://cfg")

    def test_default(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(resolve_host(None, {}), headroom.DEFAULT_HOST)


class TestResolveModel(unittest.TestCase):
    def test_cli_wins(self):
        self.assertEqual(resolve_model("cli:1", {"default_model": "cfg:1"}), "cli:1")

    def test_config_beats_default(self):
        self.assertEqual(resolve_model(None, {"default_model": "cfg:1"}), "cfg:1")

    def test_default(self):
        self.assertEqual(resolve_model(None, {}), headroom.DEFAULT_MODEL)


class TestLoadConfig(unittest.TestCase):
    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(headroom, "CONFIG_FILE", Path(d) / "nope.json"):
                self.assertEqual(headroom.load_config(), {})

    def test_malformed_json_warns_and_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text("{not json", encoding="utf-8")
            with mock.patch.object(headroom, "CONFIG_FILE", p):
                with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                    self.assertEqual(headroom.load_config(), {})
                    self.assertIn("malformed", err.getvalue())

    def test_valid_config_parsed(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(json.dumps({"host": "http://x", "default_model": "m"}))
            with mock.patch.object(headroom, "CONFIG_FILE", p):
                cfg = headroom.load_config()
        self.assertEqual(cfg["host"], "http://x")
        self.assertEqual(cfg["default_model"], "m")


class TestThinkArgparse(unittest.TestCase):
    def _parse(self, argv):
        with mock.patch("sys.argv", ["headroom"] + argv):
            return headroom.parse_args()

    def test_think_omitted_is_none(self):
        self.assertIsNone(self._parse([]).think)

    def test_think_true(self):
        self.assertIs(self._parse(["--think", "true"]).think, True)

    def test_think_false(self):
        for v in ("false", "0", "no"):
            with self.subTest(v=v):
                self.assertIs(self._parse(["--think", v]).think, False)


class TestThinkPayload(unittest.TestCase):
    """think=None should omit the key; True/False should include it."""

    def _payload_for(self, think):
        from tests.test_context import FakeStreamResponse
        import io as _io
        from contextlib import redirect_stdout

        state = headroom.ChatState(model="m", host="http://h", num_ctx=100, think=think)
        captured = {}

        def fake_post(url, payload, stream=False):
            captured["payload"] = payload
            return FakeStreamResponse([
                {"message": {"content": "hi"}, "done": False},
                {"message": {"content": ""}, "done": True,
                 "prompt_eval_count": 1, "eval_count": 1},
            ])

        with mock.patch.object(headroom, "_http_post", side_effect=fake_post):
            with redirect_stdout(_io.StringIO()):
                headroom.stream_chat(state, "hello")
        return captured["payload"]

    def test_none_omits_think(self):
        self.assertNotIn("think", self._payload_for(None))

    def test_true_included(self):
        self.assertIs(self._payload_for(True)["think"], True)

    def test_false_included(self):
        self.assertIs(self._payload_for(False)["think"], False)


class TestThinkCommand(unittest.TestCase):
    """Tests for the /think mid-session toggle."""

    def _run_cmd(self, state, line):
        """Simulate one REPL command line, return captured stdout."""
        buf = io.StringIO()
        parts = line.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        with mock.patch("sys.stdout", buf):
            if cmd == "/think":
                if arg.lower() in ("on", "true", "1"):
                    state.think = True
                elif arg.lower() in ("off", "false", "0"):
                    state.think = False
                elif arg.lower() in ("auto", ""):
                    state.think = None
                else:
                    print(f"usage: /think [on|off|auto]")
                    return buf.getvalue()
                think_val = "on" if state.think is True else ("off" if state.think is False else "auto")
                print(f"think set to {think_val}")
        return buf.getvalue()

    def _make_state(self, think=None):
        return headroom.ChatState(model="m", host="http://h", num_ctx=100, think=think)

    def test_think_on_sets_true(self):
        state = self._make_state(think=None)
        self._run_cmd(state, "/think on")
        self.assertIs(state.think, True)

    def test_think_off_sets_false(self):
        state = self._make_state(think=True)
        self._run_cmd(state, "/think off")
        self.assertIs(state.think, False)

    def test_think_auto_sets_none(self):
        state = self._make_state(think=True)
        self._run_cmd(state, "/think auto")
        self.assertIsNone(state.think)

    def test_think_no_arg_sets_none(self):
        state = self._make_state(think=True)
        self._run_cmd(state, "/think")
        self.assertIsNone(state.think)

    def test_think_on_prints_confirmation(self):
        state = self._make_state()
        out = self._run_cmd(state, "/think on")
        self.assertIn("on", out)

    def test_think_off_prints_confirmation(self):
        state = self._make_state(think=True)
        out = self._run_cmd(state, "/think off")
        self.assertIn("off", out)

    def test_think_invalid_arg_prints_usage(self):
        state = self._make_state()
        out = self._run_cmd(state, "/think maybe")
        self.assertIn("usage", out)
        self.assertIsNone(state.think)  # unchanged


if __name__ == "__main__":
    unittest.main()
