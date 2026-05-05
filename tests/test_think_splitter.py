"""Unit tests for _ThinkSplitter."""

import pytest
from headroom import _ThinkSplitter


def collect(splitter, *pieces, flush=True):
    """Feed pieces into splitter and return aggregated (kind, text) list."""
    out = []
    for p in pieces:
        out.extend(splitter.feed(p))
    if flush:
        out.extend(splitter.flush())
    return out


def merge(chunks):
    """Merge adjacent same-kind chunks so tests can be written concisely."""
    result = []
    for kind, text in chunks:
        if result and result[-1][0] == kind:
            result[-1] = (kind, result[-1][1] + text)
        else:
            result.append((kind, text))
    return result


# ── whole-tag, single feed ───────────────────────────────────────────────────

def test_whole_tag_single_feed():
    out = merge(collect(_ThinkSplitter(), "<think>foo</think>bar"))
    assert out == [("thinking", "foo"), ("content", "bar")]


def test_no_tags():
    out = collect(_ThinkSplitter(), "plain content")
    assert out == [("content", "plain content")]


def test_open_tag_at_start_no_trailing_content():
    out = merge(collect(_ThinkSplitter(), "<think>foo</think>"))
    assert out == [("thinking", "foo")]


def test_multiple_think_blocks():
    out = merge(collect(_ThinkSplitter(), "<think>a</think>b<think>c</think>d"))
    assert out == [
        ("thinking", "a"),
        ("content", "b"),
        ("thinking", "c"),
        ("content", "d"),
    ]


# ── split open tag across feeds ──────────────────────────────────────────────

def test_open_tag_split_across_feeds():
    out = merge(collect(_ThinkSplitter(), "<thi", "nk>foo</think>bar"))
    assert out == [("thinking", "foo"), ("content", "bar")]


def test_open_tag_split_at_every_boundary():
    tag = "<think>foo</think>bar"
    for split in range(1, len(tag)):
        s = _ThinkSplitter()
        out = merge(collect(s, tag[:split], tag[split:]))
        assert out == [("thinking", "foo"), ("content", "bar")], f"split at {split}"


# ── split close tag across feeds ─────────────────────────────────────────────

def test_close_tag_split_across_feeds():
    out = merge(collect(_ThinkSplitter(), "<think>foo</thi", "nk>bar"))
    assert out == [("thinking", "foo"), ("content", "bar")]


# ── bare < in prose ───────────────────────────────────────────────────────────

def test_bare_lt_in_prose():
    out = merge(collect(_ThinkSplitter(), "if x < 10 then <think>r</think>ok"))
    assert out == [
        ("content", "if x < 10 then "),
        ("thinking", "r"),
        ("content", "ok"),
    ]


def test_bare_lt_not_followed_by_think():
    out = collect(_ThinkSplitter(), "a<b>c")
    assert merge(out) == [("content", "a<b>c")]


# ── bare </ in thinking ───────────────────────────────────────────────────────

def test_bare_close_slash_in_thinking():
    out = merge(collect(_ThinkSplitter(), "<think>x </y> z</think>q"))
    assert out == [("thinking", "x </y> z"), ("content", "q")]


# ── unclosed / flush ─────────────────────────────────────────────────────────

def test_unclosed_open_at_flush():
    # "incomplete" is emitted by feed(); flush() drains an empty buf.
    out = collect(_ThinkSplitter(), "<think>incomplete")
    assert merge(out) == [("thinking", "incomplete")]


def test_held_buffer_flushed_as_content():
    s = _ThinkSplitter()
    list(s.feed("<thi"))  # consumed, held in buf
    out = list(s.flush())
    assert merge(out) == [("content", "<thi")]


def test_empty_flush_produces_nothing():
    s = _ThinkSplitter()
    assert list(s.flush()) == []


# ── nested-ish ───────────────────────────────────────────────────────────────

def test_nested_think_tags():
    # First </think> closes the block; inner <think> is just content
    out = merge(collect(_ThinkSplitter(), "<think>a<think>b</think>c"))
    # After first </think>, "c" is content
    assert out == [("thinking", "a<think>b"), ("content", "c")]


# ── char-by-char stress test ──────────────────────────────────────────────────

def test_char_by_char_matches_bulk():
    full = "<think>foo</think>bar<think>baz</think>qux"
    bulk = merge(collect(_ThinkSplitter(), full))

    s = _ThinkSplitter()
    char_out = merge(collect(s, *list(full)))

    assert bulk == char_out
