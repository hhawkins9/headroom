"""Tests for MODEL_CONFIG resolution and payload merge precedence."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import urllib.error

from headroom import (
    MODEL_CONFIG,
    DEFAULT_MODEL_CONFIG,
    _resolve_model_config,
    ChatState,
)


class TestResolveModelConfig(unittest.TestCase):
    def test_exact_match_no_network(self):
        """Known model resolves without calling /api/show."""
        with patch("headroom._http_post") as mock_post:
            result = _resolve_model_config("http://localhost:11434", "gemma4:31b")
        mock_post.assert_not_called()
        self.assertFalse(result["options"]["flash_attention"])
        self.assertFalse(result["think"])

    def test_exact_match_26b(self):
        with patch("headroom._http_post"):
            result = _resolve_model_config("http://localhost:11434", "gemma4:26b")
        self.assertTrue(result["options"]["flash_attention"])
        self.assertTrue(result["think"])

    def test_parent_match(self):
        """Custom model inherits parent's config via /api/show."""
        api_show_response = {"details": {"parent_model": "gemma4:31b"}}
        with patch("headroom._http_post", return_value=api_show_response):
            result = _resolve_model_config("http://localhost:11434", "my-gemma31:latest")
        self.assertFalse(result["options"]["flash_attention"])
        self.assertFalse(result["think"])

    def test_unmapped_model_falls_back(self):
        """Unknown model with no mapped parent returns DEFAULT_MODEL_CONFIG."""
        api_show_response = {"details": {"parent_model": ""}}
        with patch("headroom._http_post", return_value=api_show_response):
            result = _resolve_model_config("http://localhost:11434", "llama3.3:latest")
        self.assertEqual(result["options"], {})
        self.assertIsNone(result["think"])

    def test_api_show_failure_falls_back(self):
        """URLError from /api/show returns DEFAULT_MODEL_CONFIG without raising."""
        with patch("headroom._http_post", side_effect=urllib.error.URLError("refused")):
            result = _resolve_model_config("http://localhost:11434", "unknown:latest")
        self.assertEqual(result, DEFAULT_MODEL_CONFIG)


class TestPayloadMerge(unittest.TestCase):
    def _make_state(self, model: str, think=None) -> ChatState:
        state = ChatState(model=model, host="http://localhost:11434", num_ctx=8192, think=think)
        state.resolved_model_cfg = MODEL_CONFIG.get(model, dict(DEFAULT_MODEL_CONFIG))
        return state

    def test_31b_sets_fa_off_and_think_false(self):
        state = self._make_state("gemma4:31b")
        cfg = state.resolved_model_cfg
        options = {"num_ctx": state.num_ctx}
        for k, v in cfg.get("options", {}).items():
            options.setdefault(k, v)
        think_val = state.think if state.think is not None else cfg.get("think")
        self.assertFalse(options["flash_attention"])
        self.assertFalse(think_val)

    def test_explicit_think_overrides_model_config(self):
        """state.think=True wins over gemma4:31b config think=False."""
        state = self._make_state("gemma4:31b", think=True)
        cfg = state.resolved_model_cfg
        think_val = state.think if state.think is not None else cfg.get("think")
        self.assertTrue(think_val)

    def test_caller_option_wins_over_model_config(self):
        """Pre-set options key beats model config default."""
        state = self._make_state("gemma4:31b")
        cfg = state.resolved_model_cfg
        options = {"num_ctx": state.num_ctx, "flash_attention": True}  # caller set
        for k, v in cfg.get("options", {}).items():
            options.setdefault(k, v)
        self.assertTrue(options["flash_attention"])

    def test_unknown_model_no_think_key(self):
        """Unmapped model with think=None produces no think value."""
        state = self._make_state("llama3.3:latest")
        cfg = state.resolved_model_cfg
        think_val = state.think if state.think is not None else cfg.get("think")
        self.assertIsNone(think_val)

    def test_unknown_model_no_extra_options(self):
        """Unmapped model adds nothing to options beyond num_ctx."""
        state = self._make_state("llama3.3:latest")
        cfg = state.resolved_model_cfg
        options = {"num_ctx": state.num_ctx}
        for k, v in cfg.get("options", {}).items():
            options.setdefault(k, v)
        self.assertEqual(set(options.keys()), {"num_ctx"})


if __name__ == "__main__":
    unittest.main()
