"""Unit tests for CodeBlockStreamer fence-detection and chunk-boundary behavior.

Tests use render_markdown=False so prose hits stdout (capturable via
redirect_stdout) without needing Rich mocks. Code blocks accumulate in
streamer.blocks regardless of render mode.
"""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout

from headroom import CodeBlockStreamer


def _feed_all(streamer: CodeBlockStreamer, chunks: list[str]) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        for chunk in chunks:
            streamer.feed(chunk)
        streamer.finish()
    return buf.getvalue()


class TestFenceOpenerSplitAcrossChunks(unittest.TestCase):
    """Regression guard for 98886eb — opener must not flush to prose mid-arrival."""

    def test_opener_split_character_by_character(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        # Feed ``` one char at a time, then lang + body + closer
        chunks = list("```") + ["python\n", "x = 1\n", "```\n"]
        prose = _feed_all(s, chunks)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "python")
        self.assertEqual(blocks[0]["code"], "x = 1")
        # None of the fence characters should appear in prose
        self.assertNotIn("`", prose)

    def test_opener_with_lang_arrives_in_two_pieces(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        prose = _feed_all(s, ["```py", "thon\n", "pass\n", "```\n"])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "python")
        self.assertNotIn("`", prose)


class TestInlineBacktickNotHeld(unittest.TestCase):
    def test_single_backtick_at_line_start_streams_through(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        prose = _feed_all(s, ["`word` more text\n"])
        self.assertEqual(blocks, [])
        self.assertIn("`word`", prose)

    def test_double_backtick_at_line_start_streams_through(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        prose = _feed_all(s, ["``inline``\n"])
        self.assertEqual(blocks, [])
        self.assertIn("``inline``", prose)


class TestBoldInListStreamsThrough(unittest.TestCase):
    """Regression guard for 443e1aa — bold-in-list must not stall."""

    def test_bold_list_item_not_held(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            # Split after "- **" — partial line that looks like a mixed marker
            s.feed("- **")
            partial = buf.getvalue()
        # Partial content must have been flushed (not held waiting for newline)
        self.assertIn("- **", partial)

    def test_full_bold_list_item_in_prose(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        prose = _feed_all(s, ["- **bold** item\n"])
        self.assertEqual(blocks, [])
        self.assertIn("**bold**", prose)



class TestTildeFence(unittest.TestCase):
    def test_tilde_fence_captured_as_block(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        _feed_all(s, ["~~~js\n", "console.log(1)\n", "~~~\n"])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "js")
        self.assertIn("console.log(1)", blocks[0]["code"])


class TestUnclosedFenceOnFinish(unittest.TestCase):
    def test_unclosed_fence_still_captured(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks, render_markdown=False)
        _feed_all(s, ["```python\n", "half\n"])  # no closing fence
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "python")
        self.assertIn("half", blocks[0]["code"])


class TestMultipleBlocksAccumulate(unittest.TestCase):
    def test_blocks_indexed_from_existing_length(self):
        existing = [{"lang": "text", "code": "prior"}]
        s = CodeBlockStreamer(existing, render_markdown=False)
        _feed_all(s, [
            "```go\nfunc a() {}\n```\n",
            "prose between\n",
            "```py\nx=1\n```\n",
        ])
        self.assertEqual(len(existing), 3)
        self.assertEqual(existing[1]["lang"], "go")
        self.assertEqual(existing[2]["lang"], "py")


if __name__ == "__main__":
    unittest.main()
