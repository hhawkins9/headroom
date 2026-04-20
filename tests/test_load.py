"""Tests for /load: filename validation, schema check, message validation,
empty-history requirement, and context_tokens handling."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import headroom
from headroom import ChatState, do_load


def _state(**kw) -> ChatState:
    defaults = dict(model="m", host="h", num_ctx=100)
    defaults.update(kw)
    return ChatState(**defaults)


def _valid_payload(**overrides):
    data = {
        "version": headroom.SAVE_SCHEMA_VERSION,
        "model": "m",
        "created_at": "2026-04-18T12:00:00+00:00",
        "title": "t",
        "messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ],
    }
    data.update(overrides)
    return data


class TestLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "conv"
        self._patch = mock.patch.object(headroom, "CONVERSATIONS_DIR", self.dir)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def _write(self, name, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / name).write_text(json.dumps(data))

    def _load(self, state, arg):
        buf = io.StringIO()
        with redirect_stdout(buf):
            do_load(state, arg)
        return buf.getvalue()

    # --- happy path ---

    def test_loads_messages_and_resets_counter(self):
        self._write("a.json", _valid_payload())
        state = _state()
        state.context_tokens = 999  # stale, should be reset
        out = self._load(state, "a")
        self.assertEqual(len(state.messages), 2)
        self.assertEqual(state.messages[0]["role"], "user")
        self.assertEqual(state.context_tokens, 0)
        self.assertIn("loaded 2", out)

    def test_appends_json_extension(self):
        self._write("a.json", _valid_payload())
        state = _state()
        self._load(state, "a")
        self.assertEqual(len(state.messages), 2)

    # --- listing ---

    def test_bare_load_lists_files(self):
        self._write("one.json", _valid_payload())
        self._write("two.json", _valid_payload())
        out = self._load(_state(), "")
        self.assertIn("one.json", out)
        self.assertIn("two.json", out)

    def test_bare_load_empty_dir(self):
        out = self._load(_state(), "")
        self.assertIn("no saved conversations", out)

    # --- filename validation ---

    def test_rejects_path_separators(self):
        for bad in ("a/b", "a\\b"):
            with self.subTest(bad=bad):
                out = self._load(_state(), bad)
                self.assertIn("invalid", out)

    def test_rejects_leading_dot(self):
        out = self._load(_state(), ".hidden")
        self.assertIn("invalid", out)

    def test_missing_file(self):
        out = self._load(_state(), "nope")
        self.assertIn("no such file", out)

    # --- safety / preconditions ---

    def test_refuses_when_history_nonempty(self):
        self._write("a.json", _valid_payload())
        state = _state()
        state.messages = [{"role": "user", "content": "existing"}]
        out = self._load(state, "a")
        self.assertIn("refusing", out)
        self.assertEqual(state.messages, [{"role": "user", "content": "existing"}])

    # --- schema/content validation ---

    def test_rejects_wrong_schema_version(self):
        self._write("a.json", _valid_payload(version=999))
        state = _state()
        out = self._load(state, "a")
        self.assertIn("schema version", out)
        self.assertEqual(state.messages, [])

    def test_rejects_malformed_json(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "a.json").write_text("{not json")
        out = self._load(_state(), "a")
        self.assertIn("could not parse", out)

    def test_rejects_empty_messages(self):
        self._write("a.json", _valid_payload(messages=[]))
        out = self._load(_state(), "a")
        self.assertIn("no messages", out)

    def test_rejects_invalid_role(self):
        self._write("a.json", _valid_payload(messages=[{"role": "evil", "content": "x"}]))
        state = _state()
        out = self._load(state, "a")
        self.assertIn("malformed", out)
        self.assertEqual(state.messages, [])

    def test_rejects_non_string_content(self):
        self._write("a.json", _valid_payload(messages=[{"role": "user", "content": 123}]))
        state = _state()
        out = self._load(state, "a")
        self.assertIn("malformed", out)
        self.assertEqual(state.messages, [])

    # --- model mismatch ---

    def test_warns_on_model_mismatch(self):
        self._write("a.json", _valid_payload(model="other:7b"))
        state = _state(model="current:13b")
        out = self._load(state, "a")
        self.assertIn("warning", out)
        # Still loads despite warning
        self.assertEqual(len(state.messages), 2)

    def test_no_warning_on_matching_model(self):
        self._write("a.json", _valid_payload(model="m"))
        state = _state(model="m")
        out = self._load(state, "a")
        self.assertNotIn("warning", out)

    def test_load_clears_stale_blocks_and_eval_state(self):
        self._write("a.json", _valid_payload())
        state = _state()
        # Seed stale session state that load must clear
        state.last_blocks = [{"lang": "py", "code": "stale"}]
        state.last_eval_count = 42
        state.last_eval_duration_ns = 999
        self._load(state, "a")
        self.assertEqual(state.last_blocks, [])
        self.assertEqual(state.last_eval_count, 0)
        self.assertEqual(state.last_eval_duration_ns, 0)


if __name__ == "__main__":
    unittest.main()
