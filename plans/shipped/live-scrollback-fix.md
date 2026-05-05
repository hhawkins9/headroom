# Fix: Live Markdown leaks duplicate lines into scrollback

> **Status: shipped.** Follow-up to `markdown-prose.md` (Option A,
> shipped in commit 1789cdd).
>
> Execution added one thing not in the original plan: **tail-follow**
> in `_update_live`. Alt-screen Live can't overflow, so a response
> taller than the viewport froze at the top while new tokens wrote
> into the void below the screen. Fix was to slice `_prose_buffer` to
> the last viewport-sized chunk of source lines before handing to
> Rich; the full buffer is still committed on close, so scrollback is
> unaffected. See `_tail_for_viewport` in `headroom.py`.
>
> Also guarded `screen=True` behind `_prose_console.is_terminal` so
> non-TTY output (`… | cat`, file redirect) doesn't emit raw alt-
> screen escape codes. Plan flagged this as a conditional; doing it
> upfront was trivial.

## Problem

When the assistant's response grows taller than the visible terminal, the
top lines of the `Live` region scroll off into the scrollback buffer. Rich
can't reach past the top of the screen to erase them, so every subsequent
`_live.update()` leaves another near-identical copy of the overflowed lines
behind. User-visible symptom: scrolling up after a long reply shows the
same sentence repeated dozens of times.

Root cause is structural: `Live` repaints in place; scrollback is
append-only. Any prose region taller than the viewport will leak.

Relevant code: `CodeBlockStreamer._open_live` / `_update_live` /
`_close_live` at `headroom.py:166-192`.

## Approach: Option 1 — render Live into the alternate screen buffer

Use Rich's `Live(screen=True)` so the live-updating region runs in the
terminal's alternate screen buffer (the same one `vim` and `less` use).
Scrollback for the *normal* screen is untouched during streaming. When
`Live.stop()` exits, the alt screen is torn down and we print the final
rendered Markdown once to the normal buffer — which is the only thing that
lands in scrollback.

Why this over the alternatives:

- **Preserves the Option A UX** — live Markdown formatting (bold, lists,
  headings) still appears *during* streaming, which is the whole reason
  Option A was picked.
- **Smallest code delta** — one Live flag, one explicit final print.
- **No line-accounting fragility** — unlike the cursor-up+clear approach,
  this doesn't care about terminal width or resizes mid-stream.

Accepted cost: while a response is streaming, the user's terminal is in
alt-screen mode. Mouse-wheel scrollback to *prior* messages is disabled
until the response finishes. For a chat REPL this is noticeable but
bounded: as soon as streaming ends, scrollback works normally and the
final formatted response is sitting at the bottom of it.

Other structural trade-offs we accept rather than engineer around:

- **Alt-screen teardown erases anything else drawn there.** Today only
  `_update_live` writes during streaming, so nothing is lost. But this
  becomes a latent trap: any future feature that prints mid-stream
  (HTTP retry warning, `/media` upload progress, tool-call indicator in
  the parity work) will vanish on close unless it's routed through the
  normal console. Worth remembering when those land.
- **Multi-region flicker.** A prose→code→prose reply enters/exits
  alt-screen per prose region, with Panels rendered on the normal
  screen between swaps. Each transition is a full screen repaint.
  Unavoidable without redesigning the streamer; smoke-test confirms
  whether it's tolerable.
- **Final re-render width may differ from live render.** The committed
  Markdown is re-rendered at post-stop terminal width, which can wrap
  differently than what streamed live if the user resized mid-reply.
  Cosmetic; not worth preventing.
- **`_prose_buffer` clears on close.** The copyable-replies plan
  (`plans/copyable-replies.md`) may want the captured buffer after
  close for `/copy all`. Revisit the clear-timing when that plan lands;
  fine as-is for now.

## Changes

### `headroom.py`

1. **`CodeBlockStreamer._open_live`** (`headroom.py:166-174`): add
   `screen=True` to the `Live(...)` call. Keep `refresh_per_second=12`;
   `vertical_overflow` becomes irrelevant once we're in alt-screen, but
   leave it set for clarity.

2. **`CodeBlockStreamer._close_live`** (`headroom.py:186-192`): after
   `self._live.stop()` (which returns us to the normal screen), print the
   captured `self._prose_buffer` once to the normal console as rendered
   Markdown. Currently the final `_live.update()` on the line before
   `stop()` is what "commits" the content — in alt-screen mode that
   commit is thrown away on teardown, so we must re-emit to normal stdout.

   Wrap stop-and-commit in `try/finally` so an exception in `stop()`
   still tears down the Live reference, and a Ctrl+C landing between
   stop and print can't strand the terminal in alt-screen or skip the
   commit. Both stop and print must be inside the guarded block.

   Sketch:

   ```python
   def _close_live(self) -> None:
       if self._live is None:
           return
       live, self._live = self._live, None
       buffer, self._prose_buffer = self._prose_buffer, ""
       try:
           live.stop()
       finally:
           if buffer:
               _prose_console.print(Markdown(buffer))
   ```

   Note the reorder: stop Live *first* (exits alt screen), then print to
   the now-active normal screen. Clearing `self._live` and
   `self._prose_buffer` before the try ensures a re-entrant call (e.g.
   from `finish()` after an exception) is a no-op instead of a double
   commit.

3. **Multi-region case**: `_close_live` already runs at every fence open
   (`headroom.py:235`) and at `finish()` (`headroom.py:229`). No change
   needed — each prose region gets its own alt-screen Live, and each
   commits its own Markdown to normal scrollback on close. Code Panels
   already render via the normal console, so they land in scrollback
   correctly between prose regions.

4. **Ctrl+C mid-stream**: `finish()` calls `_close_live()`, so an
   interrupted stream still commits whatever prose was captured up to
   the interrupt. Verify: the partial prose should land in scrollback
   rendered as Markdown, followed by the existing `[interrupted]` line
   from `stream_chat`.

### No changes needed

- `ChatState`, `stream_chat`, slash commands, config schema — untouched.
- `config.example.json`, `README.md` — behavior-preserving fix; no docs
  change warranted.
- `requirements.txt` — `screen=True` is a built-in `rich.live.Live`
  parameter, no version bump.

## Done when

- A response taller than the viewport streams cleanly, and scrolling up
  afterward shows each prose paragraph exactly once.
- Code blocks still render as titled Panels with `/copy N` working.
- Ctrl+C mid-stream leaves the partial response rendered as Markdown in
  scrollback, followed by `[interrupted]`.
- `render_markdown: false` path is unaffected (it never touches Live).
- `NO_COLOR=1` still works (Rich honors it; alt-screen is orthogonal).

## Testing

- `python -m pytest tests/ -x -q` — should stay green. The streamer's
  observable output to callers doesn't change; only the terminal escape
  sequences emitted by Rich change. If any test snapshots ANSI output of
  Live, update it.
- Manual smoke tests:
  - Short reply with bold and a list — renders live, commits once, no
    duplicates in scrollback.
  - Long monologue (>2 screens of prose) — **the regression case**.
    Scroll up after, confirm each line appears exactly once.
  - Reply with code block sandwiched between two prose regions — each
    prose region commits independently; Panel lands between them.
  - Ctrl+C mid-stream during a long reply — partial prose committed,
    no duplicates.
  - Resize terminal mid-stream — alt-screen handles this natively; final
    commit uses post-resize width. Acceptable.
  - Try scrolling with mouse wheel *during* streaming — expected to be
    disabled (alt-screen behavior). Document this in the PR description
    as the known trade-off.
  - **Non-TTY / redirected output** (`python headroom.py ... | cat`,
    output redirected to a file). Rich should detect non-TTY and
    disable Live entirely; confirm no raw `\e[?1049h` alt-screen codes
    leak into the captured output. If they do, guard `screen=True`
    behind `Console.is_terminal`.
  - **Mixed prose/code reply** (prose → fenced block → more prose).
    Confirm the alt-screen enter/exit flicker between regions is
    tolerable. If it isn't, that's a signal to reconsider the approach,
    not to patch around it.

## Rollback

Single-commit change. Revert by removing `screen=True` and restoring the
original `_close_live` body. No schema, no config, no deps touched.

## Alternatives considered (rejected)

- **`vertical_overflow="crop"`** — one-word fix, but hides the bottom
  of long responses during streaming. Worse UX than alt-screen.
- **Raw stream → rerender at end** (Option B from `markdown-prose.md`) —
  viable but gives up the live-Markdown feel that Option A was chosen
  for. Keep in reserve if the alt-screen trade-off turns out to annoy
  real users.
- **Sliding-window Live** — split Markdown mid-buffer to commit older
  lines to scrollback while keeping recent lines live. Breaks on lists,
  tables, and unclosed inline spans. Not worth the complexity.

## Files that may need edits

- `headroom.py` — the two methods above.
- `tests/` — only if any test asserts on Live-specific escape sequences.
