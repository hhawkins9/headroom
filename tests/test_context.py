"""Tests for context/token accounting accuracy — the primary invariant
the status line and /info rely on."""

from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

import headroom
from headroom import ChatState, render_status_line, stream_chat


class FakeStreamResponse:
    """Mimics urllib's streaming response: iterable of bytes lines, plus close()."""

    def __init__(self, chunks: list[dict]) -> None:
        self._lines = [json.dumps(c).encode("utf-8") + b"\n" for c in chunks]
        self.closed = False

    def __iter__(self):
        return iter(self._lines)

    def close(self) -> None:
        self.closed = True


def _state(**kw) -> ChatState:
    defaults = dict(model="m", host="http://h", num_ctx=1000)
    defaults.update(kw)
    return ChatState(**defaults)


class TestTokenAccumulation(unittest.TestCase):
    def test_single_turn_adds_prompt_plus_eval(self):
        state = _state()
        chunks = [
            {"message": {"content": "hi"}, "done": False},
            {
                "message": {"content": ""},
                "done": True,
                "prompt_eval_count": 10,
                "eval_count": 3,
            },
        ]
        with mock.patch.object(headroom, "_http_post", return_value=FakeStreamResponse(chunks)):
            with redirect_stdout(io.StringIO()):
                stream_chat(state, "hello")
        self.assertEqual(state.context_tokens, 13)
        self.assertEqual(len(state.messages), 2)
        self.assertEqual(state.messages[-1], {"role": "assistant", "content": "hi"})

    def test_multi_turn_reflects_latest_only(self):
        """context_tokens is authoritative: it equals the last turn's
        prompt_eval_count + eval_count, not a running sum.
        Ollama's prompt_eval_count already includes prior context."""
        state = _state()
        turn1 = [
            {"message": {"content": "a"}, "done": False},
            {"message": {"content": ""}, "done": True, "prompt_eval_count": 5, "eval_count": 2},
        ]
        turn2 = [
            {"message": {"content": "b"}, "done": False},
            {"message": {"content": ""}, "done": True, "prompt_eval_count": 9, "eval_count": 4},
        ]
        responses = iter([FakeStreamResponse(turn1), FakeStreamResponse(turn2)])
        with mock.patch.object(headroom, "_http_post", side_effect=lambda *a, **kw: next(responses)):
            with redirect_stdout(io.StringIO()):
                stream_chat(state, "first")
                self.assertEqual(state.context_tokens, 7)
                stream_chat(state, "second")
        self.assertEqual(state.context_tokens, 13)

    def test_missing_counts_treated_as_zero(self):
        state = _state()
        chunks = [
            {"message": {"content": "hi"}, "done": False},
            {"message": {"content": ""}, "done": True},  # no counts
        ]
        with mock.patch.object(headroom, "_http_post", return_value=FakeStreamResponse(chunks)):
            with redirect_stdout(io.StringIO()):
                stream_chat(state, "hello")
        self.assertEqual(state.context_tokens, 0)


class TestInterruptDoesNotLie(unittest.TestCase):
    def test_interrupted_stream_preserves_prior_count(self):
        state = _state()
        state.context_tokens = 42  # simulate prior turn

        def raising_iter(*_a, **_kw):
            # First chunk yields content, then KeyboardInterrupt before done.
            class R:
                def __iter__(self_inner):
                    yield json.dumps({"message": {"content": "par"}, "done": False}).encode() + b"\n"
                    raise KeyboardInterrupt()

                def close(self_inner):
                    pass

            return R()

        with mock.patch.object(headroom, "_http_post", side_effect=raising_iter):
            with redirect_stdout(io.StringIO()):
                stream_chat(state, "hello")

        self.assertEqual(state.context_tokens, 42, "interrupted turn must not alter count")
        self.assertEqual(state.messages[-1]["role"], "assistant")
        self.assertEqual(state.messages[-1]["content"], "par")


class TestEmptyResponseRollback(unittest.TestCase):
    def test_empty_stream_rolls_back_user_message(self):
        state = _state()
        chunks = [{"message": {"content": ""}, "done": True, "prompt_eval_count": 1, "eval_count": 1}]
        with mock.patch.object(headroom, "_http_post", return_value=FakeStreamResponse(chunks)):
            with redirect_stdout(io.StringIO()):
                stream_chat(state, "hello")
        self.assertEqual(state.messages, [])
        self.assertEqual(state.context_tokens, 0)

    def test_ollama_error_chunk_rolls_back(self):
        state = _state()
        chunks = [{"error": "model exploded"}]
        with mock.patch.object(headroom, "_http_post", return_value=FakeStreamResponse(chunks)):
            with redirect_stdout(io.StringIO()):
                with mock.patch("sys.stderr", new_callable=io.StringIO):
                    stream_chat(state, "hello")
        self.assertEqual(state.messages, [])
        self.assertEqual(state.context_tokens, 0)


class TestClearResets(unittest.TestCase):
    def test_reset_wipes_counter_and_messages(self):
        state = _state()
        state.context_tokens = 500
        state.messages = [{"role": "user", "content": "x"}]
        state.reset()
        self.assertEqual(state.context_tokens, 0)
        self.assertEqual(state.messages, [])


class TestContextWindowResolution(unittest.TestCase):
    def test_parses_num_ctx_from_parameters(self):
        info = {"parameters": "stop something\nnum_ctx              8192\n", "model_info": {}}
        with mock.patch.object(headroom, "_http_post", return_value=info):
            self.assertEqual(headroom.get_model_context_window("http://h", "m"), 8192)

    def test_falls_back_to_model_info_context_length(self):
        info = {"parameters": "", "model_info": {"llama.context_length": 16384}}
        with mock.patch.object(headroom, "_http_post", return_value=info):
            self.assertEqual(headroom.get_model_context_window("http://h", "m"), 16384)

    def test_default_fallback_is_4096(self):
        info = {"parameters": "", "model_info": {}}
        with mock.patch.object(headroom, "_http_post", return_value=info):
            self.assertEqual(headroom.get_model_context_window("http://h", "m"), 4096)

    def test_404_exits(self):
        import urllib.error

        err = urllib.error.HTTPError("u", 404, "not found", {}, None)
        with mock.patch.object(headroom, "_http_post", side_effect=err):
            with mock.patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    headroom.get_model_context_window("http://h", "missing")


class TestStatusLineThresholds(unittest.TestCase):
    def test_color_thresholds(self):
        cases = [
            (0, headroom.DIM),
            (690, headroom.DIM),     # 69%
            (700, headroom.YELLOW),  # 70%
            (890, headroom.YELLOW),  # 89%
            (900, headroom.RED),     # 90%
            (1000, headroom.RED),    # 100%
        ]
        for used, expected_color in cases:
            with self.subTest(used=used):
                state = _state(num_ctx=1000)
                state.context_tokens = used
                line = render_status_line(state)
                self.assertIn(expected_color, line)

    def test_zero_num_ctx_no_div_by_zero(self):
        state = _state(num_ctx=0)
        state.context_tokens = 0
        # Should not raise
        line = render_status_line(state)
        self.assertIn("0 / 0", line)


class TestInfoOutput(unittest.TestCase):
    def test_info_reflects_state(self):
        state = _state(model="foo:7b", host="http://x:1", num_ctx=2048)
        state.context_tokens = 123
        state.messages = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
        buf = io.StringIO()
        with redirect_stdout(buf):
            headroom.print_info(state)
        out = buf.getvalue()
        self.assertIn("foo:7b", out)
        self.assertIn("http://x:1", out)
        self.assertIn("123", out)
        self.assertIn("2,048", out)
        self.assertIn("messages", out)
        self.assertIn("2", out)

    def test_info_shows_think_on(self):
        state = _state(think=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            headroom.print_info(state)
        self.assertIn("on", buf.getvalue())

    def test_info_shows_think_off(self):
        state = _state(think=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            headroom.print_info(state)
        self.assertIn("off", buf.getvalue())

    def test_info_shows_think_auto(self):
        state = _state(think=None)
        buf = io.StringIO()
        with redirect_stdout(buf):
            headroom.print_info(state)
        self.assertIn("auto", buf.getvalue())


class TestStreamerFinishDoesNotEraseLastLine(unittest.TestCase):
    """Regression: a response ending in prose without a trailing newline must
    not get its last line wiped by the streamer's finish() teardown."""

    def test_finish_after_unterminated_prose_emits_no_clear_sequence(self):
        from headroom import CodeBlockStreamer
        blocks: list[dict[str, str]] = []
        streamer = CodeBlockStreamer(blocks)
        buf = io.StringIO()
        with redirect_stdout(buf):
            streamer.feed("the answer is 42.")  # no trailing newline
            streamer.finish()
        out = buf.getvalue()
        self.assertIn("the answer is 42.", out)
        # \033[K is the erase-to-end-of-line that was wiping the last line.
        self.assertNotIn("\033[K", out)


if __name__ == "__main__":
    unittest.main()
