# Reactive input prompt

> **Status: planned on `reactive-prompt`.** Drafted 2026-04-23.
> Stacks on `prose-polish`. Upgrades the REPL prompt from a
> static glyph into a live signal: color reflects context fill
> (reusing toolbar thresholds), glyph reflects resolved think
> state. Cosmetic-only; no streaming, display, or toolbar
> changes.

## Why

The input prompt is the one UI element the user stares at
continuously. Today it's a static `> ` that says nothing.
Two pieces of state the user currently has to look elsewhere
for — or remember — can live on the prompt glyph for free:

1. **Context fill.** Toolbar already computes a 3-band color
   (dim / yellow / red at 70 / 90%). When you're at 85% and
   typing a long follow-up, you'd like to know *at the cursor*
   that the window is filling — not have to glance down at
   the toolbar.
2. **Resolved think state.** `/think` and per-model config
   both feed an effective on/off. The user's lived setup has
   thinking-off as the common case (31b default) and
   thinking-on as the opt-in. Making the prompt glyph reflect
   that turns "did I turn thinking on for this turn?" from a
   mental checkpoint into a visual one.

The semantic mapping is the point: **quiet when off, busy
when on**. `>` stays as the off-state glyph — it isn't dated
leftover, it's deliberately minimal because you're in
minimal mode. `❯` is earned when you've paid the think tax.

## Collision with `prose-polish`

`plans/prose-polish.md` currently includes a prompt-glyph
swap: replace `> ` with `❯ ` at
[headroom.py:1179](headroom.py:1179). `reactive-prompt` owns
the prompt glyph going forward: both `>` (off) and `❯` (on)
live here, chosen per-turn from think state.

**Resolution: `prose-polish` drops the prompt-glyph item
entirely.** The remaining four items in `prose-polish`
(inline code, list markers, blockquotes, horizontal rules)
are unaffected. This must be reflected in `prose-polish`'s
diff before it merges, regardless of ship order between the
two plans. Order in the roadmap is `prose-polish` first,
then `reactive-prompt`, so the edit is: strip the glyph-swap
section from `prose-polish` before it ships.

## Approach

Single branch `reactive-prompt`, one commit.

**Factor two helpers** at module scope so toolbar and prompt
share truth:

1. `_context_color(state: ChatState) -> str` — returns the
   ANSI color code for the current context fill, using the
   toolbar's existing thresholds. Replaces the inline
   `if/elif/else` at [headroom.py:878-883](headroom.py:878).
2. `_effective_think(state: ChatState) -> bool | None` —
   returns the resolved think value, mirroring the logic at
   [headroom.py:718](headroom.py:718):
   ```python
   return state.think if state.think is not None else state.resolved_model_cfg.get("think")
   ```

**Build the prompt** with a `_format_prompt(state) -> ANSI`
helper near the `repl` function:

```python
def _format_prompt(state: ChatState) -> ANSI:
    color = _context_color(state)
    glyph = "❯" if _effective_think(state) is True else ">"
    return ANSI(f"{color}{BOLD}{glyph}{RESET} ")
```

Glyph logic:
- `_effective_think(state) is True` → `❯` (thinking on)
- Otherwise (`False` or `None`) → `>` (thinking off or
  Ollama-decides fallback)

The `None` case falls under `>` deliberately: when resolution
is "let Ollama decide," behavior is effectively the
off/lighter case for almost every model, so the quiet glyph
is the honest default.

**Continuation prompt** at
[headroom.py:1200](headroom.py:1200) uses the same color, no
glyph change (think state can't flip inside a `"""` block
because slash commands only run after line capture):

```python
ANSI(f"{_context_color(state)}{DIM}...{RESET} ")
```

The `DIM` attribute keeps the continuation visually
subordinate to the primary prompt even when both share a
color.

### What's deliberately not in scope

- **Model name in the prompt prefix.** Covered by
  `turn-separators` on each separator; adding it to the
  prompt would be redundant and eat input width on every
  line.
- **Changing the toolbar's color logic.** The helper extracts
  what's already there; no behavior change in the toolbar.
- **Reacting to thinking/streaming state mid-turn.** Prompt
  isn't displayed during a turn, so this is a non-question.
- **New thresholds or new colors.** Same 70 / 90 bands as
  toolbar. If those need tuning, they tune in one place for
  both.
- **Glyph that reacts to more than two think states.** Kept
  binary: on vs. not-on. No `❯❯` heavy variant, no `›` for
  explicit-off-vs-auto. Flagged as follow-up if lived use
  reveals a need.

## Impact surface

- **`render_toolbar`** at [headroom.py:873](headroom.py:873) —
  color computation at [headroom.py:878-883](headroom.py:878)
  replaced by `color = _context_color(state)`. Byte-identical
  output; safety of the refactor is in the test net.
- **`repl` prompt call** at
  [headroom.py:1178-1180](headroom.py:1178) — replaced with
  `session.prompt(_format_prompt(state))`. Re-evaluates per
  loop iteration (same pattern as today), so `/think`,
  `/model`, and context-fill changes reflect on the next
  prompt.
- **`repl` continuation prompt** at
  [headroom.py:1200](headroom.py:1200) — replaced with the
  colored `...` form above.
- **`state.resolved_model_cfg`** — already populated and
  refreshed by `refresh_model_config()` whenever `/model`
  switches. Our helper reads from it; no new state, no new
  refresh points.
- **`NO_COLOR`** — `DIM`, `YELLOW`, `RED`, `BOLD`, `RESET`
  are all zeroed at [headroom.py:80](headroom.py:80). Prompt
  degrades to plain text `> ` or `❯ ` with no escape codes.
  The structural signal (`>` vs `❯`) survives.
- **Non-TTY stdin** — prompt_toolkit requires a TTY for
  `session.prompt` anyway, so there's no non-TTY prompt
  case to degrade.
- **Glyph width jog.** `>` (1 col) vs `❯` (1 col) are the
  same visible width, so `/think on|off` doesn't actually
  shift the cursor start column. Nice accident of the
  glyph choice.
- **Edge: session.prompt accepting ANSI callable.**
  prompt_toolkit supports both `ANSI("...")` and callables;
  today we pass a freshly-constructed `ANSI` each iteration
  from the f-string. `_format_prompt(state)` returns `ANSI`
  the same way. No behavior change.

## Changes

1. **Extract `_context_color`** near
   [headroom.py:873](headroom.py:873):
   ```python
   def _context_color(state: ChatState) -> str:
       total = state.num_ctx
       pct = (state.context_tokens / total * 100) if total else 0
       if pct >= 90:
           return RED
       if pct >= 70:
           return YELLOW
       return DIM
   ```

2. **Update `render_toolbar`** at
   [headroom.py:878-883](headroom.py:878) to use the helper:
   ```python
   color = _context_color(state)
   ```
   (Drop the inline `pct` computation where no longer needed;
   keep it for the `pct:.0f` display in `content`.)

3. **Add `_effective_think`** near `_context_color`:
   ```python
   def _effective_think(state: ChatState) -> bool | None:
       if state.think is not None:
           return state.think
       return state.resolved_model_cfg.get("think")
   ```

4. **Add `_format_prompt`** and `_format_continuation_prompt`
   near the `repl` function:
   ```python
   def _format_prompt(state: ChatState) -> ANSI:
       color = _context_color(state)
       glyph = "❯" if _effective_think(state) is True else ">"
       return ANSI(f"{color}{BOLD}{glyph}{RESET} ")

   def _format_continuation_prompt(state: ChatState) -> ANSI:
       return ANSI(f"{_context_color(state)}{DIM}...{RESET} ")
   ```

5. **Swap the prompt call** at
   [headroom.py:1178-1180](headroom.py:1178):
   ```python
   line = session.prompt(_format_prompt(state))
   ```

6. **Swap the continuation call** at
   [headroom.py:1200](headroom.py:1200):
   ```python
   cont = session.prompt(_format_continuation_prompt(state))
   ```

7. **Update `prose-polish`** before it ships: remove the
   prompt-glyph swap item and the corresponding line-1179
   diff. Other four items unchanged.

## Done when

- Prompt glyph is `❯` when `_effective_think(state) is True`
  and `>` otherwise.
- `/think on` flips the glyph to `❯` on the next prompt.
  `/think off` flips it back. `/think auto` keeps the
  per-model config's value.
- `/model` switch refreshes `resolved_model_cfg`; the glyph
  reflects the new model's think default on the next
  prompt.
- Prompt color is dim under 70% context, yellow at 70-89%,
  red at ≥90%. Same bands as the toolbar.
- Toolbar color behavior is byte-identical to before (proof
  of the refactor's safety).
- Continuation `...` uses the same color as the primary
  prompt and is dimmed.
- `NO_COLOR=1 headroom` shows plain `> ` or `❯ ` with no
  escape codes.
- `python -m pytest tests/ -x -q` stays green.

## Testing

Automated: `python -m pytest tests/ -x -q`. Consider a
lightweight unit test for `_context_color` (the three
threshold bands) and `_effective_think` (state override
vs. model default vs. unknown-model None). Defer the call
to implementation — match style of existing tests.

### Manual smoke tests

1. **Baseline off.** Start with `gemma4:31b` (think=False
   per MODEL_CONFIG). Expect `> ` prompt.
2. **`/think on`.** Toggle on. Expect `❯ ` on next prompt.
3. **`/think off`.** Back to `> `.
4. **`/think auto`.** Back to model default — `> ` for 31b.
5. **Model switch.** `/model gemma4:26b` (think=True).
   Expect `❯ ` on next prompt without needing `/think`.
   Switch back to 31b, expect `> `.
6. **Context color bands.** Artificially approach thresholds:
   long conversation or large `/load`. Verify prompt color
   matches toolbar color at 70% and 90% crossings. Both
   should flip at the same turn (same threshold source).
7. **`clear`.** Resets context_tokens to 0. Expect prompt
   color returns to dim.
8. **Multiline continuation.** Open a `"""` block; expect
   `...` in the same color as the primary prompt, but
   dimmed. `/think` cannot run inside the block (slash
   commands only fire after line capture), so no glyph
   change mid-block is possible — verify it doesn't happen
   anyway.
9. **`NO_COLOR`.** `NO_COLOR=1 headroom`; expect plain `> `
   or `❯ ` with no escape codes; `cat -v` on a captured
   scrollback confirms.
10. **Unknown model.** Load a model not in `MODEL_CONFIG`
    whose parent model isn't either (falls through to
    `DEFAULT_MODEL_CONFIG` with `think: None`). Expect `> `
    (None → off-glyph branch).

## Rollback

Single-commit branch. Revert is trivial:

- No save-file schema change.
- No config change.
- No dependency change.
- No HTTP/API change.
- `prose-polish` coordination: if `reactive-prompt`
  reverts, the `>` prompt stays plain; `prose-polish`'s
  original glyph-swap item can be re-instated in a
  follow-up if desired.

## Alternatives considered (rejected)

- **Color = think state, glyph = context.** Wrong weight.
  Context urgency is the action signal (red = do something);
  think state is informational. Color should carry the loud
  channel.
- **Three glyphs (on / off / auto).** `None` is rare in
  practice (unknown models only) and behaves off-ish.
  Collapsing None into the off glyph keeps the mapping
  binary and honest.
- **Heavy double-chevron `❯❯` for think on.** Real but small
  width jog (`❯❯ ` vs `> `), and visually busier than it
  earns. Single glyph swap conveys the same bit.
- **Model name in the prompt prefix.** Covered by
  `turn-separators`. Putting it here too would duplicate the
  signal and eat input width continuously.
- **Put think state in the toolbar instead of the prompt.**
  Toolbar is already carrying context fill + tok/s + token
  count; adding a fourth field dilutes it. The prompt is a
  better home for a single-bit state signal because it's at
  the cursor.
- **Reuse the existing `style` dict
  (`Style.from_dict(...)`) for the prompt** instead of
  `ANSI(...)`. Current pattern uses `ANSI()` at both
  [headroom.py:1179](headroom.py:1179) and
  [headroom.py:1200](headroom.py:1200); matching it avoids
  a style-system split.
