#!/usr/bin/env python3
"""
apply_option_a.py — patch headroom.py with Option A (Live Markdown prose rendering).

What it does:
  - Backs up headroom.py → headroom.py.bak
  - Applies all Option A changes in-place via string replacement
  - run_markdown_live is wired to ChatState.render_markdown (default: True)
  - render_markdown: false in config.json restores today's exact streaming behavior

Usage:
  python apply_option_a.py          # apply patch
  python apply_option_a.py --revert # restore headroom.py from backup
  python apply_option_a.py --check  # show whether patch is already applied
"""

import shutil
import sys
from pathlib import Path

TARGET = Path(__file__).parent / "headroom.py"
BACKUP = Path(__file__).parent / "headroom.py.bak"

# ---------------------------------------------------------------------------
# Each entry is (description, old_text, new_text).
# Applied in order; each must match exactly once.
# ---------------------------------------------------------------------------
PATCHES: list[tuple[str, str, str]] = [

    # 1. Add Live + Markdown imports
    (
        "add rich.live and rich.markdown imports",
        "from rich.console import Console\nfrom rich.panel import Panel\nfrom rich.syntax import Syntax",
        "from rich.console import Console\nfrom rich.live import Live\nfrom rich.markdown import Markdown\nfrom rich.panel import Panel\nfrom rich.syntax import Syntax",
    ),

    # 1b. Add _prose_console for word-wrapped Live rendering
    (
        "add _prose_console (word-wrap enabled for Live)",
        "_console = Console(soft_wrap=True, highlight=False)",
        "_console = Console(soft_wrap=True, highlight=False)\n"
        "# Separate console for Live prose rendering — word-wrap enabled (no soft_wrap).\n"
        "_prose_console = Console(highlight=False)",
    ),

    # 2. Add render_markdown field to ChatState
    (
        "add render_markdown to ChatState",
        "    last_eval_count: int = 0\n    last_eval_duration_ns: int = 0",
        "    last_eval_count: int = 0\n    last_eval_duration_ns: int = 0\n    render_markdown: bool = True",
    ),

    # 3. Extend CodeBlockStreamer.__init__ with new fields
    (
        "extend CodeBlockStreamer.__init__",
        "    def __init__(self, blocks: list[dict[str, str]]) -> None:\n"
        "        self._buf = \"\"            # unflushed partial line\n"
        "        self._in_code = False\n"
        "        self._fence: str | None = None  # \"```\" or \"~~~\"\n"
        "        self._lang = \"\"\n"
        "        self._code_lines: list[str] = []\n"
        "        self.blocks = blocks",
        "    def __init__(self, blocks: list[dict[str, str]], render_markdown: bool = True) -> None:\n"
        "        self._buf = \"\"            # unflushed partial line\n"
        "        self._in_code = False\n"
        "        self._fence: str | None = None  # \"```\" or \"~~~\"\n"
        "        self._lang = \"\"\n"
        "        self._code_lines: list[str] = []\n"
        "        self.blocks = blocks\n"
        "        self._render_markdown = render_markdown\n"
        "        self._prose_buffer = \"\"\n"
        "        self._live: Live | None = None",
    ),

    # 4. Add _open_live / _update_live / _close_live helpers before feed()
    (
        "add Live helper methods",
        "    def feed(self, piece: str) -> None:",
        "    def _open_live(self) -> None:\n"
        "        if self._render_markdown and self._live is None:\n"
        "            self._live = Live(\n"
        "                Markdown(\"\"),\n"
        "                refresh_per_second=12,\n"
        "                vertical_overflow=\"visible\",\n"
        "                console=_prose_console,\n"
        "            )\n"
        "            self._live.start()\n"
        "\n"
        "    def _update_live(self) -> None:\n"
        "        if self._live is not None:\n"
        "            # Hold update if the partial last line is only thematic-break chars\n"
        "            # (-*_ and spaces). A line like \"- \" or \"--\" could flash as a rule\n"
        "            # until real content arrives. Resume updating the instant it doesn't.\n"
        "            last = self._prose_buffer.rsplit(\"\\n\", 1)[-1]\n"
        "            if last and all(c in \"-*_ \" for c in last) and any(c in \"-*_\" for c in last):\n"
        "                return\n"
        "            self._live.update(Markdown(self._prose_buffer))\n"
        "\n"
        "    def _close_live(self) -> None:\n"
        "        if self._live is not None:\n"
        "            if self._prose_buffer:\n"
        "                self._live.update(Markdown(self._prose_buffer))\n"
        "            self._live.stop()\n"
        "            self._live = None\n"
        "            self._prose_buffer = \"\"\n"
        "\n"
        "    def feed(self, piece: str) -> None:",
    ),

    # 5. Update partial-line branch in feed() to buffer prose for Live
    (
        "update feed() partial-line branch for Live",
        "        if not self._in_code and self._buf and not self._could_be_fence(self._buf):\n"
        "            sys.stdout.write(self._buf)\n"
        "            sys.stdout.flush()\n"
        "            self._buf = \"\"",
        "        if not self._in_code and self._buf and not self._could_be_fence(self._buf):\n"
        "            if self._render_markdown:\n"
        "                self._prose_buffer += self._buf\n"
        "                self._buf = \"\"\n"
        "                self._open_live()\n"
        "                self._update_live()\n"
        "            else:\n"
        "                sys.stdout.write(self._buf)\n"
        "                sys.stdout.flush()\n"
        "                self._buf = \"\"",
    ),

    # 6. Close Live at end of turn in finish()
    (
        "close Live in finish()",
        "        if self._in_code:\n"
        "            # Unclosed fence: render what we have so /copy still works.\n"
        "            self._render_block()",
        "        if self._in_code:\n"
        "            # Unclosed fence: render what we have so /copy still works.\n"
        "            self._render_block()\n"
        "        self._close_live()",
    ),

    # 7. Close Live when a fence opens in _handle_line
    (
        "close Live on fence open in _handle_line",
        "                self._fence = stripped[:3]\n"
        "                self._lang = stripped[3:].strip()\n"
        "                self._in_code = True\n"
        "                self._code_lines = []\n"
        "                self._write_status()\n"
        "                return",
        "                self._close_live()\n"
        "                self._fence = stripped[:3]\n"
        "                self._lang = stripped[3:].strip()\n"
        "                self._in_code = True\n"
        "                self._code_lines = []\n"
        "                self._write_status()\n"
        "                return",
    ),

    # 8. Route prose lines through Live in _handle_line
    (
        "route prose lines through Live in _handle_line",
        "            sys.stdout.write(line)\n"
        "            if terminated:\n"
        "                sys.stdout.write(\"\\n\")\n"
        "            sys.stdout.flush()\n"
        "            return",
        "            if self._render_markdown:\n"
        "                self._prose_buffer += line\n"
        "                if terminated:\n"
        "                    self._prose_buffer += \"\\n\"\n"
        "                self._open_live()\n"
        "                self._update_live()\n"
        "            else:\n"
        "                sys.stdout.write(line)\n"
        "                if terminated:\n"
        "                    sys.stdout.write(\"\\n\")\n"
        "                sys.stdout.flush()\n"
        "            return",
    ),

    # 9. Pass render_markdown to CodeBlockStreamer in stream_chat
    (
        "pass render_markdown to CodeBlockStreamer",
        "    streamer = CodeBlockStreamer(state.last_blocks)",
        "    streamer = CodeBlockStreamer(state.last_blocks, render_markdown=state.render_markdown)",
    ),

    # 10. Skip trailing-newline print() when Live handled output
    (
        "skip trailing newline print when Live rendered prose",
        "    # Ensure we end on a newline before the status line.\n"
        "    if assistant_content and not assistant_content.endswith(\"\\n\"):\n"
        "        print()",
        "    # Ensure we end on a newline before the status line.\n"
        "    if assistant_content and not assistant_content.endswith(\"\\n\") and not state.render_markdown:\n"
        "        print()",
    ),
]


def apply() -> None:
    if not TARGET.exists():
        sys.exit(f"error: {TARGET} not found")

    src = TARGET.read_text()

    # Verify no patch is already applied.
    sentinel = "self._render_markdown = render_markdown"
    if sentinel in src:
        print("patch already applied — nothing to do")
        return

    # Back up.
    shutil.copy2(TARGET, BACKUP)
    print(f"backup written → {BACKUP.name}")

    errors = []
    for desc, old, new in PATCHES:
        count = src.count(old)
        if count == 0:
            errors.append(f"  MISS  [{desc}] — old text not found")
        elif count > 1:
            errors.append(f"  AMBIG [{desc}] — matched {count} times (expected 1)")
        else:
            src = src.replace(old, new, 1)
            print(f"  ok    {desc}")

    if errors:
        # Restore backup and bail.
        shutil.copy2(BACKUP, TARGET)
        print("\npatch FAILED — headroom.py restored from backup:")
        for e in errors:
            print(e)
        sys.exit(1)

    TARGET.write_text(src)
    print(f"\npatched {TARGET.name} — {len(PATCHES)} changes applied")
    print("backout: python apply_option_a.py --revert")
    print("\nconfig.json tip: set render_markdown: false to restore plain streaming")


def revert() -> None:
    if not BACKUP.exists():
        sys.exit(f"error: no backup found at {BACKUP.name}")
    shutil.copy2(BACKUP, TARGET)
    print(f"restored {TARGET.name} from {BACKUP.name}")


def check() -> None:
    if not TARGET.exists():
        sys.exit(f"error: {TARGET} not found")
    sentinel = "self._render_markdown = render_markdown"
    if sentinel in TARGET.read_text():
        print("patch IS applied")
    else:
        print("patch is NOT applied")


if __name__ == "__main__":
    if "--revert" in sys.argv:
        revert()
    elif "--check" in sys.argv:
        check()
    else:
        apply()
