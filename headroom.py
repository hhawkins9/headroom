#!/usr/bin/env python3
"""
headroom — a terminal chat client for Ollama, with context telemetry.

Single-file. Requires prompt_toolkit for paste-aware input. See README.md for details.
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import http.client
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent, Completer, Completion, WordCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.shortcuts import clear as _pt_clear
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax

# ---------- constants ----------

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_MODEL = "gemma4:31b"  # used only as the parse_args help string fallback

# Per-model request defaults. Worked around for two open Ollama bugs:
#   - ollama/ollama#15350: FA hangs on gemma4:31b Dense at ~3-4K+ prompt eval
#   - ollama/ollama#15368: same hang on Apple Silicon; gemma4:26b MoE OK
# Resolution: exact name → /api/show parent_model → DEFAULT_MODEL_CONFIG.
# Custom modelfiles `FROM` a known base inherit the parent's config without a
# separate entry. Update here when upstream fixes land.
MODEL_CONFIG: dict[str, dict[str, Any]] = {
    "gemma4:26b": {
        "options": {"flash_attention": True},
        "think": True,
    },
    "gemma4:31b": {
        "options": {"flash_attention": False},  # FA hang: ollama#15350, #15368
        "think": False,                          # no thinking tax without FA
    },
}
DEFAULT_MODEL_CONFIG: dict[str, Any] = {"options": {}, "think": None}

CONFIG_DIR = Path.home() / ".config" / "headroom"
CONFIG_FILE = CONFIG_DIR / "config.json"
CONVERSATIONS_DIR = CONFIG_DIR / "conversations"
SAVE_SCHEMA_VERSION = 1

# ANSI colors for the status line and streaming paths.
# Rich (used for code panels and the gutter) honors NO_COLOR automatically.
# Strip these manually so non-Rich messages also go plain when NO_COLOR is set.
DIM = "\033[2m"
ITALIC = "\033[3m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
BOLD = "\033[1m"
RESET = "\033[0m"
if os.environ.get("NO_COLOR"):
    DIM = ITALIC = YELLOW = RED = CYAN = BOLD = RESET = ""

# ---------- sanitization ----------

_CONTROL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"              # CSI (most ANSI sequences)
    r"|\x1b\][^\x07]*(?:\x07|\x1b\\)"       # OSC (hyperlinks, titles)
    r"|\x1b[@-Z\\-_]"                        # other ESC sequences
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"   # C0 minus \t \n \r
    r"|[\x80-\x9f]",                         # C1
)


def _strip_controls(s: str) -> str:
    return _CONTROL_RE.sub("", s)

_HEADER_RE = re.compile(r"^(#{1,6})\s+(.*)")
_BOLD_RE = re.compile(r"\*\*([^*\n]+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")

# Category-5 LaTeX only: relational/mapping symbols that render cleanly as
# Unicode in a monospace terminal. Equations, matrices, etc. stay raw — see
# plans/shipped/latex-symbols.md for the scoping rationale.
_LATEX_SPAN_RE = re.compile(r"\$([^$\n]+?)\$")
_LATEX_TEXT_RE = re.compile(r"\\text\{([^{}]*)\}")
_LATEX_SYMBOLS = {
    r"\to":             "→",
    r"\rightarrow":     "→",
    r"\leftarrow":      "←",
    r"\leftrightarrow": "↔",
    r"\Rightarrow":     "⇒",
    r"\Leftarrow":      "⇐",
    r"\Leftrightarrow": "⇔",
    r"\mapsto":         "↦",
}
# Presence of any marker → span is structural math, leave raw.
_LATEX_SKIP_MARKERS = (
    r"\frac", r"\sqrt", r"\begin", r"\displaystyle",
    r"\sum", r"\int", r"\prod", r"\lim",
    r"\mathbb", r"\mathcal", r"\mathrm",
    "^", "_",
)


def _latex_replace(match: "re.Match[str]") -> str:
    body = match.group(1)
    if "\\" not in body:
        return match.group(0)
    if any(marker in body for marker in _LATEX_SKIP_MARKERS):
        return match.group(0)
    out = _LATEX_TEXT_RE.sub(r"\1", body)
    for cmd in sorted(_LATEX_SYMBOLS, key=len, reverse=True):
        out = out.replace(cmd, _LATEX_SYMBOLS[cmd])
    if "\\" in out:
        return match.group(0)
    return out

# Unconditionally reset terminal reporting modes on exit. Libraries in the
# stack (prompt_toolkit, Rich Live alt-screen) can leave focus reporting
# (\033[?1004h) or mouse tracking enabled if teardown is skipped — SIGTERM,
# SIGHUP, closed terminal tab — which makes the shell echo escape bytes as
# keystrokes and breaks scrollback/selection. SIGINT is deliberately not
# trapped; prompt_toolkit and stream_chat manage Ctrl+C.
_TERMINAL_RESET = (
    "\033[?1004l"   # focus reporting off
    "\033[?1000l"   # X10 mouse off
    "\033[?1002l"   # cell-motion mouse off
    "\033[?1003l"   # all-motion mouse off
    "\033[?1006l"   # SGR mouse encoding off
    "\033[?1049l"   # exit alt-screen
)


def _restore_terminal() -> None:
    try:
        sys.stdout.write(_TERMINAL_RESET)
        sys.stdout.flush()
    except Exception:
        pass


atexit.register(_restore_terminal)


def _handle_fatal_signal(signum: int, _frame: Any) -> None:
    _restore_terminal()
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


for _sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
    try:
        signal.signal(_sig, _handle_fatal_signal)
    except (ValueError, OSError):
        pass

# Shared Rich console for rendering code blocks. soft_wrap avoids surprise
# line truncation; panels manage their own width.
_console = Console(soft_wrap=True, highlight=False)

SLASH_COMMANDS = [
    "/help", "/h", "/info",
    "/save", "/sv", "/load", "/ld", "/copy", "/cp", "/think", "/think-show", "/ts",
    "/model", "/m", "/models", "/exit", "/bye",
]


class _SlashCompleter(Completer):
    """Complete slash commands only when the buffer starts with '/'."""

    def __init__(self) -> None:
        self._inner = WordCompleter(SLASH_COMMANDS, ignore_case=True)

    def get_completions(self, document: Document, complete_event: CompleteEvent):
        if document.text_before_cursor.startswith("/"):
            yield from self._inner.get_completions(document, complete_event)


# ---------- state ----------


@dataclass
class ChatState:
    """Holds everything the REPL needs to know about the current conversation."""

    model: str
    host: str
    num_ctx: int
    think: bool | None = None  # None = let Ollama decide; False = suppress thinking
    think_display: Literal["hide", "dim", "full"] = "dim"
    messages: list[dict[str, str]] = field(default_factory=list)
    context_tokens: int = 0  # authoritative: last turn's prompt_eval_count + eval_count
    pending_warmup: bool = False  # set after /load; first turn pays a full prompt eval
    # Fenced code blocks extracted from assistant replies this session.
    # Accumulates across turns; indexed from 1 by /copy. Cleared by `clear`
    # and when loading a saved conversation.
    last_blocks: list[dict[str, str]] = field(default_factory=list)
    last_eval_count: int = 0
    last_eval_duration_ns: int = 0
    resolved_model_cfg: dict[str, Any] = field(
        default_factory=lambda: dict(DEFAULT_MODEL_CONFIG)
    )

    def refresh_model_config(self) -> None:
        self.resolved_model_cfg = _resolve_model_config(self.host, self.model)

    def reset(self) -> None:
        """Wipe conversation history and token counter. Used by `clear`."""
        self.messages = []
        self.context_tokens = 0
        self.pending_warmup = False
        self.last_blocks = []
        self.last_eval_count = 0
        self.last_eval_duration_ns = 0


# ---------- spinner ----------

class Spinner:
    _FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._spin, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()

    def _spin(self) -> None:
        for frame in __import__("itertools").cycle(self._FRAMES):
            if self._stop.is_set():
                break
            sys.stdout.write(f"\r{frame}")
            sys.stdout.flush()
            time.sleep(0.08)


# ---------- word wrap ----------


def _display_width(s: str) -> int:
    """Terminal cell width of s. East-asian W/F → 2, combining/zero-width → 0,
    else → 1. ASCII is the common case and short-circuits to len(s)."""
    if "\x1b" in s:
        s = _CONTROL_RE.sub("", s)
    if s.isascii():
        return len(s)
    total = 0
    for ch in s:
        if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            continue
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            total += 2
        else:
            total += 1
    return total


def _wrap_write(
    text: str, col: int, word_buf: str, *, enabled: bool
) -> tuple[int, str]:
    """Word-wrap `text` through stdout, threading (col, word_buf) state.

    Non-whitespace accumulates into word_buf and only emits at the next
    whitespace or newline — so partial tokens arrive at word boundaries
    rather than char boundaries. On whitespace, if the pending word would
    exceed `cols - 1` (safety margin of 1 to dodge terminal off-by-one),
    emit a newline first. Words wider than the terminal overflow (soft
    wrap) and the terminal's char-wrap is the fallback. When `enabled`
    is false, write through unchanged (non-TTY / piped output)."""
    if not enabled:
        if text:
            sys.stdout.write(text)
            sys.stdout.flush()
        return col, word_buf

    cols = shutil.get_terminal_size().columns
    limit = max(1, cols - 1)
    out: list[str] = []

    def emit_word() -> None:
        nonlocal col, word_buf
        if not word_buf:
            return
        w = _display_width(word_buf)
        if col > 0 and col + w > limit:
            out.append("\n")
            col = 0
        out.append(word_buf)
        col += w
        word_buf = ""

    for ch in text:
        if ch == "\n":
            emit_word()
            out.append("\n")
            col = 0
        elif ch == " " or ch == "\t":
            emit_word()
            if col >= limit:
                out.append("\n")
                col = 0
            else:
                out.append(" ")
                col += 1
        else:
            word_buf += ch

    if out:
        sys.stdout.write("".join(out))
        sys.stdout.flush()
    return col, word_buf


# ---------- think-tag splitter ----------


class _ThinkSplitter:
    """Splits a content stream on <think>...</think> tags.

    Holds at most 7 chars of partial-tag prefix between feeds.
    Yields (kind, text) tuples where kind is "thinking" or "content".
    Malformed or nested tags flush as the surrounding kind — no nested-state
    pretzels. Unclosed <think> at flush() drains as "thinking".
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self.in_think = False
        self.buf = ""  # partial "<" or "</" prefix held across chunk boundary

    def feed(self, piece: str) -> Iterator[tuple[str, str]]:
        text = self.buf + piece
        self.buf = ""
        i = 0
        while i < len(text):
            if not self.in_think:
                j = text.find("<", i)
                if j < 0:
                    yield ("content", text[i:])
                    return
                if j > i:
                    yield ("content", text[i:j])
                if len(text) - j < len(self._OPEN):
                    self.buf = text[j:]
                    return
                if text[j : j + len(self._OPEN)] == self._OPEN:
                    self.in_think = True
                    i = j + len(self._OPEN)
                else:
                    yield ("content", "<")
                    i = j + 1
            else:
                j = text.find("</", i)
                if j < 0:
                    # A trailing "<" might be the start of "</think>"; buffer it.
                    tail = text[i:]
                    if tail.endswith("<"):
                        if len(tail) > 1:
                            yield ("thinking", tail[:-1])
                        self.buf = "<"
                    else:
                        yield ("thinking", tail)
                    return
                if j > i:
                    yield ("thinking", text[i:j])
                if len(text) - j < len(self._CLOSE):
                    self.buf = text[j:]
                    return
                if text[j : j + len(self._CLOSE)] == self._CLOSE:
                    self.in_think = False
                    i = j + len(self._CLOSE)
                else:
                    yield ("thinking", "</")
                    i = j + 2

    def flush(self) -> Iterator[tuple[str, str]]:
        """Emit any held buffer at end-of-stream as the surrounding kind."""
        if self.buf:
            kind = "thinking" if self.in_think else "content"
            yield (kind, self.buf)
            self.buf = ""


# ---------- streaming code-block renderer ----------


class CodeBlockStreamer:
    """
    Line-oriented state machine over the streamed assistant content.

    Prose passes through to stdout as it arrives. When a fenced code block
    opens (``` or ~~~ at column 0 of a line), tokens are buffered until the
    matching closing fence, then rendered as a titled Rich Panel with syntax
    highlighting. Each captured block is appended to `blocks` as
    {"lang": str, "code": str} for /copy to retrieve later.
    """

    def __init__(self, blocks: list[dict[str, str]]) -> None:
        self._buf = ""            # unflushed partial line
        self._in_code = False
        self._fence: str | None = None  # "```" or "~~~"
        self._lang = ""
        self._code_lines: list[str] = []
        self.blocks = blocks
        # Word-wrap state for the prose path. Non-TTY (pipes, StringIO in
        # tests) skips the wrap layer — pass-through preserves byte output.
        self._col = 0
        self._word_buf = ""
        self._wrap_enabled = sys.stdout.isatty()

    def _flush_word_buf(self) -> None:
        if self._word_buf:
            sys.stdout.write(self._word_buf)
            sys.stdout.flush()
            self._col += _display_width(self._word_buf)
            self._word_buf = ""

    def feed(self, piece: str) -> None:
        self._buf += piece
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._handle_line(line, terminated=True)
        # When not in a code block, emit any partial trailing text so prose
        # streams word-by-word. But don't emit a partial line that could
        # still resolve into a fence opener — hold it until the newline so
        # the fence detection in _handle_line runs on the complete line.
        if not self._in_code and self._buf and not self._could_be_fence(self._buf):
            n = self._safe_partial_len(self._buf)
            if n > 0:
                self._col, self._word_buf = _wrap_write(
                    self._buf[:n], self._col, self._word_buf, enabled=self._wrap_enabled
                )
                self._buf = self._buf[n:]

    def _safe_partial_len(self, s: str) -> int:
        """Prefix of s safe to stream now. Holds markdown constructs
        (headers at line start, bold spans, category-5 LaTeX spans)
        so _handle_line can style the full line once \\n arrives."""
        if not self._wrap_enabled:
            return len(s)
        # Header candidate: `#` at a fresh visible line start.
        if self._col == 0 and not self._word_buf and s.startswith("#"):
            return 0
        candidates = [len(s)]
        # Bold: hold from the first `**` onward.
        i = s.find("**")
        if i >= 0:
            candidates.append(i)
        # Trailing lone `*` might grow into `**` on the next chunk.
        if s.endswith("*"):
            candidates.append(len(s) - 1)
        # Italic: hold from the first `*` that could open a `*…*` span.
        # Opener guards mirror _ITALIC_RE: not part of `**`, followed by
        # non-space. Without this, `*word*` streams out literal before the
        # closing `*` arrives and _handle_line never gets a chance to style.
        for j, ch in enumerate(s):
            if ch != "*":
                continue
            if (j + 1 < len(s) and s[j + 1] == "*") or (j > 0 and s[j - 1] == "*"):
                continue
            if j + 1 >= len(s):
                break  # trailing lone `*` covered above
            if s[j + 1].isspace():
                continue
            candidates.append(j)
            break
        # LaTeX span: hold from `$\` onward (category-5 candidate).
        i = s.find("$\\")
        if i >= 0:
            candidates.append(i)
        # Trailing `$` might grow into `$\` on the next chunk.
        if s.endswith("$"):
            candidates.append(len(s) - 1)
        return min(candidates)

    @staticmethod
    def _could_be_fence(s: str) -> bool:
        t = s.lstrip()
        if not t:
            return True  # leading whitespace only; a fence could still start
        if t[0] not in ("`", "~"):
            return False
        ch = t[0]
        run = len(t) - len(t.lstrip(ch))
        # Hold if this is a real fence opener (3+ of the same char, possibly
        # followed by a language tag like ```python) — we need the newline
        # before _handle_line can switch into code mode. Also hold while the
        # leading run is still growing with nothing else after it. Only
        # release when we see a non-fence char before hitting 3 (inline code
        # like `word` at line start).
        if run >= 3:
            return True
        return run == len(t)

    def finish(self) -> None:
        # Flush whatever's left at end-of-stream.
        if self._buf:
            self._handle_line(self._buf, terminated=False)
            self._buf = ""
        if self._in_code:
            # Unclosed fence: render what we have so /copy still works.
            self._render_block()
        else:
            # No trailing newline means the last word may still be pending.
            self._flush_word_buf()

    def _handle_line(self, line: str, terminated: bool) -> None:
        stripped = line.lstrip()
        if not self._in_code:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                # Defensive: prior line's \n should have flushed, but catch
                # any orphan word so it lands in prose, not mid-fence.
                self._flush_word_buf()
                self._fence = stripped[:3]
                self._lang = stripped[3:].strip()
                self._in_code = True
                self._code_lines = []
                self._write_status()
                return
            if terminated and self._wrap_enabled:
                m = _HEADER_RE.match(line)
                if m:
                    self._flush_word_buf()
                    if self._col > 0:
                        sys.stdout.write("\n")
                        self._col = 0
                    sys.stdout.write(f"{BOLD}{CYAN}{m.group(2)}{RESET}\n")
                    sys.stdout.flush()
                    return
            if self._wrap_enabled:
                text = _LATEX_SPAN_RE.sub(_latex_replace, line)
                text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", text)
                text = _ITALIC_RE.sub(f"{ITALIC}\\1{RESET}", text)
                text = text + ("\n" if terminated else "")
            else:
                text = line + ("\n" if terminated else "")
            self._col, self._word_buf = _wrap_write(
                text, self._col, self._word_buf, enabled=self._wrap_enabled
            )
            return

        # In a code block.
        if self._fence and stripped.startswith(self._fence):
            self._render_block()
            return
        self._code_lines.append(line)
        self._write_status()

    def _write_status(self) -> None:
        n = len(self.blocks) + 1
        lang = self._lang or "code"
        count = len(self._code_lines)
        noun = "line" if count == 1 else "lines"
        sys.stdout.write(
            f"\r\033[K{DIM}⏳ writing code block [{n}] {lang} · {count} {noun}...{RESET}"
        )
        sys.stdout.flush()

    def _clear_status(self) -> None:
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()

    def _render_block(self) -> None:
        self._clear_status()
        code = "\n".join(self._code_lines)
        n = len(self.blocks) + 1
        self.blocks.append({"lang": self._lang, "code": code})
        label = self._lang or "code"
        title = f"[{n}] {label} · /copy {n}"
        lexer = self._lang or "text"
        try:
            body = Syntax(code, lexer, theme="ansi_dark", word_wrap=True)
        except Exception:
            body = Syntax(code, "text", theme="ansi_dark", word_wrap=True)
        _console.print(Panel(body, title=title, title_align="left"))
        self._in_code = False
        self._fence = None
        self._lang = ""
        self._code_lines = []
        # Panel render ends on a fresh row.
        self._col = 0


# ---------- http helpers ----------


def _http_post(url: str, payload: dict[str, Any], stream: bool = False):
    """POST JSON and return either the parsed response dict or a streaming iterator."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    resp = urllib.request.urlopen(req, timeout=300)
    if stream:
        return resp  # caller iterates over .readline()
    body = resp.read().decode("utf-8")
    return json.loads(body)


def _http_get(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _resolve_model_config(host: str, model: str) -> dict[str, Any]:
    """Return the MODEL_CONFIG entry for model, falling back to its /api/show
    parent_model then DEFAULT_MODEL_CONFIG. Never raises."""
    if model in MODEL_CONFIG:
        return MODEL_CONFIG[model]
    parent = ""
    try:
        info = _http_post(f"{host}/api/show", {"model": model})
        parent = (info.get("details") or {}).get("parent_model", "") or ""
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, json.JSONDecodeError) as e:
        print(
            f"{RED}model config: /api/show failed for {model}: {e}; "
            f"using defaults{RESET}",
            file=sys.stderr,
        )
        return DEFAULT_MODEL_CONFIG
    if parent and parent in MODEL_CONFIG:
        _console.print(
            f"model config: {model} → matched via parent {parent}", style="dim"
        )
        return MODEL_CONFIG[parent]
    _console.print(
        f"model config: no entry for {model} (parent: {parent or 'none'}); using defaults",
        style="dim",
    )
    return DEFAULT_MODEL_CONFIG


def check_ollama_alive(host: str) -> None:
    """Hit /api/version. If this fails, Ollama isn't running — exit with a clear message."""
    try:
        _http_get(f"{host}/api/version")
    except (urllib.error.URLError, ConnectionError) as e:
        print(
            f"Error: couldn't reach Ollama at {host}\n"
            f"  ({e})\n"
            f"  Is `ollama serve` running?",
            file=sys.stderr,
        )
        sys.exit(1)


def _parse_context_window(info: dict) -> int:
    """Extract num_ctx from a /api/show response dict. Falls back to 4096."""
    params_str = info.get("parameters", "") or ""
    match = re.search(r"num_ctx\s+(\d+)", params_str)
    if match:
        return int(match.group(1))

    model_info = info.get("model_info", {}) or {}
    for key, value in model_info.items():
        if key.endswith(".context_length") and isinstance(value, int):
            return value

    return 4096  # Ollama's current default fallback


def get_model_context_window(host: str, model: str) -> int:
    """
    Query /api/show for a model's declared num_ctx. Fall back to 4096 (Ollama's
    global default) if we can't find it. Exits if the model doesn't exist locally.
    """
    try:
        info = _http_post(f"{host}/api/show", {"model": model})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(
                f"Error: model '{model}' not found locally.\n"
                f"  Run `ollama pull {model}` first, or update 'default_model' in {CONFIG_FILE}.",
                file=sys.stderr,
            )
            sys.exit(1)
        raise

    return _parse_context_window(info)


def list_local_models(host: str) -> list[str]:
    """Return sorted model names from GET /api/tags."""
    try:
        data = _http_get(f"{host}/api/tags")
    except (urllib.error.URLError, ConnectionError) as e:
        print(f"{RED}error listing models: {e}{RESET}")
        return []
    return sorted(m["name"] for m in data.get("models", []))


def do_model(state: ChatState, raw_arg: str) -> None:
    name = raw_arg.strip()
    if not name:
        print(f"{BOLD}model{RESET}  {state.model}  ({state.num_ctx:,} ctx)")
        return
    try:
        info = _http_post(f"{state.host}/api/show", {"model": name})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"{RED}model '{name}' not found locally — run `ollama pull {name}` first{RESET}")
        else:
            print(f"{RED}error: {e}{RESET}")
        return
    new_ctx = _parse_context_window(info)
    if state.context_tokens > new_ctx:
        print(
            f"{YELLOW}warning: current conversation uses {state.context_tokens:,} tokens "
            f"but '{name}' has a {new_ctx:,}-token context window — "
            f"the next turn may fail{RESET}"
        )
    state.model = name
    state.num_ctx = new_ctx
    state.refresh_model_config()
    n_msgs = len(state.messages)
    if n_msgs:
        noun = "message" if n_msgs == 1 else "messages"
        carry = f"keeping {n_msgs} {noun} / {state.context_tokens:,} tokens — clear to reset"
        _console.print(f"switched to {name}  ({new_ctx:,} ctx — {carry})", style="dim")
    else:
        _console.print(f"switched to {name}  ({new_ctx:,} ctx)", style="dim")


def do_models(state: ChatState) -> None:
    names = list_local_models(state.host)
    if not names:
        print(f"{DIM}no local models found{RESET}")
        return
    for n in names:
        marker = f"{BOLD}*{RESET} " if n == state.model else "  "
        print(f"{marker}{n}")


# ---------- streaming chat helpers ----------


@dataclass
class _StreamCtx:
    spinner: Any
    wrap_enabled: bool
    first_token: bool = True
    was_thinking: bool = False
    thinking_from_tags: bool = False
    thinking_col: int = 0
    thinking_word_buf: str = ""
    assistant_content: str = ""


def _render_thinking(
    state: ChatState,
    text: str,
    ctx: _StreamCtx,
    from_tags: bool = False,
) -> None:
    if state.think_display == "hide" or state.think is False:
        return
    if not ctx.was_thinking:
        # Defer header / styling until we see non-whitespace. Pure-whitespace
        # thinking envelopes (qwen's "<think>\n\n</think>") produce no output,
        # no separator, no header.
        text = text.lstrip()
        if not text:
            return
    if ctx.first_token:
        ctx.spinner.stop()
        trail = "─" * max(1, _console.width - len(state.model) - 3)
        _console.print(f"{state.model} {trail}", style="dim green")
        ctx.first_token = False
    if not ctx.was_thinking:
        if state.think_display == "dim":
            print(f"{DIM}{ITALIC}", end="", flush=True)
        elif state.think_display == "full" and from_tags:
            sys.stdout.write("<think>")
            sys.stdout.flush()
        ctx.was_thinking = True
        ctx.thinking_from_tags = from_tags
    ctx.thinking_col, ctx.thinking_word_buf = _wrap_write(
        text, ctx.thinking_col, ctx.thinking_word_buf, enabled=ctx.wrap_enabled
    )


def _render_content(
    state: ChatState,
    text: str,
    ctx: _StreamCtx,
    streamer: "CodeBlockStreamer",
) -> None:
    if ctx.first_token:
        ctx.spinner.stop()
        trail = "─" * max(1, _console.width - len(state.model) - 3)
        _console.print(f"{state.model} {trail}", style="dim green")
        ctx.first_token = False
    elif ctx.was_thinking:
        if ctx.thinking_word_buf:
            sys.stdout.write(ctx.thinking_word_buf)
            ctx.thinking_word_buf = ""
        if state.think_display == "dim":
            print(f"{RESET}\n{DIM}---{RESET}\n", flush=True)
        else:  # "full"
            if ctx.thinking_from_tags:
                sys.stdout.write("</think>")
                sys.stdout.flush()
            print(f"\n{DIM}---{RESET}\n", flush=True)
        ctx.was_thinking = False
        ctx.thinking_from_tags = False
        ctx.thinking_col = 0
        # Eat leading whitespace from the first content chunk after thinking
        # (qwen often emits "</think>\n\n<actual response>").
        text = text.lstrip()
        if not text:
            return
    ctx.assistant_content += text
    streamer.feed(text)


# ---------- streaming chat ----------


def stream_chat(state: ChatState, user_message: str) -> None:
    """
    Send the full message history to /api/chat, stream tokens to stdout,
    update state with the assistant's reply and token counts.

    Handles Ctrl+C mid-stream: cancels the stream but keeps whatever
    partial response was received and adds it to history.
    """
    state.messages.append({"role": "user", "content": user_message})
    streamer = CodeBlockStreamer(state.last_blocks)

    model_cfg = state.resolved_model_cfg
    options: dict[str, Any] = {"num_ctx": state.num_ctx}
    for k, v in model_cfg.get("options", {}).items():
        options.setdefault(k, v)  # caller-set keys win

    payload = {
        "model": state.model,
        "messages": state.messages,
        "stream": True,
        "options": options,
    }
    think_val = state.think if state.think is not None else model_cfg.get("think")
    if think_val is not None:
        payload["think"] = think_val

    prompt_eval_count = 0
    eval_count = 0
    eval_duration_ns = 0
    interrupted = False
    spinner = Spinner()

    if state.pending_warmup:
        _console.print(
            "warming up on loaded conversation — first reply may take a while "
            "while the model processes the full history...",
            style="dim",
        )
        state.pending_warmup = False

    try:
        spinner.start()
        resp = _http_post(f"{state.host}/api/chat", payload, stream=True)
    except urllib.error.URLError as e:
        spinner.stop()
        state.messages.pop()
        print(f"\n{RED}Error: request to Ollama failed: {e}{RESET}", file=sys.stderr)
        return

    ctx = _StreamCtx(spinner=spinner, wrap_enabled=sys.stdout.isatty())
    splitter = _ThinkSplitter()
    try:
        for line in resp:
            if not line:
                continue
            try:
                chunk = json.loads(line.decode("utf-8"))
            except json.JSONDecodeError:
                continue

            if "error" in chunk:
                spinner.stop()
                print(f"\n{RED}Ollama error: {chunk['error']}{RESET}", file=sys.stderr)
                state.messages.pop()
                return

            msg = chunk.get("message") or {}

            thought = _strip_controls(msg.get("thinking", ""))
            if thought:
                _render_thinking(state, thought, ctx, from_tags=False)

            piece = _strip_controls(msg.get("content", ""))
            if piece:
                for kind, text in splitter.feed(piece):
                    if kind == "thinking":
                        _render_thinking(state, text, ctx, from_tags=True)
                    else:
                        _render_content(state, text, ctx, streamer)

            if chunk.get("done"):
                prompt_eval_count = chunk.get("prompt_eval_count", 0)
                eval_count = chunk.get("eval_count", 0)
                eval_duration_ns = chunk.get("eval_duration", 0)
                for kind, text in splitter.flush():
                    if kind == "thinking":
                        _render_thinking(state, text, ctx, from_tags=True)
                    else:
                        _render_content(state, text, ctx, streamer)
                break
    except KeyboardInterrupt:
        spinner.stop()
        interrupted = True
        print(f"{RESET}\n{DIM}[interrupted]{RESET}")
    except (urllib.error.URLError, ConnectionError, http.client.IncompleteRead) as e:
        spinner.stop()
        print(f"{RESET}\n{RED}error: stream interrupted: {e}{RESET}", file=sys.stderr)
    finally:
        try:
            resp.close()
        except Exception:
            pass
        streamer.finish()

    assistant_content = ctx.assistant_content

    # Ensure we end on a newline before the status line.
    if assistant_content and not assistant_content.endswith("\n"):
        print()

    if assistant_content:
        state.messages.append({"role": "assistant", "content": assistant_content})

        # Only the final chunk has the counts. If we were interrupted before
        # the done chunk arrived, we don't get authoritative counts — skip the
        # update so we don't lie. Next turn will self-correct.
        if not interrupted:
            state.context_tokens = prompt_eval_count + eval_count
            state.last_eval_count = eval_count
            state.last_eval_duration_ns = eval_duration_ns
    else:
        # Nothing got generated — roll back the user message so history stays clean.
        state.messages.pop()

    if not sys.stdout.isatty():
        print(render_status_line(state))


# ---------- display ----------


def _ctx_bar(pct: float, width: int = 8) -> str:
    """Return a unicode block-element bar for the given percentage (0–100)."""
    blocks = " ▏▎▍▌▋▊▉█"
    filled = pct / 100 * width
    full_cells = int(filled)
    remainder = filled - full_cells
    partial = blocks[round(remainder * 8)]
    empty = width - full_cells - (1 if partial != " " else 0)
    return "█" * full_cells + (partial if partial != " " else "") + "░" * empty


def render_status_line(state: ChatState) -> str:
    used = state.context_tokens
    total = state.num_ctx
    pct = (used / total * 100) if total else 0
    if pct >= 90:
        color = RED
    elif pct >= 70:
        color = YELLOW
    else:
        color = DIM
    bar = _ctx_bar(pct)
    toks_seg = ""
    if state.last_eval_duration_ns > 0 and state.last_eval_count > 0:
        toks_per_sec = state.last_eval_count / (state.last_eval_duration_ns / 1e9)
        toks_seg = f"  ·  {toks_per_sec:.0f} tok/s"
    return f"{color}{bar} {pct:.0f}%  ·  {used:,} / {total:,} tokens{toks_seg}{RESET}"


def render_toolbar(state: ChatState) -> ANSI:
    """Return the context readout as prompt_toolkit ANSI for use as bottom_toolbar."""
    used = state.context_tokens
    total = state.num_ctx
    pct = (used / total * 100) if total else 0
    if pct >= 90:
        color = RED
    elif pct >= 70:
        color = YELLOW
    else:
        color = DIM
    bar = _ctx_bar(pct)
    toks_seg = ""
    if state.last_eval_duration_ns > 0 and state.last_eval_count > 0:
        toks_per_sec = state.last_eval_count / (state.last_eval_duration_ns / 1e9)
        toks_seg = f"  ·  {toks_per_sec:.0f} tok/s"

    cols = shutil.get_terminal_size().columns
    if cols >= 60:
        content = f"{color}{bar} {pct:.0f}%  ·  {used:,} / {total:,} tokens{toks_seg}{RESET}"
    elif cols >= 40:
        content = f"{color}{bar} {pct:.0f}%  ·  {used:,} / {total:,} tokens{RESET}"
    else:
        content = f"{color}{bar} {pct:.0f}%{RESET}"

    rule = f"{DIM}{'─' * cols}{RESET}"
    return ANSI(f"{rule}\n{content}")


def print_info(state: ChatState) -> None:
    think_val = "on" if state.think is True else ("off" if state.think is False else "auto")
    print(f"{BOLD}model{RESET}      {state.model}")
    print(f"{BOLD}host{RESET}       {state.host}")
    print(f"{BOLD}ctx{RESET}        {state.context_tokens:,} / {state.num_ctx:,} tokens")
    print(f"{BOLD}messages{RESET}   {len(state.messages)}")
    print(f"{BOLD}think{RESET}      {think_val}")
    print(f"{BOLD}think-show{RESET} {state.think_display}")


def print_help() -> None:
    print(
        "commands:\n"
        "  /save, /sv <filename> save conversation to ~/.config/headroom/conversations/\n"
        "  /load, /ld [filename] load a saved conversation (no arg lists files)\n"
        "  /copy, /cp <n>        copy code block N from this session\n"
        "  clear                 clear conversation history and token counter\n"
        "  cls                   clear the terminal screen\n"
        "  /think [on|off|auto]  toggle model thinking mid-session\n"
        "  /ts [hide|dim|full]   how chain-of-thought is shown (alias /think-show)\n"
        "  /model, /m [name]     show current model or switch to <name>\n"
        "  /models               list locally available Ollama models\n"
        "  /info                 show model, host, context usage\n"
        "  /help, /h             show this help\n"
        "  /exit, /bye           exit headroom\n"
        "  Ctrl+C                cancel in-flight response / exit at prompt\n"
        "  Ctrl+D                exit"
    )


# ---------- save ----------


def do_save(state: ChatState, raw_name: str) -> None:
    name = raw_name.strip()
    if not name:
        print(f"{RED}usage: /save <filename>{RESET}")
        return
    if "/" in name or "\\" in name or name.startswith("."):
        print(f"{RED}invalid filename (no path separators or leading dots){RESET}")
        return
    if not name.endswith(".json"):
        name += ".json"
    if not state.messages:
        print(f"{DIM}nothing to save (no messages yet){RESET}")
        return

    CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = CONVERSATIONS_DIR / name
    payload = {
        "version": SAVE_SCHEMA_VERSION,
        "model": state.model,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "title": raw_name.strip(),
        "messages": state.messages,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"{DIM}saved {len(state.messages)} messages to {path}{RESET}")


# ---------- load ----------


_VALID_ROLES = {"user", "assistant", "system"}


def do_load(state: ChatState, raw_name: str) -> None:
    name = raw_name.strip()

    # Bare /load: list available files.
    if not name:
        if not CONVERSATIONS_DIR.exists():
            print(f"{DIM}no saved conversations yet{RESET}")
            return
        files = sorted(p.name for p in CONVERSATIONS_DIR.glob("*.json"))
        if not files:
            print(f"{DIM}no saved conversations yet{RESET}")
            return
        print(f"{DIM}saved conversations in {CONVERSATIONS_DIR}:{RESET}")
        for f in files:
            print(f"  {f}")
        return

    if "/" in name or "\\" in name or name.startswith("."):
        print(f"{RED}invalid filename (no path separators or leading dots){RESET}")
        return
    if not name.endswith(".json"):
        name += ".json"

    if state.messages:
        print(
            f"{RED}refusing to load: current conversation is not empty. "
            f"Run clear first.{RESET}"
        )
        return

    path = CONVERSATIONS_DIR / name
    if not path.exists():
        print(f"{RED}no such file: {path}{RESET}")
        return

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"{RED}could not parse {path}: {e}{RESET}")
        return

    version = data.get("version")
    if version != SAVE_SCHEMA_VERSION:
        print(
            f"{RED}unsupported save schema version {version!r} "
            f"(expected {SAVE_SCHEMA_VERSION}){RESET}"
        )
        return

    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        print(f"{RED}file has no messages{RESET}")
        return
    for i, m in enumerate(messages):
        if (
            not isinstance(m, dict)
            or m.get("role") not in _VALID_ROLES
            or not isinstance(m.get("content"), str)
        ):
            print(f"{RED}malformed message at index {i}{RESET}")
            return

    saved_model = data.get("model")
    if saved_model and saved_model != state.model:
        print(
            f"{YELLOW}warning: file was saved with model {saved_model!r}, "
            f"current is {state.model!r}. Tokenization and context sizes may differ.{RESET}"
        )

    messages = [
        {"role": m["role"], "content": _strip_controls(m["content"])}
        for m in messages
    ]

    state.reset()
    state.messages = messages
    state.pending_warmup = True
    print(
        f"{DIM}loaded {len(messages)} messages from {path}. "
        f"Token count will refresh on next response.{RESET}"
    )


# ---------- copy ----------


def _clipboard_command() -> list[str] | None:
    """Pick the first available clipboard tool for this platform."""
    if sys.platform == "darwin" and shutil.which("pbcopy"):
        return ["pbcopy"]
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"]
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--input"]
    if sys.platform == "win32" and shutil.which("clip"):
        return ["clip"]
    return None


def do_copy(state: ChatState, raw_arg: str) -> None:
    if not state.last_blocks:
        print(f"{DIM}no code blocks in the most recent reply{RESET}")
        return

    arg = raw_arg.strip()
    if not arg:
        if len(state.last_blocks) == 1:
            idx = 1
        else:
            print(f"{RED}usage: /copy <n>  ({len(state.last_blocks)} blocks available){RESET}")
            return
    else:
        try:
            idx = int(arg)
        except ValueError:
            print(f"{RED}usage: /copy <n>{RESET}")
            return

    if not 1 <= idx <= len(state.last_blocks):
        print(f"{RED}no block {idx} (have 1..{len(state.last_blocks)}){RESET}")
        return

    cmd = _clipboard_command()
    if cmd is None:
        print(
            f"{RED}no clipboard tool found "
            f"(install pbcopy / wl-copy / xclip / xsel){RESET}"
        )
        return

    code = state.last_blocks[idx - 1]["code"]
    try:
        subprocess.run(cmd, input=code.encode("utf-8"), check=True)
    except (subprocess.CalledProcessError, OSError) as e:
        print(f"{RED}clipboard copy failed: {e}{RESET}")
        return

    lang = state.last_blocks[idx - 1]["lang"] or "code"
    lines = code.count("\n") + (0 if code.endswith("\n") else 1) if code else 0
    print(f"{DIM}copied block {idx} ({lang}, {lines} lines) to clipboard{RESET}")


# ---------- config ----------


def load_config() -> dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(
            f"{RED}Warning: config at {CONFIG_FILE} is malformed JSON ({e}). "
            f"Using defaults.{RESET}",
            file=sys.stderr,
        )
        return {}


def _normalize_host(raw: str) -> str:
    h = raw.strip()
    if not h:
        raise ValueError("host is empty")
    if "://" not in h:
        h = f"http://{h}"
    scheme = h.split("://", 1)[0].lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"unsupported host scheme {scheme!r} (use http or https)")
    return scheme + h[len(scheme):]


def resolve_host(cli_host: str | None, config: dict[str, Any]) -> str:
    # Precedence: CLI arg > env var > config file > default
    if cli_host:
        raw = cli_host
    elif os.environ.get("OLLAMA_HOST"):
        raw = os.environ["OLLAMA_HOST"]
    elif "host" in config:
        raw = config["host"]
    else:
        return DEFAULT_HOST
    return _normalize_host(raw)


def resolve_model(cli_model: str | None, config: dict[str, Any]) -> str | None:
    if cli_model:
        return cli_model
    return config.get("default_model")


# ---------- repl ----------


def repl(state: ChatState) -> None:
    _console.print(
        f"chat — {state.model} @ {state.host} (ctx {state.num_ctx:,}). /help for commands.",
        style="dim",
    )

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    session: PromptSession = PromptSession(
        history=InMemoryHistory(),
        completer=_SlashCompleter(),
        complete_while_typing=False,
        bottom_toolbar=lambda: render_toolbar(state),
        style=Style.from_dict({"bottom-toolbar": "noreverse"}),
    )

    while True:
        try:
            line = session.prompt(
                ANSI(f"{BOLD}>{RESET} "),
            )
        except EOFError:
            print()
            return
        except KeyboardInterrupt:
            print()
            return

        line = line.strip()
        if not line:
            continue

        if line.startswith('"""'):
            inner = line[3:]
            if inner.endswith('"""'):
                line = inner[:-3].strip()
            else:
                parts = [inner]
                while True:
                    try:
                        cont = session.prompt(ANSI(f"{DIM}...{RESET} "))
                    except (EOFError, KeyboardInterrupt):
                        break
                    if cont.endswith('"""'):
                        parts.append(cont[:-3])
                        break
                    parts.append(cont)
                line = "\n".join(parts).strip()
            if not line:
                continue

        if line == "clear":
            state.reset()
            _console.print("conversation cleared", style="dim")
            continue
        if line == "cls":
            _pt_clear()
            continue

        if line.startswith("/"):
            parts = line.split(None, 1)
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""

            if cmd in ("/help", "/h"):
                print_help()
            elif cmd == "/info":
                print_info(state)
            elif cmd in ("/save", "/sv"):
                do_save(state, arg)
            elif cmd in ("/load", "/ld"):
                do_load(state, arg)
            elif cmd in ("/copy", "/cp"):
                do_copy(state, arg)
            elif cmd == "/think":
                if arg.lower() in ("on", "true", "1"):
                    state.think = True
                elif arg.lower() in ("off", "false", "0"):
                    state.think = False
                elif arg.lower() in ("auto", ""):
                    state.think = None
                else:
                    print(f"{RED}usage: /think [on|off|auto]{RESET}")
                    continue
                think_val = "on" if state.think is True else ("off" if state.think is False else "auto")
                _console.print(f"think set to {think_val}", style="dim")
            elif cmd in ("/think-show", "/ts"):
                v = arg.lower()
                if v in ("hide", "h"):
                    state.think_display = "hide"
                elif v in ("dim", "d", ""):
                    state.think_display = "dim"
                elif v in ("full", "f"):
                    state.think_display = "full"
                else:
                    print(f"{RED}usage: /think-show [hide|dim|full]{RESET}")
                    continue
                _console.print(f"think-show set to {state.think_display}", style="dim")
            elif cmd in ("/model", "/m"):
                do_model(state, arg)
            elif cmd == "/models":
                do_models(state)
            elif cmd in ("/exit", "/bye"):
                raise SystemExit(0)
            else:
                print(f"{RED}unknown command: {cmd}{RESET}  (try /help)")
            continue

        stream_chat(state, line)


# ---------- entry point ----------


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="headroom",
        description="Terminal chat client for Ollama, with context telemetry.",
    )
    p.add_argument(
        "model",
        nargs="?",
        default=None,
        help=f"Model to use (default from config, falls back to {DEFAULT_MODEL})",
    )
    p.add_argument(
        "--host",
        default=None,
        help="Ollama host URL (overrides OLLAMA_HOST and config)",
    )
    p.add_argument(
        "--think",
        default=None,
        type=lambda x: x.lower() not in ("false", "0", "no"),
        metavar="{true,false}",
        help="Enable or disable model thinking (default: model decides)",
    )
    return p.parse_args()


def main() -> None:
    # Make SIGPIPE behave normally if piped into head, etc.
    try:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    except (AttributeError, ValueError):
        pass  # Windows

    args = parse_args()
    config = load_config()
    try:
        host = resolve_host(args.host, config)
    except ValueError as e:
        print(f"Error: invalid host: {e}", file=sys.stderr)
        sys.exit(1)
    model = resolve_model(args.model, config)

    if not model:
        check_ollama_alive(host)
        models = list_local_models(host)
        if not models:
            print(
                f"Error: no local models found.\n"
                f"  Run `ollama pull <model>` first, or set 'default_model' in {CONFIG_FILE}.",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"{BOLD}Select a model:{RESET}")
        for i, m in enumerate(models, 1):
            marker = " > " if m == config.get("default_model") else "   "
            default_tag = " (default)" if m == config.get("default_model") else ""
            print(f"  {marker}{i}. {m}{default_tag}")
        while True:
            try:
                choice = input("  > ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                sys.exit(0)
            if not choice:
                default = config.get("default_model")
                if default and default in models:
                    model = default
                    break
                continue
            try:
                idx = int(choice)
            except ValueError:
                # Try matching by name prefix
                matches = [m for m in models if choice.lower() in m.lower()]
                if len(matches) == 1:
                    model = matches[0]
                    break
                print(f"  No match for {choice!r}. Enter a number or type part of the name.")
                continue
            if 1 <= idx <= len(models):
                model = models[idx - 1]
                break
            print(f"  Invalid choice. Enter a number between 1 and {len(models)}.")

    check_ollama_alive(host)
    num_ctx = get_model_context_window(host, model)

    state = ChatState(model=model, host=host, num_ctx=num_ctx, think=args.think)
    state.refresh_model_config()
    try:
        repl(state)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
