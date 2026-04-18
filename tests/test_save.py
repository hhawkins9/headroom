"""Tests for /save filename validation and output format."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

import headroom
from headroom import ChatState, do_save


def _state_with_msgs() -> ChatState:
    s = ChatState(model="m", host="h", num_ctx=100)
    s.messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    return s


class TestSave(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "conv"
        self._patch = mock.patch.object(headroom, "CONVERSATIONS_DIR", self.dir)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def _save(self, state, name):
        buf = io.StringIO()
        with redirect_stdout(buf):
            do_save(state, name)
        return buf.getvalue()

    def test_rejects_empty_name(self):
        out = self._save(_state_with_msgs(), "   ")
        self.assertIn("usage", out)
        self.assertFalse(self.dir.exists())

    def test_rejects_path_separators(self):
        for bad in ("a/b", "a\\b", "/abs"):
            with self.subTest(bad=bad):
                out = self._save(_state_with_msgs(), bad)
                self.assertIn("invalid", out)

    def test_rejects_leading_dot(self):
        out = self._save(_state_with_msgs(), ".hidden")
        self.assertIn("invalid", out)

    def test_appends_json_extension(self):
        self._save(_state_with_msgs(), "chat1")
        self.assertTrue((self.dir / "chat1.json").exists())

    def test_keeps_json_extension(self):
        self._save(_state_with_msgs(), "chat1.json")
        self.assertTrue((self.dir / "chat1.json").exists())
        self.assertFalse((self.dir / "chat1.json.json").exists())

    def test_no_op_when_empty(self):
        state = ChatState(model="m", host="h", num_ctx=100)
        out = self._save(state, "empty")
        self.assertIn("nothing to save", out)
        self.assertFalse(self.dir.exists())

    def test_creates_directory(self):
        self.assertFalse(self.dir.exists())
        self._save(_state_with_msgs(), "x")
        self.assertTrue(self.dir.is_dir())

    def test_payload_shape(self):
        state = _state_with_msgs()
        self._save(state, "session")
        data = json.loads((self.dir / "session.json").read_text())
        self.assertEqual(data["version"], headroom.SAVE_SCHEMA_VERSION)
        self.assertEqual(data["model"], "m")
        self.assertEqual(data["title"], "session")
        self.assertEqual(data["messages"], state.messages)
        # created_at should parse as ISO8601
        datetime.fromisoformat(data["created_at"])


if __name__ == "__main__":
    unittest.main()
