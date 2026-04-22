"""Unit tests for CodeBlockStreamer fence-detection and chunk-boundary behavior.

Prose streams to stdout (capturable via redirect_stdout). Code blocks
accumulate in streamer.blocks.
"""

from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

import importlib

import headroom as _hm
from headroom import BOLD, CYAN, ITALIC, RESET, CodeBlockStreamer, _display_width, _wrap_write


def _feed_all(streamer: CodeBlockStreamer, chunks: list[str]) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        for chunk in chunks:
            streamer.feed(chunk)
        streamer.finish()
    return buf.getvalue()


def _feed_wrapped(
    chunks: list[str], cols: int, existing: list[dict] | None = None
) -> tuple[str, list[dict]]:
    """Run a streamer with wrap forced on and a mocked terminal width."""
    blocks = existing if existing is not None else []
    s = CodeBlockStreamer(blocks)
    s._wrap_enabled = True
    size = os.terminal_size((cols, 24))
    buf = io.StringIO()
    with redirect_stdout(buf), mock.patch(
        "headroom.shutil.get_terminal_size", return_value=size
    ):
        for chunk in chunks:
            s.feed(chunk)
        s.finish()
    return buf.getvalue(), blocks


class TestFenceOpenerSplitAcrossChunks(unittest.TestCase):
    """Regression guard for 98886eb — opener must not flush to prose mid-arrival."""

    def test_opener_split_character_by_character(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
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
        s = CodeBlockStreamer(blocks)
        prose = _feed_all(s, ["```py", "thon\n", "pass\n", "```\n"])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "python")
        self.assertNotIn("`", prose)


class TestInlineBacktickNotHeld(unittest.TestCase):
    def test_single_backtick_at_line_start_streams_through(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
        prose = _feed_all(s, ["`word` more text\n"])
        self.assertEqual(blocks, [])
        self.assertIn("`word`", prose)

    def test_double_backtick_at_line_start_streams_through(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
        prose = _feed_all(s, ["``inline``\n"])
        self.assertEqual(blocks, [])
        self.assertIn("``inline``", prose)


class TestBoldInListStreamsThrough(unittest.TestCase):
    """Regression guard for 443e1aa — bold-in-list must not stall."""

    def test_bold_list_item_not_held(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
        buf = io.StringIO()
        with redirect_stdout(buf):
            # Split after "- **" — partial line that looks like a mixed marker
            s.feed("- **")
            partial = buf.getvalue()
        # Partial content must have been flushed (not held waiting for newline)
        self.assertIn("- **", partial)

    def test_full_bold_list_item_in_prose(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
        prose = _feed_all(s, ["- **bold** item\n"])
        self.assertEqual(blocks, [])
        self.assertIn("**bold**", prose)



class TestTildeFence(unittest.TestCase):
    def test_tilde_fence_captured_as_block(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
        _feed_all(s, ["~~~js\n", "console.log(1)\n", "~~~\n"])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "js")
        self.assertIn("console.log(1)", blocks[0]["code"])


class TestUnclosedFenceOnFinish(unittest.TestCase):
    def test_unclosed_fence_still_captured(self):
        blocks: list[dict] = []
        s = CodeBlockStreamer(blocks)
        _feed_all(s, ["```python\n", "half\n"])  # no closing fence
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lang"], "python")
        self.assertIn("half", blocks[0]["code"])


class TestMultipleBlocksAccumulate(unittest.TestCase):
    def test_blocks_indexed_from_existing_length(self):
        existing = [{"lang": "text", "code": "prior"}]
        s = CodeBlockStreamer(existing)
        _feed_all(s, [
            "```go\nfunc a() {}\n```\n",
            "prose between\n",
            "```py\nx=1\n```\n",
        ])
        self.assertEqual(len(existing), 3)
        self.assertEqual(existing[1]["lang"], "go")
        self.assertEqual(existing[2]["lang"], "py")


class TestDisplayWidth(unittest.TestCase):
    def test_ascii_matches_len(self):
        self.assertEqual(_display_width("hello"), 5)
        self.assertEqual(_display_width(""), 0)

    def test_cjk_glyph_is_double_width(self):
        self.assertEqual(_display_width("日"), 2)
        self.assertEqual(_display_width("日本語"), 6)

    def test_combining_marks_are_zero_width(self):
        # "e" + combining acute accent
        self.assertEqual(_display_width("e\u0301"), 1)
        # zero-width joiner
        self.assertEqual(_display_width("a\u200db"), 2)


class TestWrapWrite(unittest.TestCase):
    def _run(self, text: str, cols: int, col: int = 0, word_buf: str = "") -> tuple[str, int, str]:
        size = os.terminal_size((cols, 24))
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch(
            "headroom.shutil.get_terminal_size", return_value=size
        ):
            new_col, new_word = _wrap_write(text, col, word_buf, enabled=True)
        return buf.getvalue(), new_col, new_word

    def test_wraps_on_whitespace_never_midword(self):
        # cols=20, limit=19. "hello world foo bar baz qux" should break on a
        # space, never inside "world" or "baz".
        out, _, word = self._run("hello world foo bar baz qux\n", cols=20)
        for line in out.split("\n"):
            # Every non-empty line must not exceed limit, unless it's a single
            # oversized word (not the case for this input).
            self.assertLessEqual(_display_width(line), 20)
        self.assertEqual(word, "")
        self.assertNotIn("wor\nld", out)
        self.assertNotIn("ba\nz", out)

    def test_long_token_overflows_rather_than_splitting(self):
        # Single word wider than the terminal stays intact on its own line.
        url = "https://example.com/a/very/long/url/that/exceeds/the/width"
        out, _, _ = self._run(url + "\n", cols=20)
        # The URL appears unbroken somewhere in the output.
        self.assertIn(url, out)

    def test_explicit_newline_resets_column(self):
        out, col, _ = self._run("short\nother\n", cols=80)
        self.assertEqual(out, "short\nother\n")
        self.assertEqual(col, 0)

    def test_piece_boundary_inside_word_preserved(self):
        # Feeding a word in two halves across calls keeps the word whole.
        size = os.terminal_size((80, 24))
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch(
            "headroom.shutil.get_terminal_size", return_value=size
        ):
            col, word = _wrap_write("and the qu", 0, "", enabled=True)
            col, word = _wrap_write("ick brown\n", col, word, enabled=True)
        self.assertIn("quick", buf.getvalue())
        self.assertNotIn("qu\nick", buf.getvalue())
        self.assertNotIn("qu ick", buf.getvalue())

    def test_margin_boundary_word_fits(self):
        # cols=12, limit=11. "hello abcd" spans 5+1+4=10 cells — fits on one
        # line with no wrap. Any text after the word stays on that line.
        size = os.terminal_size((12, 24))
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch(
            "headroom.shutil.get_terminal_size", return_value=size
        ):
            col, word = _wrap_write("hello abcd\n", 0, "", enabled=True)
        self.assertEqual(buf.getvalue(), "hello abcd\n")

    def test_margin_boundary_word_just_over(self):
        # cols=10, limit=9. Start at col=5, emit a 5-cell word: col+w=10
        # > 9, so pre-wrap to a new line.
        size = os.terminal_size((10, 24))
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch(
            "headroom.shutil.get_terminal_size", return_value=size
        ):
            col, word = _wrap_write("short ", 0, "", enabled=True)
            # col=6 now. "abcd" (4 cells) → 6+4=10 > 9 → wrap.
            col, word = _wrap_write("abcd ", col, word, enabled=True)
        # "abcd" starts on a new line after the wrap.
        lines = buf.getvalue().split("\n")
        self.assertEqual(lines[0].rstrip(), "short")
        self.assertTrue(lines[1].startswith("abcd"))

    def test_cjk_wraps_on_display_width(self):
        # Five double-width glyphs = 10 cells. cols=8 (limit=7) forces wrap
        # somewhere in the middle, on a glyph boundary (which is also a
        # "word" boundary since there's no whitespace).
        glyphs = "日本語日本"  # 10 cells total
        # Need whitespace to trigger wrap decisions; insert spaces.
        out, _, _ = self._run("日本 語日 本\n", cols=8)
        # Each line under the limit (8 cells), no mid-glyph splits.
        for line in out.split("\n"):
            self.assertLessEqual(_display_width(line), 8)

    def test_disabled_is_passthrough(self):
        # When enabled=False, text hits stdout verbatim and state is unchanged.
        buf = io.StringIO()
        with redirect_stdout(buf):
            col, word = _wrap_write("hello world\n", 0, "", enabled=False)
        self.assertEqual(buf.getvalue(), "hello world\n")
        self.assertEqual((col, word), (0, ""))


class TestStreamerWrapIntegration(unittest.TestCase):
    def test_long_prose_wraps_at_terminal_width(self):
        sentence = "the quick brown fox jumps over the lazy dog\n"
        out, blocks = _feed_wrapped([sentence], cols=20)
        self.assertEqual(blocks, [])
        for line in out.split("\n"):
            self.assertLessEqual(_display_width(line), 20)

    def test_fence_open_flushes_pending_word(self):
        # Stream: prose partial (buffers "is" in word_buf) then fence open.
        # Defensive flush should emit "is" before entering code mode.
        # (Hitting this requires constructing the split carefully: a chunk
        # with no trailing whitespace followed by a chunk starting with \n
        # then fence.)
        out, blocks = _feed_wrapped(
            ["Here is", "\n", "```py\n", "x\n", "```\n"], cols=80
        )
        self.assertEqual(len(blocks), 1)
        self.assertIn("is", out)
        self.assertNotIn("`", out)

    def test_finish_flushes_trailing_word(self):
        # Stream ends mid-word with no newline — word_buf must flush on finish.
        out, _ = _feed_wrapped(["hello world-no-trailing-nl"], cols=80)
        self.assertIn("hello", out)
        self.assertIn("world-no-trailing-nl", out)

    def test_piece_boundary_inside_word(self):
        out, _ = _feed_wrapped(["and the qu", "ick brown fox\n"], cols=80)
        self.assertIn("quick", out)
        self.assertNotIn("qu ick", out)

    def test_non_tty_passthrough_byte_identical(self):
        # Default streamer (stdout is StringIO → isatty False) passes bytes
        # through unchanged. Same input run in both modes should match on
        # the prose path when _wrap_enabled is False.
        s = CodeBlockStreamer([])
        self.assertFalse(s._wrap_enabled)
        out = _feed_all(s, ["a long line that is not wrapped in non-tty mode\n"])
        self.assertEqual(out, "a long line that is not wrapped in non-tty mode\n")


def _feed_tty(chunks: list[str], cols: int = 120) -> tuple[str, list[dict]]:
    """Feed chunks through a TTY-mode streamer (wrap enabled, wide terminal)."""
    blocks: list[dict] = []
    s = CodeBlockStreamer(blocks)
    s._wrap_enabled = True
    size = os.terminal_size((cols, 24))
    buf = io.StringIO()
    with redirect_stdout(buf), mock.patch(
        "headroom.shutil.get_terminal_size", return_value=size
    ):
        for chunk in chunks:
            s.feed(chunk)
        s.finish()
    return buf.getvalue(), blocks


class TestHeaders(unittest.TestCase):
    def test_h1_renders_bold_no_hash(self):
        out, _ = _feed_tty(["# Hello World\n"])
        self.assertEqual(out, f"{BOLD}{CYAN}Hello World{RESET}\n")

    def test_h2_renders_bold(self):
        out, _ = _feed_tty(["## Sub heading\n"])
        self.assertEqual(out, f"{BOLD}{CYAN}Sub heading{RESET}\n")

    def test_h6_renders_bold(self):
        out, _ = _feed_tty(["###### Deep\n"])
        self.assertEqual(out, f"{BOLD}{CYAN}Deep{RESET}\n")

    def test_no_space_not_a_header(self):
        out, _ = _feed_tty(["#nospace\n"])
        self.assertEqual(out, "#nospace\n")

    def test_non_tty_header_literal(self):
        s = CodeBlockStreamer([])
        self.assertFalse(s._wrap_enabled)
        out = _feed_all(s, ["# Header\n"])
        self.assertEqual(out, "# Header\n")

    def test_header_inside_code_block_not_styled(self):
        out, blocks = _feed_tty(["```python\n", "# comment\n", "```\n"])
        self.assertEqual(len(blocks), 1)
        self.assertNotIn(BOLD, out)

    def test_header_preceded_by_prose(self):
        out, _ = _feed_tty(["Some prose\n", "# Title\n"])
        self.assertIn(f"{BOLD}{CYAN}Title{RESET}", out)
        self.assertIn("Some prose", out)


class TestBold(unittest.TestCase):
    def test_bold_inline(self):
        out, _ = _feed_tty(["Hello **world** today\n"])
        self.assertIn(f"{BOLD}world{RESET}", out)
        self.assertIn("Hello ", out)
        self.assertIn(" today", out)

    def test_unclosed_bold_literal(self):
        out, _ = _feed_tty(["**unclosed bold\n"])
        self.assertEqual(out, "**unclosed bold\n")

    def test_cross_line_bold_literal(self):
        out, _ = _feed_tty(["**bold with\n", "newline**\n"])
        self.assertNotIn(BOLD, out)
        self.assertIn("**bold with", out)
        self.assertIn("newline**", out)

    def test_non_tty_bold_literal(self):
        s = CodeBlockStreamer([])
        self.assertFalse(s._wrap_enabled)
        out = _feed_all(s, ["Hello **world** today\n"])
        self.assertEqual(out, "Hello **world** today\n")

    def test_bold_inside_code_block_not_styled(self):
        out, blocks = _feed_tty(["```\n", "**stars**\n", "```\n"])
        self.assertEqual(len(blocks), 1)
        self.assertNotIn(BOLD, out)

    def test_wrap_math_unaffected_by_bold(self):
        # Bold spans must not shift wrap column — proves commit 1 escape-width fix.
        word = "magnificent"
        plain_line = "The " + word + " fox jumps over the lazy dog today\n"
        bold_line = "The **" + word + "** fox jumps over the lazy dog today\n"
        plain_out, _ = _feed_tty([plain_line], cols=20)
        bold_out, _ = _feed_tty([bold_line], cols=20)
        import re as _re
        stripped = _re.sub(r"\x1b\[[^@-~]*[@-~]", "", bold_out)
        for line in stripped.split("\n"):
            self.assertLessEqual(len(line), 20)
        self.assertEqual(plain_out.strip(), stripped.strip())


class TestItalic(unittest.TestCase):
    def test_italic_inline(self):
        out, _ = _feed_tty(["Hello *world* today\n"])
        self.assertIn(f"{ITALIC}world{RESET}", out)
        self.assertIn("Hello ", out)
        self.assertIn(" today", out)
        self.assertNotIn("*", out)

    def test_parenthesized_narration(self):
        out, _ = _feed_tty(["(*I can't stop thinking*)\n"])
        self.assertIn(f"{ITALIC}I can't stop thinking{RESET}", out)
        self.assertIn("(", out)
        self.assertIn(")", out)
        self.assertNotIn("*", out)

    def test_bullet_at_line_start_literal(self):
        out, _ = _feed_tty(["* item one\n"])
        self.assertEqual(out, "* item one\n")

    def test_bullet_multi_space_literal(self):
        out, _ = _feed_tty(["*   item\n"])
        self.assertEqual(out, "*   item\n")

    def test_horizontal_rule_literal(self):
        out, _ = _feed_tty(["* * *\n"])
        self.assertEqual(out, "* * *\n")

    def test_multiplication_literal(self):
        out, _ = _feed_tty(["area = 2 * 3 = 6 units\n"])
        self.assertEqual(out, "area = 2 * 3 = 6 units\n")
        self.assertNotIn(ITALIC, out)

    def test_unclosed_italic_literal(self):
        out, _ = _feed_tty(["*unclosed italic on this line\n"])
        self.assertEqual(out, "*unclosed italic on this line\n")

    def test_cross_line_italic_literal(self):
        out, _ = _feed_tty(["*line\n", "break*\n"])
        self.assertNotIn(ITALIC, out)
        self.assertIn("*line", out)
        self.assertIn("break*", out)

    def test_bold_alone_no_italic(self):
        out, _ = _feed_tty(["Hello **world** today\n"])
        self.assertIn(f"{BOLD}world{RESET}", out)
        self.assertNotIn(ITALIC, out)

    def test_triple_star_bold_italic(self):
        out, _ = _feed_tty(["A ***both*** word\n"])
        # Bold eats outer pair (starting at offset 1), italic wraps the remainder.
        self.assertIn(BOLD, out)
        self.assertIn(ITALIC, out)
        self.assertIn("both", out)
        self.assertNotIn("*", out)

    def test_italic_inside_code_block_not_styled(self):
        out, blocks = _feed_tty(["```\n", "*italic*\n", "```\n"])
        self.assertEqual(len(blocks), 1)
        self.assertNotIn(ITALIC, out)

    def test_non_tty_italic_literal(self):
        s = CodeBlockStreamer([])
        self.assertFalse(s._wrap_enabled)
        out = _feed_all(s, ["Hello *world* today\n"])
        self.assertEqual(out, "Hello *world* today\n")

    def test_wrap_math_unaffected_by_italic(self):
        word = "magnificent"
        plain_line = "The " + word + " fox jumps over the lazy dog today\n"
        italic_line = "The *" + word + "* fox jumps over the lazy dog today\n"
        plain_out, _ = _feed_tty([plain_line], cols=20)
        italic_out, _ = _feed_tty([italic_line], cols=20)
        import re as _re
        stripped = _re.sub(r"\x1b\[[^@-~]*[@-~]", "", italic_out)
        for line in stripped.split("\n"):
            self.assertLessEqual(len(line), 20)
        self.assertEqual(plain_out.strip(), stripped.strip())


class TestStreamedChunks(unittest.TestCase):
    """Feed() partial-emission path must hold markdown triggers so
    _handle_line sees the full line once terminated."""

    def test_header_arriving_in_fragments(self):
        out, _ = _feed_tty(["# ", "Classic ", "Fluffy ", "Pancakes\n"])
        self.assertEqual(out, f"{BOLD}{CYAN}Classic Fluffy Pancakes{RESET}\n")

    def test_header_hash_byte_split(self):
        out, _ = _feed_tty(["#", " Title\n"])
        self.assertEqual(out, f"{BOLD}{CYAN}Title{RESET}\n")

    def test_bold_arriving_in_fragments(self):
        out, _ = _feed_tty(["Hello ", "**wor", "ld** ", "today\n"])
        self.assertIn(f"{BOLD}world{RESET}", out)
        self.assertIn("Hello ", out)
        self.assertIn(" today", out)
        # No literal `**` should leak to stdout.
        self.assertNotIn("**", out)

    def test_bold_star_byte_split(self):
        # Single `*` arrives alone — must be held until we know if it grows.
        out, _ = _feed_tty(["Hello ", "*", "*world*", "* done\n"])
        self.assertIn(f"{BOLD}world{RESET}", out)
        self.assertNotIn("**", out)

    def test_italic_arriving_in_fragments(self):
        # Italic opener must be held until the closing `*` lands, otherwise
        # the `*word*` streams out literal during partial emission.
        out, _ = _feed_tty(["Hello ", "*wor", "ld*", " today\n"])
        self.assertIn(f"{ITALIC}world{RESET}", out)
        self.assertNotIn("*", out)

    def test_italic_star_byte_split(self):
        out, _ = _feed_tty(["Hello ", "*", "world", "*", " done\n"])
        self.assertIn(f"{ITALIC}world{RESET}", out)
        self.assertNotIn("*", out)

    def test_italic_chunked_realistic(self):
        # Ollama-style token stream: the lived failure case.
        out, _ = _feed_tty(
            ["Silver ", "light ", "*dr", "ips*", " from ", "the moon\n"]
        )
        self.assertIn(f"{ITALIC}drips{RESET}", out)
        self.assertNotIn("*", out)

    def test_single_star_mid_prose_emits_literally(self):
        # Lone `*` (not part of `**`) should pass through once we know.
        out, _ = _feed_tty(["a * b\n"])
        self.assertEqual(out, "a * b\n")

    def test_header_after_prose_line(self):
        out, _ = _feed_tty(["First line\n", "# ", "Title\n"])
        self.assertIn("First line\n", out)
        self.assertIn(f"{BOLD}{CYAN}Title{RESET}", out)

    def test_unclosed_bold_fragmented_stays_literal(self):
        out, _ = _feed_tty(["Hello ", "**never ", "closes\n"])
        self.assertEqual(out, "Hello **never closes\n")


class TestNoColor(unittest.TestCase):
    def _run_no_color(self, chunks: list[str]) -> str:
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            importlib.reload(_hm)
            blocks: list[dict] = []
            s = _hm.CodeBlockStreamer(blocks)
            s._wrap_enabled = True
            size = os.terminal_size((120, 24))
            buf = io.StringIO()
            with redirect_stdout(buf), mock.patch(
                "headroom.shutil.get_terminal_size", return_value=size
            ):
                for chunk in chunks:
                    s.feed(chunk)
                s.finish()
            out = buf.getvalue()
        importlib.reload(_hm)
        return out

    def test_header_no_escapes(self):
        out = self._run_no_color(["# Title\n"])
        self.assertNotIn("\x1b", out)
        self.assertIn("Title", out)

    def test_bold_no_escapes(self):
        out = self._run_no_color(["Hello **world** today\n"])
        self.assertNotIn("\x1b", out)
        self.assertIn("world", out)

    def test_italic_no_escapes(self):
        out = self._run_no_color(["Hello *world* today\n"])
        self.assertNotIn("\x1b", out)
        self.assertIn("world", out)


class TestDisplayWidth(unittest.TestCase):
    def test_plain_ascii(self):
        self.assertEqual(_display_width("plain"), 5)

    def test_bold_escape_stripped(self):
        self.assertEqual(_display_width("\x1b[1mhi\x1b[0m"), 2)

    def test_empty_escape_pair(self):
        self.assertEqual(_display_width("\x1b[1m\x1b[0m"), 0)

    def test_inline_color_escape(self):
        self.assertEqual(_display_width("a\x1b[31mb\x1b[0mc"), 3)


class TestLatexSymbols(unittest.TestCase):
    def test_rightarrow_converts(self):
        out, _ = _feed_tty(["$\\rightarrow$\n"])
        self.assertEqual(out, "→\n")

    def test_to_converts(self):
        out, _ = _feed_tty(["$\\to$\n"])
        self.assertEqual(out, "→\n")

    def test_leftarrow_converts(self):
        out, _ = _feed_tty(["$\\leftarrow$\n"])
        self.assertEqual(out, "←\n")

    def test_rightarrow_capital(self):
        out, _ = _feed_tty(["$\\Rightarrow$\n"])
        self.assertEqual(out, "⇒\n")

    def test_mapsto_converts(self):
        out, _ = _feed_tty(["$\\mapsto$\n"])
        self.assertEqual(out, "↦\n")

    def test_text_wrapper_stripped(self):
        out, _ = _feed_tty(["$\\text{Eye} \\rightarrow \\text{Mouth}$\n"])
        self.assertEqual(out, "Eye → Mouth\n")

    def test_triangle_gaze(self):
        line = "$\\text{Eye} \\rightarrow \\text{Eye} \\rightarrow \\text{Mouth} \\rightarrow \\text{Eye}$\n"
        out, _ = _feed_tty([line])
        self.assertEqual(out, "Eye → Eye → Mouth → Eye\n")

    def test_multiple_arrows_one_span(self):
        out, _ = _feed_tty(["$A \\to B \\to C$\n"])
        self.assertEqual(out, "A → B → C\n")

    def test_inside_prose(self):
        out, _ = _feed_tty(["First $\\rightarrow$ second.\n"])
        self.assertEqual(out, "First → second.\n")

    def test_equation_not_touched(self):
        out, _ = _feed_tty(["$x = \\frac{1}{2}$\n"])
        self.assertEqual(out, "$x = \\frac{1}{2}$\n")

    def test_sum_not_touched(self):
        out, _ = _feed_tty(["$\\sum_{i=0}^n i$\n"])
        self.assertEqual(out, "$\\sum_{i=0}^n i$\n")

    def test_matrix_not_touched(self):
        out, _ = _feed_tty(["$\\begin{pmatrix}a & b\\end{pmatrix}$\n"])
        self.assertEqual(out, "$\\begin{pmatrix}a & b\\end{pmatrix}$\n")

    def test_mathbb_not_touched(self):
        out, _ = _feed_tty(["$\\forall x \\in \\mathbb{R}$\n"])
        self.assertEqual(out, "$\\forall x \\in \\mathbb{R}$\n")

    def test_unknown_command_not_touched(self):
        out, _ = _feed_tty(["$\\unknowncmd$\n"])
        self.assertEqual(out, "$\\unknowncmd$\n")

    def test_price_not_touched(self):
        out, _ = _feed_tty(["Cost is $5 and $10.\n"])
        self.assertEqual(out, "Cost is $5 and $10.\n")

    def test_shell_var_not_touched(self):
        out, _ = _feed_tty(["Use $PATH to find it.\n"])
        self.assertEqual(out, "Use $PATH to find it.\n")

    def test_display_math_untouched(self):
        out, _ = _feed_tty(["$$x + y$$\n"])
        self.assertEqual(out, "$$x + y$$\n")

    def test_streaming_char_by_char(self):
        chars = list("$\\rightarrow$\n")
        out, _ = _feed_tty(chars)
        self.assertEqual(out, "→\n")
        self.assertNotIn("$", out)
        self.assertNotIn("\\", out)

    def test_streaming_split_after_dollar(self):
        out, _ = _feed_tty(["$", "\\rightarrow$", "\n"])
        self.assertEqual(out, "→\n")

    def test_streaming_split_mid_command(self):
        out, _ = _feed_tty(["$\\rig", "htarrow$\n"])
        self.assertEqual(out, "→\n")

    def test_streaming_dollar_then_not_latex(self):
        out, _ = _feed_tty(["cost $", "5 today\n"])
        self.assertEqual(out, "cost $5 today\n")

    def test_non_tty_literal(self):
        s = CodeBlockStreamer([])
        self.assertFalse(s._wrap_enabled)
        out = _feed_all(s, ["$\\rightarrow$\n"])
        self.assertEqual(out, "$\\rightarrow$\n")

    def test_inside_code_block_literal(self):
        out, blocks = _feed_tty(["```\n", "$\\rightarrow$\n", "```\n"])
        self.assertEqual(len(blocks), 1)
        self.assertIn("$\\rightarrow$", blocks[0]["code"])
        self.assertNotIn("→", out)

    def test_bold_and_latex_same_line(self):
        out, _ = _feed_tty(["**Eye** $\\rightarrow$ **Mouth**\n"])
        self.assertIn(f"{BOLD}Eye{RESET}", out)
        self.assertIn(f"{BOLD}Mouth{RESET}", out)
        self.assertIn("→", out)
        self.assertNotIn("$", out)

    def test_unclosed_dollar_emits_literal(self):
        out, _ = _feed_tty(["a $\\rightarrow with no close\n"])
        self.assertEqual(out, "a $\\rightarrow with no close\n")

    def test_two_spans_one_line(self):
        out, _ = _feed_tty(["$\\rightarrow$ and $\\leftarrow$\n"])
        self.assertEqual(out, "→ and ←\n")


if __name__ == "__main__":
    unittest.main()
