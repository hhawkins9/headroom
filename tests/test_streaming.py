"""Tests for stream_chat: thinking chunks, malformed JSON, errors, connection failures."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest import mock

import headroom
from headroom import ChatState, stream_chat


class RawStream:
    """Lets us inject arbitrary bytes lines, including malformed JSON."""

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


def _state() -> ChatState:
    return ChatState(model="m", host="http://h", num_ctx=100)


class TestThinkingRender(unittest.TestCase):
    def test_thinking_then_content_emits_separator(self):
        state = _state()
        chunks = [
            {"message": {"thinking": "pondering..."}, "done": False},
            {"message": {"content": "answer"}, "done": False},
            {"message": {"content": ""}, "done": True,
             "prompt_eval_count": 1, "eval_count": 1},
        ]
        lines = [json.dumps(c).encode() + b"\n" for c in chunks]
        buf = io.StringIO()
        with mock.patch.object(headroom, "_http_post", return_value=RawStream(lines)):
            with redirect_stdout(buf):
                stream_chat(state, "hi")
        out = buf.getvalue()
        self.assertIn("pondering", out)
        self.assertIn("answer", out)
        self.assertIn("---", out)  # thinking→content separator
        # Separator appears exactly once
        self.assertEqual(out.count("---"), 1)


class TestMalformedLines(unittest.TestCase):
    def test_malformed_json_is_skipped(self):
        state = _state()
        lines = [
            b"not json at all\n",
            b"",  # empty line skipped
            json.dumps({"message": {"content": "ok"}, "done": False}).encode() + b"\n",
            json.dumps({"message": {"content": ""}, "done": True,
                        "prompt_eval_count": 2, "eval_count": 1}).encode() + b"\n",
        ]
        with mock.patch.object(headroom, "_http_post", return_value=RawStream(lines)):
            with redirect_stdout(io.StringIO()):
                stream_chat(state, "hi")
        self.assertEqual(state.context_tokens, 3)
        self.assertEqual(state.messages[-1]["content"], "ok")


class TestConnectionFailure(unittest.TestCase):
    def test_url_error_before_first_byte_rolls_back(self):
        state = _state()
        err = urllib.error.URLError("connection refused")
        with mock.patch.object(headroom, "_http_post", side_effect=err):
            with redirect_stdout(io.StringIO()):
                with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    stream_chat(state, "hi")
                    self.assertIn("failed", stderr.getvalue())
        self.assertEqual(state.messages, [])
        self.assertEqual(state.context_tokens, 0)


class TestMidStreamNetworkFailure(unittest.TestCase):
    def test_url_error_mid_stream_returns_to_repl(self):
        state = _state()

        class FailingStream:
            def __iter__(self):
                yield json.dumps({"message": {"content": "par"}, "done": False}).encode() + b"\n"
                raise urllib.error.URLError("connection reset")

            def close(self):
                pass

        with mock.patch.object(headroom, "_http_post", return_value=FailingStream()):
            with redirect_stdout(io.StringIO()):
                with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    stream_chat(state, "hi")
                    self.assertIn("stream interrupted", stderr.getvalue())
        # Partial content is kept in history
        self.assertEqual(state.messages[-1]["content"], "par")


class TestSpinnerLifecycle(unittest.TestCase):
    def test_spinner_thread_stops_on_completion(self):
        state = _state()
        chunks = [
            {"message": {"content": "hi"}, "done": False},
            {"message": {"content": ""}, "done": True,
             "prompt_eval_count": 1, "eval_count": 1},
        ]
        lines = [json.dumps(c).encode() + b"\n" for c in chunks]

        created_spinners = []
        real_spinner_cls = headroom.Spinner

        def tracking_spinner():
            s = real_spinner_cls()
            created_spinners.append(s)
            return s

        with mock.patch.object(headroom, "Spinner", side_effect=tracking_spinner):
            with mock.patch.object(headroom, "_http_post", return_value=RawStream(lines)):
                with redirect_stdout(io.StringIO()):
                    stream_chat(state, "hi")

        self.assertEqual(len(created_spinners), 1)
        self.assertTrue(created_spinners[0]._stop.is_set())
        self.assertFalse(created_spinners[0]._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
