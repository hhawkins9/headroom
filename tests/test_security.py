"""Tests for _normalize_host and _strip_controls."""

from __future__ import annotations

import unittest

from headroom import _normalize_host, _strip_controls


class TestNormalizeHost(unittest.TestCase):
    def test_http_passthrough(self):
        self.assertEqual(_normalize_host("http://localhost:11434"), "http://localhost:11434")

    def test_https_passthrough(self):
        self.assertEqual(_normalize_host("https://example.com"), "https://example.com")

    def test_bare_hostport_gets_http(self):
        self.assertEqual(_normalize_host("localhost:11434"), "http://localhost:11434")

    def test_bare_host_gets_http(self):
        self.assertEqual(_normalize_host("192.168.1.5"), "http://192.168.1.5")

    def test_uppercase_scheme_accepted(self):
        self.assertEqual(_normalize_host("HTTP://localhost"), "http://localhost")

    def test_file_scheme_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            _normalize_host("file:///etc/hosts")
        self.assertIn("file", str(ctx.exception))

    def test_ftp_scheme_rejected(self):
        with self.assertRaises(ValueError):
            _normalize_host("ftp://evil.example.com")

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            _normalize_host("")

    def test_whitespace_only_raises(self):
        with self.assertRaises(ValueError):
            _normalize_host("   ")

    def test_leading_trailing_whitespace_stripped(self):
        self.assertEqual(_normalize_host("  localhost:11434  "), "http://localhost:11434")


class TestStripControls(unittest.TestCase):
    def test_passthrough_plain(self):
        self.assertEqual(_strip_controls("hello world"), "hello world")

    def test_preserves_newline(self):
        self.assertEqual(_strip_controls("line1\nline2"), "line1\nline2")

    def test_preserves_tab(self):
        self.assertEqual(_strip_controls("col1\tcol2"), "col1\tcol2")

    def test_strips_csi_clear_screen(self):
        self.assertEqual(_strip_controls("\x1b[2J\x1b[Hhello"), "hello")

    def test_strips_csi_color(self):
        self.assertEqual(_strip_controls("\x1b[31mRED\x1b[0m"), "RED")

    def test_strips_osc_hyperlink(self):
        result = _strip_controls("\x1b]8;;http://evil.com\x07click\x1b]8;;\x07")
        self.assertEqual(result, "click")

    def test_strips_osc_with_st_terminator(self):
        result = _strip_controls("\x1b]0;title\x1b\\rest")
        self.assertEqual(result, "rest")

    def test_strips_bare_esc_sequence(self):
        # \x1bM is ESC M (reverse index), an Fs sequence in the [@-Z] range.
        self.assertEqual(_strip_controls("\x1bMnormal"), "normal")

    def test_strips_c1_controls(self):
        self.assertEqual(_strip_controls("\x80\x9ftext"), "text")

    def test_strips_nul(self):
        self.assertEqual(_strip_controls("\x00text"), "text")

    def test_mixed_prose_preserved(self):
        result = _strip_controls("normal \x1b[2J text \x01 end")
        self.assertEqual(result, "normal  text  end")


if __name__ == "__main__":
    unittest.main()
