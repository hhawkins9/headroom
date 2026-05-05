# Bottom toolbar (A1 — static, prompt-bound)

> **Status: planned.** Drafted 2026-04-20. Migrate the per-turn
> context/progress/tok-s readout into a `prompt_toolkit`
> `bottom_toolbar` pinned above the input prompt. Toolbar only
> exists while the prompt is active; nothing changes mid-stream.
> Prereq for `bottom-toolbar-a2.md`.

## Why

Today `render_status_line` prints once after every reply
(`headroom.py:621`). The result is a status line that lives in
scrollback forever — useful when it was printed, noise five turns
later when the user is re-reading an earlier answer. The bar also
doesn't exist *before* the first reply, so a fresh session shows no
context budget at all until the first turn completes.

A `bottom_toolbar` reverses both properties: the readout is always
visible at the moment it matters (while you're deciding what to type
next) and leaves no residue in scrollback. Chat history stays pure —
just user input, model replies, and green gutter dividers.

The scrollback-safety constraint from `plans/shipped/live-
scrollback-fix.md` is preserved: `bottom_toolbar` is a
prompt_toolkit-native layer that does not use alt-screen and does
not interfere with the Live alt-screen we already open during
streaming.

## Approach

`PromptSession(bottom_toolbar=callable)` accepts a zero-arg callable
that returns formatted text; prompt_toolkit re-invokes it on every
redraw (resize, keystroke, etc.). We pass a closure over `state` so
the toolbar reflects live `context_tokens`, `num_ctx`,
`last_eval_count`, and `last_eval_duration_ns`.

`render_status_line` already does the formatting work. Factor out a
`render_toolbar(state)` that returns the same content as a
prompt_toolkit `ANSI` (or `FormattedText`) so existing color logic
(dim/yellow/red thresholds) reuses unchanged. The existing function
stays, still callable for debugging, but its call site at
`headroom.py:621` is removed.

### Narrow-terminal behavior

The toolbar is one row. On narrow terminals prompt_toolkit will
truncate. Prefer graceful degradation over truncation: when
`shutil.get_terminal_size().columns` drops below a threshold, drop
segments in order `tok/s` → total → used-count → pct-number,
keeping the bar + percent as the floor. Done inside
`render_toolbar`; no prompt_toolkit config needed.

### What the toolbar shows

Same fields as `render_status_line` today:

- 8-cell block bar (`_ctx_bar`)
- `pct%`
- `used / total tokens`
- `tok/s` (last turn, same source as today — `last_eval_count /
  last_eval_duration_ns`)

Color thresholds are unchanged: dim < 70%, yellow 70–90%, red ≥90%.

### When it updates

`bottom_toolbar` redraws on every prompt_toolkit event loop tick —
keystrokes, resize, completion-menu open/close. After a reply
lands, we return to the prompt and the toolbar reflects the new
numbers immediately. No polling, no timers.

Mid-stream, there is no prompt, so the toolbar is not visible. This
is the A1/A2 split — see `bottom-toolbar-a2.md` for the live-
during-stream follow-up.

## Changes

### `headroom.py`

1. **Add `render_toolbar(state)`** next to `render_status_line`
   (`headroom.py:638`). Same logic; returns `prompt_toolkit.ANSI`
   (or `FormattedText`) instead of a plain string. Internal
   `_ctx_bar` and threshold code is shared — extract a small
   helper if the duplication feels worth it, otherwise inline.

2. **Wire into `PromptSession`** at `headroom.py:907-911`:

   ```python
   session: PromptSession = PromptSession(
       history=InMemoryHistory(),
       completer=_SlashCompleter(),
       complete_while_typing=False,
       bottom_toolbar=lambda: render_toolbar(state),
   )
   ```

3. **Remove the post-stream status print** at `headroom.py:621`.
   The toolbar now carries that information. Keep
   `render_status_line` itself for one release in case we want it
   back for non-TTY runs (see below); remove in a follow-up if
   nothing consumes it.

4. **Non-TTY guard.** `bottom_toolbar` does nothing useful when
   stdout isn't a terminal (piped output, redirected to a file).
   `PromptSession` already handles non-TTY input gracefully, but
   to preserve the old behavior for pipe-to-file consumers, fall
   back to the post-stream `print(render_status_line(state))`
   when `not sys.stdout.isatty()`. One branch around
   `headroom.py:621`.

### No changes needed

- `stream_chat` streaming loop — untouched. Toolbar is
  prompt-bound; streaming runs between prompts.
- `CodeBlockStreamer` / Live alt-screen — untouched.
- `_SlashCompleter`, completion menu — prompt_toolkit layers
  toolbar below the completion menu cleanly.
- Save-file schema, config, CLI flags — nothing.
- `requirements.txt` — prompt_toolkit already does the work.

## Done when

- Fresh session shows the toolbar immediately with `0%  ·  0 /
  <num_ctx> tokens` — no tok/s segment yet.
- After a reply, the toolbar updates to the new token count +
  tok/s without a duplicate line being printed above the prompt.
- Scrollback of a finished session contains only user input,
  model replies, and gutter dividers — no status lines.
- Resizing the terminal redraws the toolbar in place.
- At narrow widths (~60 cols and below), toolbar drops
  `tok/s`/total first, keeping the bar legible.
- Slash-completion menu still opens *above* the prompt; toolbar
  remains visible below it.
- Mid-stream behavior is identical to today (spinner, gutter,
  tokens streaming in) — toolbar disappears with the prompt and
  reappears when the prompt returns.
- Piping `headroom` output to a file (`headroom > log.txt`)
  still yields a per-turn status line in the log.

## Testing

- `python -m pytest tests/ -x -q` — green.
- Add a unit test for `render_toolbar`:
  - Zero tokens / fresh state → no tok/s segment, 0% bar.
  - Known `prompt_eval_count + eval_count` → correct pct/color
    bucket.
  - Narrow-width fallback (mock `shutil.get_terminal_size`) →
    returns the shortened form.
- Manual smoke:
  - Fresh session: toolbar visible, 0%, no tok/s.
  - One short reply: toolbar reflects new counts + tok/s.
  - Long reply that fills scrollback: toolbar stays put while
    history scrolls above; no duplicate status lines appear.
  - Resize narrow → toolbar collapses segments, doesn't wrap to
    two rows.
  - `headroom > out.txt` then run one turn: `out.txt` contains
    the reply + status line (non-TTY path).
  - `/load` a long saved conversation: toolbar reflects the
    carried `context_tokens` before the first new turn.

## Branch workflow

Land A1 on a dedicated branch, `toolbar-a1`, branched from `main`.
Do not merge to `main` until after side-by-side testing against A2.

```
git checkout main
git checkout -b toolbar-a1
# implement, commit
```

Testing A1 in isolation is `git checkout toolbar-a1 && python
headroom.py`. Returning to the pre-toolbar build is `git checkout
main`. A2 (see `bottom-toolbar-a2.md`) branches from `toolbar-a1`,
not from `main`, so its diff against `toolbar-a1` stays small and
review-friendly.

When a winner is chosen, merge that branch into `main` and delete
the other. If A2 wins, A1's commit rides along inside A2's history
— no separate merge of A1 needed.

## Rollback

**Single commit on `toolbar-a1`.** Revert restores:

- The `print(render_status_line(state))` line at the current
  `headroom.py:621`.
- `PromptSession` constructor without `bottom_toolbar=`.
- Deletes `render_toolbar` and the non-TTY branch.

No save-file, config, or CLI-flag changes in this plan, so there
is no data- or interface-compatibility concern on rollback. A user
with a rolled-back binary reading a save file written under the
toolbar build sees identical behavior.

If only the *visual* behavior is unwanted but the non-TTY
improvement is fine, a partial rollback is: restore the `print`
call at `headroom.py:621` unconditionally and remove the
`bottom_toolbar=` kwarg. `render_toolbar` and the non-TTY branch
can stay as dead code or be pruned — no runtime effect either way.

## Alternatives considered (rejected)

- **Keep printing the status line and also show a toolbar.**
  Double-display. The whole point is to remove the scrollback
  residue; keeping both defeats it.
- **Draw the toolbar with raw ANSI cursor-save/restore outside
  prompt_toolkit.** Fragile across terminals; fights with
  prompt_toolkit's own redraws during completion menus. Using the
  built-in `bottom_toolbar` is the idiomatic path.
- **Rich `Layout` with a persistent `Live` for the whole app.**
  That's option B from the UX discussion — requires alt-screen,
  breaks scrollback, relitigates the fix in `plans/shipped/live-
  scrollback-fix.md`. Not this plan.

## Files that may need edits

- `headroom.py` — `render_toolbar` addition, `PromptSession`
  kwarg, removal (or non-TTY guard) of the post-stream status
  print.
- `tests/` — one or two cases for `render_toolbar`.
