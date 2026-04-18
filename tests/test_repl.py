"""REPL command dispatch tests — drive input() with scripted lines."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import headroom
from headroom import ChatState, repl


def _state() -> ChatState:
    return ChatState(model="m", host="http://h", num_ctx=100)


def _run_repl(state, inputs, interrupts=None):
    """Feed scripted lines; EOFError after they're exhausted ends the REPL."""
    interrupts = interrupts or set()
    it = iter(enumerate(inputs))

    def fake_input(_prompt):
        try:
            i, line = next(it)
        except StopIteration:
            raise EOFError
        if i in interrupts:
            raise KeyboardInterrupt
        return line

    buf = io.StringIO()
    with mock.patch("builtins.input", side_effect=fake_input):
        with redirect_stdout(buf):
            try:
                repl(state)
            except SystemExit:
                pass
    return buf.getvalue()


class TestReplCommands(unittest.TestCase):
    def test_unknown_command(self):
        out = _run_repl(_state(), ["/nope"])
        self.assertIn("unknown command", out)

    def test_help_shown(self):
        out = _run_repl(_state(), ["/help"])
        self.assertIn("/save", out)
        self.assertIn("/clear", out)

    def test_clear_resets_state(self):
        state = _state()
        state.messages = [{"role": "user", "content": "x"}]
        state.context_tokens = 50
        _run_repl(state, ["/clear"])
        self.assertEqual(state.messages, [])
        self.assertEqual(state.context_tokens, 0)

    def test_clear_screen_emits_escape(self):
        out = _run_repl(_state(), ["/clear-screen"])
        self.assertIn("\033[2J\033[H", out)

    def test_exit_raises_systemexit(self):
        it = iter(["/exit"])

        def fake_input(_):
            return next(it)

        state = _state()
        with mock.patch("builtins.input", side_effect=fake_input):
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    repl(state)
        self.assertEqual(cm.exception.code, 0)

    def test_case_insensitive(self):
        out = _run_repl(_state(), ["/HELP"])
        self.assertIn("/save", out)

    def test_blank_line_ignored(self):
        # Blank lines loop; EOFError ends the REPL. Should not call stream_chat.
        with mock.patch.object(headroom, "stream_chat") as sc:
            _run_repl(_state(), ["", "   "])
        sc.assert_not_called()

    def test_eof_exits_cleanly(self):
        # No inputs — immediate EOFError. Should return, not raise.
        _run_repl(_state(), [])

    def test_ctrl_c_at_prompt_exits(self):
        # KeyboardInterrupt at prompt exits cleanly (returns).
        _run_repl(_state(), ["whatever"], interrupts={0})

    def test_non_slash_triggers_stream_chat(self):
        with mock.patch.object(headroom, "stream_chat") as sc:
            _run_repl(_state(), ["hello there"])
        sc.assert_called_once()
        self.assertEqual(sc.call_args[0][1], "hello there")


if __name__ == "__main__":
    unittest.main()
