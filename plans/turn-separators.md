# Turn separators & thinking transition

> **Status: planned on `turn-separators`.** Drafted 2026-04-23.
> Cosmetic polish of the two existing divider moments on the
> streaming path: the assistant separator at
> [headroom.py:773](headroom.py:773) / [headroom.py:786](headroom.py:786)
> and the thinking→prose transition at
> [headroom.py:794](headroom.py:794). No structural changes, no
> alt screen, no Rich Live, no new deps.

## Why

Two friction points in lived scrollback:

1. **The assistant separator is information-poor.** It says
   *which model* replied but not *when* and not *which turn*.
   In a long session, scrolling back to find "the reply two
   turns ago about X" is purely by-eye pattern matching on
   prose. A turn number and `HH:MM` stamp on the rule turns
   the separator into an index.
2. **The thinking→prose transition is a literal `---`.** It
   reads as raw markdown debris rather than a deliberate UI
   element, and it throws away information we can cheaply
   capture — how long the model spent thinking. Replacing it
   with `thought for 3.2s` makes the transition feel
   intentional *and* tells you something worth knowing.

(A third item — echoing a `you ────` marker for user turns —
was considered and rejected: prompt_toolkit already leaves the
submitted line in scrollback, so a second marker for the same
event is visual noise, not rhythm.)

## Collision with `prose-polish`

`plans/prose-polish.md` is drafted (not shipped) and also
edits [headroom.py:794](headroom.py:794), replacing `---` with
a full-width dim unicode rule as part of its HR treatment. Our
plan replaces the same line with `thought for Xs`. These are
incompatible choices for the same output.

Resolution: **this plan takes precedence on line 794.** A
timed, labeled transition is strictly more informative than a
generic rule, and the "HR-looking separator" motivation in
prose-polish was about visual consistency with markdown `---`
spans — which is less load-bearing than naming the transition
correctly. If `prose-polish` ships first, its line-794 change
gets overwritten by this one and should be removed from its
diff. If `turn-separators` ships first, `prose-polish` drops
its thinking-trail item (sections marked "HR-vs-thinking
separator swap" in that plan).

## Approach

Single branch `turn-separators`, one commit.

**Turn counter** — add `turn_count: int = 0` to `ChatState`
([headroom.py:202](headroom.py:202)). Increment *once per
assistant reply* at the point we append to `messages`
([headroom.py:824](headroom.py:824)), so tool-use sub-rounds
(if/when they exist) and rolled-back empty replies don't
inflate it. Reset to 0 inside `ChatState.reset()`
([headroom.py:225](headroom.py:225)) so `clear` re-zeros.

**Separator format** — render as:

```
{model} · turn {n} · {HH:MM} {trail}
```

where `n = state.turn_count + 1` (the reply about to stream
is the next turn) and the trail is `─ * (width - visible_len
- 1)`. Style stays `dim green` via `_console.print`, which
Rich already zeroes under `NO_COLOR` per the comment at
[headroom.py:70](headroom.py:70). `_console.width` already
handles non-TTY gracefully (falls back to 80).

**Thinking timing** — track a local `thinking_start: float |
None = None` in the stream loop. Stamp it with
`time.monotonic()` the first time we emit a thinking chunk
(inside the `if first_token` branch of the `thought` path at
[headroom.py:770](headroom.py:770)). At the transition
([headroom.py:794](headroom.py:794)), compute
`elapsed = time.monotonic() - thinking_start` and emit:

```python
print(f"{RESET}\n{DIM}── thought for {elapsed:.1f}s ──{RESET}\n", flush=True)
```

No dependency on `eval_duration` from the done chunk — that
only arrives after prose is done streaming, so it's useless
for a mid-stream transition. Monotonic wall-clock is accurate
enough for a UI label and avoids the "probably isn't
available" hedge from the original sketch.

### What's deliberately not in scope

- **Alt screen / Rich Live / any structural streaming rework.**
- **User turn echo.** Rejected above.
- **A dedicated `ThinkingTransition` helper / new module.** One
  local variable and one edited print line don't need one.
- **Localizing the timestamp format** beyond `HH:MM`. `%H:%M`
  via `time.strftime` is fine.
- **Changing the `dim green` style choice.** Orthogonal.

## Impact surface

- **`ChatState` dataclass** ([headroom.py:202](headroom.py:202)) —
  one new field, one new line in `reset()`. `/save` and `/load`
  touch `messages` and `context_tokens` but don't currently
  serialize every `ChatState` field, so confirm in the save/load
  code that `turn_count` either (a) gets persisted, or (b) gets
  reset to match the loaded message count. Option (b) is
  simpler: on load, set `turn_count = sum(1 for m in messages
  if m["role"] == "assistant")`. Plan picks (b).
- **Assistant reply append site** ([headroom.py:824](headroom.py:824)) —
  bump `state.turn_count += 1` inside the `if assistant_content`
  branch so interrupted/empty replies don't count.
- **Both `first_token` branches** ([headroom.py:770-773](headroom.py:770),
  [headroom.py:783-786](headroom.py:783)) compute `trail` from
  `_console.width - len(state.model) - 3`. Both need updating
  to the new label; factor into a local `_format_separator(state)
  -> str` helper defined near the stream loop to avoid drift
  between the two call sites.
- **Thinking transition** ([headroom.py:794](headroom.py:794)) —
  one-line swap, plus one `thinking_start` local added near
  `first_token = True` at [headroom.py:746](headroom.py:746).
- **`NO_COLOR`** — `DIM` is already zeroed at
  [headroom.py:80](headroom.py:80); Rich `_console` honors it
  for the separator. Both paths degrade to plain text
  automatically; the structural info (turn, time, "thought for
  Xs") remains.
- **Non-TTY (`headroom > out.txt`)** — the wrap-math already
  degrades via `_console.width`; ANSI via `DIM`/`RESET` is
  emitted into the pipe as-is today (unchanged by this plan).
  If that's unwanted, it's a separate change.
- **`/save` and `/load`** — covered above. `turn_count`
  reconstitutes from message count on load; not written to the
  save file.

## Changes

1. **Add `turn_count: int = 0`** to `ChatState` at
   [headroom.py:202](headroom.py:202) near the other counters.

2. **Reset in `ChatState.reset()`** at
   [headroom.py:225](headroom.py:225):
   ```python
   self.turn_count = 0
   ```

3. **Add `_format_separator(state) -> str`** near the stream
   loop (before the `for line in resp` block), producing the
   `{model} · turn {n} · {HH:MM}` label and trailing `─` fill:
   ```python
   def _format_separator(state: ChatState) -> str:
       label = f"{state.model} · turn {state.turn_count + 1} · {time.strftime('%H:%M')}"
       fill = max(1, _console.width - len(label) - 1)
       return f"{label} {'─' * fill}"
   ```
   (Confirm `time` is already imported; if not, add it.)

4. **Replace both separator renderings** at
   [headroom.py:772-773](headroom.py:772) and
   [headroom.py:785-786](headroom.py:785) with:
   ```python
   _console.print(_format_separator(state), style="dim green")
   ```

5. **Add `thinking_start: float | None = None`** as a local
   near [headroom.py:750](headroom.py:750).

6. **Stamp `thinking_start`** inside the thinking `first_token`
   branch at [headroom.py:770](headroom.py:770), right after
   `was_thinking = True`:
   ```python
   thinking_start = time.monotonic()
   ```

7. **Swap the transition line** at
   [headroom.py:794](headroom.py:794):
   ```python
   elapsed = time.monotonic() - (thinking_start or time.monotonic())
   print(f"{RESET}\n{DIM}── thought for {elapsed:.1f}s ──{RESET}\n", flush=True)
   ```

8. **Bump `turn_count`** at
   [headroom.py:824](headroom.py:824), inside the
   `if assistant_content:` branch, after the `messages.append`:
   ```python
   state.turn_count += 1
   ```

9. **Reconstitute on load** — in the `/load` path, after
   `state.messages` is populated, set:
   ```python
   state.turn_count = sum(1 for m in state.messages if m["role"] == "assistant")
   ```
   (Locate the exact line by searching for where `/load`
   assigns `state.messages`.)

## Done when

- Assistant separator reads `{model} · turn N · HH:MM ────…`
  at the correct terminal width.
- Turn number increments on each real assistant reply.
- `clear` resets the turn number to 0 (next reply shows
  `turn 1`).
- Interrupted / empty replies (rolled back at
  [headroom.py:835](headroom.py:835)) do **not** bump the
  counter.
- `/load` of a saved session shows `turn N+1` on the next
  reply, where N is the count of assistant messages in the
  loaded file.
- Thinking→prose transition reads `── thought for X.Ys ──`
  (dim) instead of `---`.
- `NO_COLOR=1 headroom` produces plain-text separators and
  transition with the structural info intact.
- `headroom > out.txt` doesn't error; structural info present
  in the file (ANSI behavior unchanged from today).
- Existing tests stay green: `python -m pytest tests/ -x -q`.

## Testing

Automated: `python -m pytest tests/ -x -q` — no new test file
required; the changes are on the interactive streaming path,
which has no existing unit coverage. A lightweight unit test
for `_format_separator(state)` (label shape, trail length)
would be cheap and worth adding if it fits the style of
existing tests; defer the decision to implementation.

### Manual smoke tests

1. **Turn counter basics.** Start a session, send three
   messages. Expect `turn 1`, `turn 2`, `turn 3` on the
   respective separators.
2. **`clear` reset.** After turn 3, run `clear`, send a
   message. Expect `turn 1`.
3. **Interrupted reply.** Ask a long question, `Ctrl+C`
   mid-stream before any prose emits. Expect no counter bump
   (next real reply is still the same turn number it would
   have been).
4. **Thinking round trip.** `/think on`, ask a question that
   triggers thinking. Expect `── thought for X.Ys ──` between
   the dim italic thinking trail and the prose; duration
   looks plausible.
5. **No-thinking round trip.** `/think off`, ask any question.
   Expect no transition label (prose starts directly under
   the separator).
6. **`NO_COLOR`.** `NO_COLOR=1 headroom`; confirm separator
   reads as plain `{model} · turn 1 · HH:MM ────` and
   transition reads as plain `── thought for X.Ys ──` with
   no escape codes (`cat -v` the scrollback if needed).
7. **Pipe.** `headroom <<< "hi" > out.txt`; confirm no error
   and the file contains the separator text (ANSI behavior
   unchanged from today).
8. **`/save` + `/load`.** Send three messages, `/save`,
   `/load` in a fresh process. Expect the next reply shows
   `turn 4`.
9. **Narrow terminal.** Resize to 40 cols mid-session. Expect
   the label wraps or truncates gracefully (trail shrinks to
   1; the label itself may overflow — acceptable).

## Rollback

Single-commit branch. Revert is trivial:

- No save-file schema change (`turn_count` reconstituted on
  load, not persisted).
- No config change.
- No dependency change.
- No HTTP/API change.

If the separator label turns out to be too busy in lived use,
drop the `· turn N` or `· HH:MM` component as a follow-up,
not a revert.

## Alternatives considered (rejected)

- **Echo a `you ────` separator for user turns.** Rejected:
  prompt_toolkit leaves the submitted line in scrollback;
  adding a rule directly underneath duplicates the boundary
  for the same event.
- **Use `eval_duration` from the done chunk for thinking
  timing.** Rejected: arrives after prose streaming finishes,
  useless for a mid-stream transition label. Monotonic
  wall-clock from the first thinking chunk is always
  available and accurate enough.
- **Render the transition as a full-width dim rule (the
  `prose-polish` choice).** Rejected: a labeled, timed
  transition carries information a rule doesn't. See
  "Collision with prose-polish" above.
- **Persist `turn_count` in the save file.** Rejected:
  reconstituting from `sum(assistant messages)` on load is
  simpler and can't drift from the actual message count.
- **Present-tense `── thinking ──` label.** Rejected: the
  transition fires *after* thinking ends. Past tense is
  honest.
- **Count tool-use sub-rounds as their own turns.** Out of
  scope — there are no tool-use rounds in headroom today.
  Revisit if/when they land.
