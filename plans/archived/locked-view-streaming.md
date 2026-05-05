# Locked-view streaming: one alt-screen per response

> **Status: planned.** Follow-up to `shipped/live-scrollback-fix.md`.
> Removes the alt-screen enter/exit flicker at each prose↔code
> boundary by keeping Live open for the entire response and swapping
> the rendered content when `_in_code` toggles.

## Problem

After the scrollback fix, `CodeBlockStreamer` opens and closes Live
once per *prose region*. A reply shaped prose → code → prose enters
alt-screen, tears down to print a code Panel on the normal console,
re-enters alt-screen, tears down again. Each transition is a full-
screen repaint — visible as a hard flicker during streaming.

Relevant code: `_open_live` / `_update_live` / `_close_live` /
`_render_block` / `_handle_line` at `headroom.py:166-260` (approx).

## Approach

Open Live once at the start of the response and keep it open until
`finish()`. Inside the single Live, swap the renderable based on
`_in_code`:

- **Prose mode** — render tail-follow `Markdown(_prose_buffer)` as
  today.
- **Code mode** — render a one-line status widget:
  `writing <lang> · <N> lines` (dim style; `<lang>` is `_lang` or
  the word `code` if empty).

Code Panels stop printing to `_console` mid-stream. Instead, each
closed fence appends its rendered `Panel` to an ordered list of
segments alongside the prose chunks that preceded/followed it. On
`_close_live`, Live tears down alt-screen once and the segment list
is replayed in order to the normal console.

## Design decisions

- **Segment model:** `self._segments: list[str | Panel]`. Strings are
  prose chunks to be rendered as `Markdown` at commit time; Panels
  are already-rendered code blocks. Chosen over a dataclass for
  simplicity — two types, discriminated by `isinstance`.
- **Where prose segments close:** at fence-open. When
  `_handle_line` detects `\`\`\`` with `_in_code=False`, push
  `_prose_buffer` to `_segments` (if non-empty), reset
  `_prose_buffer`, swap Live renderable to the status widget.
- **Where Panels land:** `_render_block` appends the Panel to
  `_segments` instead of `_console.print(panel)`. After the Panel
  appends, swap Live renderable back to the Markdown tail (prose
  buffer is empty → renders as empty until next token arrives).
- **Where Live opens:** first call to `feed()` on a new response,
  regardless of whether the first content is prose or code. Opening
  becomes unconditional-on-render_markdown at the top of `feed()`.
- **Status widget:** a `Text` renderable, e.g.
  `Text(f"writing {lang} · {n} lines", style="dim")`. Regenerated
  each `_update_live` call so the line count stays current. No
  spinner — the counter ticking is motion enough.
- **Line count source:** `len(self._code_lines)`, already tracked.

## Changes

### `headroom.py`

1. **New state** in `__init__`: `self._segments: list[str | Panel] =
   []`. Drop the mid-stream `_console.print(panel)` call site.

2. **`_open_live`**: unchanged body, but called from the top of
   `feed()` (not lazily from the prose branch). Still gated on
   `_render_markdown` and `_live is None`.

3. **`_update_live`**: branch on `_in_code`.
   - Prose mode: existing tail-follow Markdown.
   - Code mode: `self._live.update(self._status_widget())`.

4. **New `_status_widget(self) -> Text`**: builds the dim one-liner
   from `self._lang` and `len(self._code_lines)`.

5. **`_handle_line`** fence-open branch (around `headroom.py:235`):
   instead of `self._close_live()`, push pending prose to segments
   and swap the Live renderable:
   ```python
   if self._prose_buffer:
       self._segments.append(self._prose_buffer)
       self._prose_buffer = ""
   self._update_live()  # now renders the status widget
   ```

6. **`_render_block`**: build the `Panel` as today, but append to
   `self._segments` instead of printing. After append, call
   `_update_live()` to swap back to prose rendering (empty buffer
   until next token).

7. **`_close_live`**: tear down Live once, then replay segments in
   order to `_prose_console`:
   ```python
   for seg in segments:
       if isinstance(seg, str):
           _prose_console.print(Markdown(seg))
       else:
           _prose_console.print(seg)
   ```
   Any trailing `_prose_buffer` is appended to segments before
   replay. Keep the `try/finally` lifecycle from the prior fix.

### `tests/`

No changes expected — observable output to non-Live callers is
unchanged, and no test currently asserts on Live-specific ANSI.
Update only if a snapshot breaks.

## Edge cases

- **Response starts with a fence.** First content is a code line;
  Live opens, `_in_code` flips true, status widget renders. No prose
  segment first. Natural.
- **All code, no prose.** Single Panel segment. Alt-screen shows
  status widget the whole time; commits one Panel on close.
- **Unclosed fence at `finish()`.** Existing `_render_block` call in
  `finish()` already handles it; Panel lands in segments, commits in
  order on close.
- **Ctrl+C mid-stream.** `finish()` runs, pushes any pending prose
  to segments, commits whatever we have in order. Prior behavior
  (partial prose in scrollback followed by `[interrupted]`) is
  preserved.
- **Empty response.** Live opens and immediately closes with no
  segments. Brief alt-screen flash. Acceptable; empty responses are
  already pathological.
- **`render_markdown: false`.** Never touches Live or segments.
  Unchanged.

## Done when

- A prose → code → prose reply streams without any alt-screen
  flicker at the fence boundaries.
- During code streaming, a dim `writing <lang> · <N> lines` line is
  visible in the Live region and the counter increments as code
  arrives.
- After streaming ends, scrollback shows prose and code Panels
  interleaved in the correct order, each rendered once.
- Ctrl+C mid-stream preserves partial output in correct order.
- Non-TTY and `render_markdown: false` paths unchanged.

## Testing

- `python -m pytest tests/ -x -q` — should stay green.
- Manual smoke:
  - Long prose with no code — baseline regression check.
  - Prose → fenced python → prose → fenced bash → prose. Watch for
    flicker at boundaries (should be none). Confirm both Panels
    land in order with prose between.
  - All-code reply. Status widget visible during; one Panel in
    scrollback after.
  - Ctrl+C during a code block. Unclosed fence commits as a Panel;
    preceding prose commits before it.
  - Very long code block (>viewport). Status widget is one line so
    no overflow concern, but confirm the counter updates smoothly.

## Rollback

Single commit revert. No config, schema, or deps touched.

## Alternatives considered (rejected)

- **Stream code lines live inside a Panel.** Natural but Rich's
  Panel + Syntax renderable doesn't tolerate partial content well,
  and wrapping behavior differs between partial and final renders.
  The status widget sidesteps it entirely.
- **Render code in alt-screen as plain text then re-render as Panel
  on close.** Double work and visible "plain → styled" flip as the
  final commit lands on normal scrollback. Status widget is cleaner.
- **Nested Lives (one outer for response, inner for code).** Rich
  doesn't support nested Live; would require custom renderable
  composition. Not worth it.

## Files that may need edits

- `headroom.py` — the methods listed above.
- `tests/` — only if a snapshot asserts on Live ANSI.
