"""Tests for render_toolbar."""

from __future__ import annotations

import unittest
from unittest import mock

import headroom
from headroom import ChatState, render_toolbar


def _state(**kwargs) -> ChatState:
    return ChatState(model="m", host="http://h", num_ctx=4096, **kwargs)


class TestRenderToolbar(unittest.TestCase):
    def _text(self, state, cols=120) -> str:
        with mock.patch("shutil.get_terminal_size", return_value=mock.Mock(columns=cols)):
            result = render_toolbar(state)
        # ANSI wrapper; extract the underlying string
        return result.value

    def test_fresh_state_no_toks_seg(self):
        text = self._text(_state())
        self.assertIn("0%", text)
        self.assertNotIn("tok/s", text)

    def test_fresh_state_shows_zero_used(self):
        text = self._text(_state())
        self.assertIn("0", text)

    def test_known_counts_pct(self):
        state = _state()
        state.context_tokens = 2048
        text = self._text(state)
        self.assertIn("50%", text)

    def test_toks_seg_present_when_data_available(self):
        state = _state()
        state.last_eval_count = 100
        state.last_eval_duration_ns = int(1e9)  # 1 second → 100 tok/s
        text = self._text(state)
        self.assertIn("tok/s", text)
        self.assertIn("100", text)

    def test_high_pct_uses_red(self):
        state = _state()
        state.context_tokens = 3800  # > 90%
        text = self._text(state)
        self.assertIn(headroom.RED, text)

    def test_mid_pct_uses_yellow(self):
        state = _state()
        state.context_tokens = 3000  # ~73%
        text = self._text(state)
        self.assertIn(headroom.YELLOW, text)

    def test_low_pct_uses_dim(self):
        state = _state()
        state.context_tokens = 100  # ~2%
        text = self._text(state)
        self.assertIn(headroom.DIM, text)

    def test_narrow_drops_toks_seg(self):
        state = _state()
        state.last_eval_count = 100
        state.last_eval_duration_ns = int(1e9)
        text = self._text(state, cols=50)
        self.assertNotIn("tok/s", text)

    def test_very_narrow_keeps_bar_and_pct(self):
        state = _state()
        state.context_tokens = 1024
        text = self._text(state, cols=35)
        self.assertIn("%", text)
        # no token counts at this width
        self.assertNotIn("/", text)

    def test_returns_ansi_instance(self):
        from prompt_toolkit.formatted_text import ANSI
        with mock.patch("shutil.get_terminal_size", return_value=mock.Mock(columns=120)):
            result = render_toolbar(_state())
        self.assertIsInstance(result, ANSI)


if __name__ == "__main__":
    unittest.main()
