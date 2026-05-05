# Markdown rendering rip-out

> **Status: phase 1 landed on `markdown-rip-p-1`; phase 2 in
> planning on `markdown-rip-p-2`.** Drafted 2026-04-21 from
> `docs/markdown-rip.txt`, revised after phase 1 evaluation.
> Remove live Markdown rendering from `CodeBlockStreamer`. Stream
> raw prose (word-wrapped in phase 2) to stdout during replies,
> hold code blocks silently with a status-line tick, render each
> fenced code block as a Rich Panel at fence close. Three switchable
> states: `main`, `markdown-rip-p-1`, `markdown-rip-p-2`.

## Why

Live Markdown rendering is the root cause of two problems:

- **Flicker on mixed prose/code replies.** Alt-screen Live opens
  and closes at each fence transition. N code blocks = N+1
  alt-screen flips, each one visible.
- **Viewport cutoff / tail-follow gymnastics.** Alt-screen Live
  can't overflow, so long replies needed `_tail_for_viewport()` to
  keep the bottom pinned during streaming. That's a workaround for
  a problem that wouldn't exist without Live.

Both come from the same source. Raw-text streaming would have
neither. The prettiness of live-Markdown rendering isn't worth the
terminal gymnastics — especially for long strategy sessions where
reading happens during streaming, not formatting-watching.

One-shot Markdown at stream close preserves the "formatted version
in scrollback" outcome without the live-rendering cost: zero
flicker, no viewport issues.

## Approach

Two phases on branch `markdown-rip`, each a standalone commit and
revertable in isolation.

**Phase 1 — rip Live, raw streaming only.** Remove the Live object
and everything it dragged in. Prose streams as raw text to stdout.
Code blocks are *held silently* during capture, but the existing
status-line tick (`⏳ writing code block [N] lang · X lines...`)
stays visible so there's always a "something is happening" signal.
On fence close, the Panel renders into scrollback exactly as today.
No one-shot Markdown yet.

Live with phase 1 for some days of real usage. Real question to
answer during that window: is the raw-only state actually fine, or
does the absence of a formatted-recap feel bad? If raw-only is
fine, phase 2 becomes YAGNI and the rip-out is done.

**Phase 2 — word-wrap streaming.** The phase 1 evaluation window
surfaced one concrete complaint: long prose breaks mid-word at the
terminal's char-wrap boundary. Phase 2 adds a word-oriented wrap
layer inside the streamer's prose path — accumulate a pending-word
buffer, track column position, emit a newline when the next word
would overflow terminal width. Long tokens (URLs, long identifiers)
are allowed to run past width rather than being split; the
terminal's char-wrap is the fallback. Model-emitted `\n` is honored
as-is and resets the column counter.

No formatted recap, no doubled scrollback, no Markdown rendering.
The tradeoff is explicit: bold/italic/headers/lists remain as
literal `**bold**`, `# Header`, `- item` in scrollback. Phase 2 is
strictly about wrap points — formatting wasn't the lived complaint.

Non-TTY / piped output skips the wrap layer — injecting newlines
into a pipe is usually wrong; downstream tools decide line width.

### Why phase 1 alone, then phase 2

Phase 1 answered the evaluation question: is raw-only enough? The
answer from lived use was "almost — but words get cut off at the
wrap column." That's what phase 2 addresses, and nothing more.
Formatted-Markdown recap (the original shape of phase 2) was
evaluated and rejected — see alternatives. The phased split
earned its keep: the endpoint landed on a different fix than the
one first proposed, which would only have become visible after
living with phase 1.

### What gets removed (phase 1)

- `_open_live`, `_update_live`, `_close_live`,
  `_tail_for_viewport` — four methods, ~40 lines.
- `_prose_buffer` accumulator — no buffering needed when prose
  streams straight to stdout.
- The thematic-break hold-back logic in `_update_live` (mixed
  marker handling).
- `self._live` / the whole Live object lifecycle.
- The `_prose_console` global and its `screen=is_terminal`
  branching — without Live there's no reason for a second Console.
  `_console` absorbs all Panel prints.
- The `render_markdown: bool` field on `ChatState`
  ([headroom.py:179](headroom.py:179)) and the
  `render_markdown=` kwarg on `CodeBlockStreamer`
  ([headroom.py:238](headroom.py:238)). Single-mode streamer now.
- The `render_markdown: true` key in `config.example.json` and
  the README paragraph documenting it
  ([README.md:132](README.md:132), [README.md:235](README.md:235)).
- The trailing-newline branch at
  [headroom.py:680](headroom.py:680) — simplifies to an
  unconditional `print()` when content doesn't end in newline.

### What stays (phase 1)

- Fence detection (`_handle_line` branch on ```` ``` ```` / `~~~`).
- Code block capture into `state.last_blocks` for `/copy`.
- Status-line tick (`_write_status`, `_clear_status`).
- Panel rendering for code blocks at fence close (`_render_block`).
- `_could_be_fence` hold-back for partial lines at fence
  boundaries (still needed — fence detection runs line-oriented).
- Finish-flush path (`finish()` — handles EOF mid-line, unclosed
  fence renders what we have).

### What gets added (phase 2)

- Column tracker `_col: int` and pending-word buffer
  `_word_buf: str` on `CodeBlockStreamer`, both reset on `\n`
  emission.
- A wrap helper used by the streamer's prose path: accumulate
  non-whitespace into `_word_buf`; on whitespace, if
  `_col + _display_width(_word_buf) > width - 1`, emit `\n` then
  the word; else emit word, advance `_col` by the word's display
  width. Words wider than the terminal emit as-is (soft wrap —
  terminal char-wraps them as fallback).
- A module-level `_display_width(s) -> int` helper using
  `unicodedata.east_asian_width` (stdlib, no dep): `W` or `F` →
  2, `Zero-width`/combining → 0, else → 1. Column tracking uses
  display width, not `len`, so CJK and wide emoji wrap correctly.
  Narrow-width emoji are imperfect without `wcwidth`; accepted.
- Wrap threshold subtracts 1 column as a safety margin. Some
  terminals wrap at `cols`, others at `cols+1`; shaving one cell
  avoids stray blank lines from off-by-one on the boundary case.
- Same helper used by the thinking-trail `print` at
  [headroom.py:574](headroom.py:574) — the same mid-word-break
  complaint applies there. Thinking column state kept as locals
  in `stream_chat`, reset at the `---` separator.
- Width source: `shutil.get_terminal_size().columns`, consulted
  on each wrap decision. Terminal resize mid-stream is handled
  naturally; no caching, no resize signal handler.
- Non-TTY guard: when `sys.stdout.isatty()` is false, the wrap
  layer is a pass-through — pipes receive unwrapped stream.
- Fence-open path flushes the pending word buffer before entering
  code capture (no orphan half-word left in prose scrollback).
- `finish()` flushes the pending word buffer before the
  unclosed-fence branch so no trailing word is lost on interrupt.

### Ctrl+C behavior

Unchanged from phase 1. `KeyboardInterrupt` is caught in
`stream_chat`, sets `interrupted = True`, runs `streamer.finish()`
in the `finally`. Phase 2's `finish()` flushes any pending word
buffer before the unclosed-fence path, so the last partial word
isn't lost. Whatever prose already streamed stays wrapped in
scrollback; the `[interrupted]` marker prints after. `/copy` and
the bottom toolbar continue working against `assistant_content`.

## Impact surface

Touches only `CodeBlockStreamer` and its single caller in
`stream_chat`. Most of the repo is unaffected because Live was
scoped to the streamer.

- **`stream_chat`** ([headroom.py:568](headroom.py:568)) — phase 1
  removes the `render_markdown=` kwarg from the streamer
  construction and simplifies the trailing-newline branch. Phase 2
  routes the thinking-trail `print` at
  [headroom.py:574](headroom.py:574) through the shared word-wrap
  writer and tracks thinking column state as locals. No change to
  the HTTP loop, spinner, `done` handling, token accounting, or
  the `assistant_content` append.
- **`ChatState`** ([headroom.py:160](headroom.py:160)) — removes
  the `render_markdown` field. Save-file schema doesn't include
  it (confirm by `grep`), so no save-compat concern. Config load
  stops reading the key; old configs with `render_markdown: true`
  or `false` in `config.json` become silent no-ops — acceptable,
  no migration needed.
- **`/copy`** and `state.last_blocks` — unchanged. Blocks populate
  at fence close the same way. `/copy [N]` still works.
- **Bottom toolbar** — prompt_toolkit, not Rich Live, runs between
  streams. Untouched by either phase.
- **Spinner, gutter divider, thinking trail** — all in
  `stream_chat` outside the streamer. Untouched.
- **Async transport plan** (`plans/async-ollama-tools.md`) —
  roadmap is being re-sequenced so this lands before async.
  Rebase concern is minor: async touches `stream_chat`'s HTTP
  layer, not the streamer or the word-wrap path. Phase 2's wrap
  state lives inside the streamer and in `stream_chat` locals;
  both survive a switch to async transport as-is.
- **`plans/locked-view-streaming.md`** — obsolete after phase 1.
  Its purpose was N+1 → 1 alt-screen transitions; phase 1 takes
  it to 0. Move to `plans/shipped/` with a note or delete;
  roadmap entry gets crossed off.
- **`plans/copyable-replies.md` Phase 1** — obsolete. Without
  Live there's no `_console` vs `_prose_console` split to fix.
  Phases 2 (`/fence`) and 3 (`/copy all`) stand on their own.
  Plan doc gets an edit.
- **`plans/roadmap.md`** — rip-out moves to step 1, async
  transport moves down. Locked-view-streaming entry deleted.
  Copyable-replies entry updated to note Phase 1 absorbed here.

## Changes

### Phase 1 — `headroom.py`

1. **Delete** `_prose_console` global at
   [headroom.py:139](headroom.py:139). Every reference to it in
   `CodeBlockStreamer` switches to `_console`.
2. **`ChatState`** — delete the `render_markdown: bool = True`
   field at [headroom.py:179](headroom.py:179).
3. **`CodeBlockStreamer.__init__`** — drop the `render_markdown`
   parameter, `self._render_markdown`, `self._prose_buffer`,
   `self._live`. The constructor is `__init__(self, blocks)`.
4. **Delete methods** `_open_live`, `_update_live`,
   `_tail_for_viewport`, `_close_live` ([headroom.py:249-295](headroom.py:249)).
5. **`feed`** ([headroom.py:297](headroom.py:297)) — when `not
   self._in_code and self._buf and not self._could_be_fence(...)`,
   the sole branch is the raw-stdout write (the current `else`).
   Delete the `if self._render_markdown` wrapper and its buffer
   branch.
6. **`_handle_line`** ([headroom.py:346](headroom.py:346)) —
   similarly collapse: when not in code and line doesn't open a
   fence, write line to stdout (plus newline if terminated).
   Delete the `_prose_buffer` branch. Remove the `_close_live()`
   call at the fence-open site — there's no Live to close.
7. **`finish`** ([headroom.py:336](headroom.py:336)) — delete
   the `self._close_live()` tail. Keep everything else (flush
   partial buffer, render unclosed-fence block).
8. **`stream_chat`** ([headroom.py:576](headroom.py:576)) —
   change `CodeBlockStreamer(state.last_blocks,
   render_markdown=state.render_markdown)` to
   `CodeBlockStreamer(state.last_blocks)`.
9. **`stream_chat`** ([headroom.py:680](headroom.py:680)) —
   the `not state.render_markdown` guard goes away. The branch
   becomes `if assistant_content and not
   assistant_content.endswith("\n"): print()`.

### Phase 1 — `config.example.json`, `README.md`

10. Delete the `"render_markdown": true` key from
    `config.example.json`.
11. Delete the README paragraphs at
    [README.md:132](README.md:132) and the config-key row at
    [README.md:235](README.md:235). No replacement prose — there
    is no mode to document.

### Phase 1 — tests

12. Rewrite `tests/test_code_block_streamer.py` in place. All
    existing cases were written against `render_markdown=False`
    (see the module docstring at
    [tests/test_code_block_streamer.py:3](tests/test_code_block_streamer.py:3)),
    which is the new default behavior — so most cases carry
    over with the `render_markdown=False` kwarg stripped. No new
    Live-specific cases to write.
13. Drop `tests/test_context.py` hits for `_prose_buffer` if any
    exist (confirm with grep during execution).

### Phase 2 — `headroom.py`

14. **Add wrap state to `CodeBlockStreamer.__init__`**:
    `self._col: int = 0`, `self._word_buf: str = ""`, and
    `self._wrap_enabled: bool = sys.stdout.isatty()` captured
    once at construction.
15. **Add module-level helpers**:
    - `_display_width(s: str) -> int` using
      `unicodedata.east_asian_width` — `W`/`F` → 2, zero-width /
      combining categories (`Mn`, `Me`, `Cf`) → 0, else → 1.
    - `_wrap_write(text, col, word_buf, *, enabled) -> tuple[int,
      str]` that consumes `text`, emits wrapped output to stdout,
      and returns updated `(col, word_buf)`. Uses
      `_display_width` for measurement. Wrap condition is
      `col + _display_width(word_buf) > cols - 1` (safety margin
      of 1 to dodge terminal off-by-one). When `enabled` is
      false, write `text` through unchanged and return
      `(col, word_buf)` untouched. Width via
      `shutil.get_terminal_size().columns` on each wrap decision.
16. **Route the streamer's prose writes through the helper** —
    replace the direct stdout writes in `feed` and `_handle_line`
    (the "not in code, not `_could_be_fence`" paths) with calls
    that update `self._col` and `self._word_buf`.
17. **Flush pending word at fence-open** in `_handle_line`: emit
    the buffered word before transitioning to code capture, then
    reset `_col = 0` after the Panel renders so the next prose
    line starts at column 0.
18. **Flush pending word in `finish()`** before the unclosed-fence
    branch so no trailing half-word is lost on EOF / interrupt.
19. **Thinking-trail wrap**: in `stream_chat`, replace
    `print(thought, end="", flush=True)` at
    [headroom.py:574](headroom.py:574) with a `_wrap_write` call.
    Track `(thinking_col, thinking_word_buf)` as locals
    initialized to `(0, "")` at the top of `stream_chat` and
    reset when the `---` separator prints at
    [headroom.py:584](headroom.py:584).

### Phase 2 — tests

20. Add unit tests in `tests/test_code_block_streamer.py`:
    - Long prose wraps on whitespace, never mid-word, at a
      mocked width.
    - Tokens longer than width emit as-is (soft-wrap fallback).
    - Model-emitted `\n` honored; `_col` resets to 0.
    - Piece boundaries inside a word don't split that word
      (e.g., `feed("and the qu")` + `feed("ick brown")` keeps
      `"quick"` intact).
    - Fence-open flushes pending word before code capture.
    - `finish()` flushes pending word on an unclosed prose tail.
    - Width mocked via `monkeypatch` on `shutil.get_terminal_size`.
    - `_display_width` unit: ASCII → 1, CJK glyph → 2,
      zero-width joiner / combining accent → 0.
    - CJK prose wraps correctly: a run of double-width glyphs
      triggers the wrap at `cols/2` glyphs, not `cols` glyphs.
    - Margin boundary: a word that would exactly fill the last
      column (`col + width == cols`) still fits; one past that
      wraps. Guards the `cols - 1` threshold.
21. Non-TTY path: existing cases run with `isatty()` false; confirm
    wrap is a pass-through and output is byte-identical to phase 1.

## Done when

### After phase 1

- Long prose-only reply streams top-to-bottom in scrollback with
  zero flicker, no alt-screen flashes. User can scroll during
  streaming.
- Mixed prose/code reply: prose streams as raw text, at each
  fence the status line ticks `⏳ writing code block [N] lang ·
  X lines...`, at fence close the status line clears and a
  highlighted Panel renders in scrollback, prose resumes.
- `/copy` / `/copy N` still returns the captured code block(s).
- Config with or without `render_markdown` key loads without
  error. Old save files load unchanged.
- `python -m pytest tests/ -x -q` green.
- Ctrl+C mid-reply leaves a clean `[interrupted]` with whatever
  streamed already visible in scrollback. `/copy` works on
  any code blocks completed before interrupt.

### After phase 2

- Long prose reply wraps on whitespace; no mid-word breaks at
  the wrap column. Markdown syntax (`**bold**`, `# Header`,
  `- item`) appears literally in scrollback — accepted tradeoff.
- CJK / wide-glyph replies wrap on the correct column (measured
  by display width, not `len`). No stray blank lines from
  off-by-one at the terminal's wrap boundary.
- Tokens longer than terminal width (URLs, long identifiers)
  overflow past the wrap column rather than being split; the
  terminal's char-wrap catches them.
- Thinking trail wraps on whitespace with the same rules as
  prose. No mid-word breaks in the dimmed thinking text.
- Terminal resize mid-stream takes effect on the next wrap
  decision; already-scrolled content is not redrawn.
- `headroom > out.txt` writes unwrapped stream — non-TTY skips
  the wrap layer entirely. Byte-identical to phase 1 on the pipe
  path.
- Ctrl+C mid-reply: partial reply stays in scrollback, wrapped
  up to the interrupt point; `[interrupted]` prints after.
- `python -m pytest tests/ -x -q` green; new wrap unit tests
  pass at multiple mocked widths.

## Testing

- `python -m pytest tests/ -x -q` between each phase.
- Manual smoke after phase 1:
  - Short prose reply → streams top-to-bottom, no flashes.
  - Long prose reply (fills terminal) → scrolls naturally, no
    viewport pinning, no alt-screen.
  - Prose → code → prose → code → prose reply → four status
    ticks, four Panels, zero flicker between.
  - Unclosed fence (ask for a snippet, Ctrl+C mid-code) → Panel
    renders the partial code, `/copy` returns it.
  - `/copy 1`, `/copy 2` → correct blocks.
  - `headroom > out.txt` → plain text with fences intact.
  - `/save` then `/load` on a conversation from main → no
    schema error.
- Manual smoke after phase 2:
  - Same six above, plus:
  - Long prose reply → inspect wrap points; every break lands
    on whitespace, never mid-word.
  - Prose with CJK glyphs (ask the model for a Japanese
    paragraph) → wraps on display width; no stray blank lines at
    the right margin.
  - Prose with a long URL → URL not split; line visibly
    overflows and terminal char-wraps it.
  - Resize terminal mid-stream → lines emitted after the resize
    use the new width; no redraw of older lines.
  - Thinking-heavy reply → thinking trail wraps cleanly; no
    mid-word breaks in the dimmed text.
  - `headroom > out.txt` → no injected newlines from the wrap
    layer; pipe receives raw stream.

## Branch workflow

Two branches, stacked. `markdown-rip-p-1` builds on `main`;
`markdown-rip-p-2` builds on `markdown-rip-p-1`. Checking out any
of the three gives a clean self-contained state to evaluate.

```
git checkout main
git checkout -b markdown-rip-p-1
# phase 1 commit
# evaluation window — live with it
git checkout -b markdown-rip-p-2
# phase 2 commit (word-wrap)
```

Rollback options, in order of increasing scope:

- **Don't like phase 2 only:** `git checkout markdown-rip-p-1`.
  Keeps the rip, drops the wrap.
- **Don't like the rip at all:** `git checkout main`. Both
  branches stay around for later inspection.
- **Landed on main and regret it:** single-commit revert per
  phase; roadmap and adjacent plans (locked-view-streaming,
  copyable-replies Phase 1) would need restoring too.

Do not merge to `main` until both phases have been lived with.

## Rollback

Detailed above under branch workflow. Key invariants that make
rollback safe:

- Save-file schema is untouched both phases.
- Config file format: removing a key is backward-compatible
  (old configs still parse); restoring the key on rollback
  restores the old behavior for users who set it.
- No dependency changes.
- No HTTP/API changes; Ollama interaction untouched.

## Alternatives considered (rejected)

- **Keep Live but reduce to one open per reply (the
  locked-view-streaming plan).** Reduces flicker from N+1 to 1 but
  doesn't eliminate it, and keeps tail-follow and alt-screen
  fragility. The rip is simpler and lands the same scrollback
  wins as a side effect.
- **Formatted Markdown recap at stream close (the original phase
  2).** Call `_console.print(Markdown(assistant_content))` after
  `streamer.finish()` to re-render the whole reply as formatted
  Markdown in scrollback. Rejected after the phase 1 evaluation:
  the lived complaint was mid-word breaks, not missing formatting.
  A recap would double scrollback (raw stream + formatted copy
  below it) to fix a problem that wasn't the real one. If
  formatted Markdown becomes a want later, it's a separate plan.
- **Clear-and-redraw recap.** Track cursor position and line
  count during streaming, emit ANSI erase sequences at stream
  close, reprint the reply as formatted Markdown in place. Solves
  the doubling and keeps formatting, but reintroduces the
  cursor-positioning fragility that made Live painful. Not worth
  it relative to the actual complaint.
- **Hard word-wrap (split long tokens at width).** Guarantees no
  line exceeds terminal width, but splits URLs and long
  identifiers in ugly ways. Soft wrap (let long tokens overflow,
  terminal char-wraps them) is better for the common case.
- **Drop Rich entirely, go raw ANSI for syntax highlighting.**
  Larger scope than the problem calls for. Rich Panel rendering
  for code blocks isn't the cost — Live was. Keeping Rich for
  the Panel path is fine.
- **Ship rip and wrap together in one phase.** The coupled
  landing. Rejected in favor of phased evaluation — and the
  evaluation earned its keep: the originally planned phase 2
  (Markdown recap) turned out to be wrong; the real phase 2
  (word-wrap) only became visible after living with phase 1.

## Files that may need edits

- `headroom.py` — streamer methods, `ChatState`, `stream_chat`
  caller, one-shot print (phase 2).
- `tests/test_code_block_streamer.py` — rewrite in place.
- `config.example.json` — delete `render_markdown` key.
- `README.md` — delete the render_markdown paragraph and
  config-key row.
- `plans/roadmap.md` — reorder (rip to step 1, async down),
  delete locked-view-streaming entry, update copyable-replies
  entry.
- `plans/locked-view-streaming.md` — delete or move to
  `plans/shipped/` with an "obsoleted by markdown-rip" note.
  User's call at execution time.
- `plans/copyable-replies.md` — edit Phase 1 section to note
  it's absorbed into markdown-rip; Phases 2 and 3 unchanged.
