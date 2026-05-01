# Roadmap

**2026-05-01 — Opened to all Ollama models.** The hardcoded Gemma 4 default is gone; `headroom` now prompts for a model interactively when none is configured. Testing this across several days on the `hh-dev` branch before merging back to main.

> **Status: nothing in flight.** Shipped history lives in
> `plans/shipped/`, deferred plans in `plans/archived/`.

## Next up

1. **`think-display`** — unified thinking pipeline for both
   Ollama-native `msg["thinking"]` and qwen-style raw
   `<think>…</think>` tags in `content`. Adds a
   `/think-show [hide|dim|full]` command (alias `/ts`) and
   a `_ThinkSplitter` streaming state machine so qwen's
   chain-of-thought renders like gemma's rather than leaking
   raw tags. See `plans/think-display.md`.
2. **`turn-separators`** — richer assistant separator
   (`model · turn N · HH:MM ────`) and timed thinking→prose
   transition (`── thought for X.Ys ──`). Small, single-file,
   cosmetic. See `plans/turn-separators.md`.
3. **`prose-polish`** — inline code, list markers,
   blockquotes, horizontal rules. Four markdown constructs
   on the regex-substitution pipeline. See
   `plans/prose-polish.md`. **Two items to drop before it
   ships:** (a) the "HR-vs-thinking separator swap"
   sections mentioning [headroom.py:794](headroom.py:794)
   — owned by `turn-separators`; (b) the prompt-glyph swap
   at [headroom.py:1179](headroom.py:1179) — owned by
   `reactive-prompt`. The remaining four markdown items
   stand unchanged.
4. **`reactive-prompt`** — upgrade the REPL prompt into a
   live signal: color reflects context fill (reusing
   toolbar thresholds), glyph reflects resolved think state
   (`>` for off, `❯` for on). See
   `plans/reactive-prompt.md`. Stacks after `prose-polish`;
   owns the prompt glyph going forward.
5. **`bottom-anchored-input`** — pin the `>` input and
   toolbar to the terminal's bottom row as a shaded panel,
   converting the REPL from `PromptSession` to a full-screen
   prompt_toolkit `Application`. Large rewrite; real
   scrollback tradeoff (alt-screen). Plan doc not yet
   drafted.

### Why this order

Four plans, two collision points, and one natural ordering
falls out:

- `think-display` is first because it fixes a visible bug
  (raw `<think>` tags on qwen) and adds the display-mode
  knob independently of any cosmetic work. No collisions
  with the other plans; ships on its own branch.
- `turn-separators` owns [headroom.py:794](headroom.py:794)
  (thinking→prose transition label). `prose-polish` also
  wanted to touch that line — it loses.
- `reactive-prompt` owns [headroom.py:1179](headroom.py:1179)
  (the input prompt glyph). `prose-polish` also wanted to
  swap `>` for `❯` there — it loses too, because
  `reactive-prompt` needs both `>` and `❯` depending on
  think state.
- `reactive-prompt` depends on `prose-polish` only for
  visual coherence of the other REPL glyphs, not for code —
  so it sits after `prose-polish` rather than blocking on
  it.

Shipping `turn-separators` second means both collision edits
in `prose-polish` are clean strikes (delete two sections)
rather than churn-and-rewrite. Turn numbering is also
independently motivated: useful in scrollback regardless of
markdown polish, and the "is this label too busy?" signal is
cleaner when it's the only change in scrollback to react to.

## Possible follow-ups

- **Nested bold-italic (`**sentence with *italic* inside**`).**
  Not handled by the `italic` plan: current `_BOLD_RE` excludes
  `*` in the body, so any bold wrapper containing italic stops
  matching and the outer `**` stays literal. Fix requires two
  coupled changes — loosen `_BOLD_RE` to allow `*` in the body,
  and stop using `\x1b[0m` (RESET) as the inline close, since
  it kills bold when italic ends inside it. Use `\x1b[22m`
  (bold-off) and `\x1b[23m` (italic-off) instead so attributes
  don't clobber each other. Defer until after the `italic`
  live-with-it window: if `*emphasis*` turns out to over-render
  in lived use, nested bold-italic is moot anyway.

Last landed: `italic` — see
`plans/shipped/italic.md`.
