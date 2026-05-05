# Markdown-rendered assistant prose

> **Status: shipped** — Option A implemented. See `apply_option_a.py` for the
> patch script and backout instructions.

Supersedes item 5 of `beautify.md` (which was skipped). Goal: render the
assistant's non-code prose as Markdown (bold, italic, lists, inline code,
headings) without giving up the sense that the model is generating live.

Two approaches below. They differ only in *when* Markdown is applied. Pick one
before implementing — they share scaffolding but diverge in user-perceived feel.

Target file: `headroom.py`. Tests: `python -m pytest tests/ -x -q`.

---

## Shared scaffolding (both options need this)

- Add config key `render_markdown: bool` (default decided by chosen option).
  Wire through `ChatState` like other config-driven fields.
- Keep `CodeBlockStreamer`'s fence parsing exactly as-is. Markdown rendering
  applies **only to prose between fences**. Code blocks continue to render via
  the existing titled `Panel` so `/copy N` keeps working and the
  `[N] lang · /copy N` titles survive.
- Thinking output (`message.thinking` stream) is untouched — stays italic/dim,
  raw stream, as today.
- New helper inside `CodeBlockStreamer`:
  - `prose_buffer: str` — accumulates prose since the last code fence (or turn
    start). Reset every time a code block renders.
- Refactor `_handle_line` so the prose path appends to `prose_buffer` and
  delegates the actual writing/rendering to whichever option is active. The
  fence-detection logic stays put.

---

## Option A — Live + Markdown (chunks blink into place)

**Feel.** Prose appears in small bursts (~12Hz re-renders). No cursor-crawl;
text chunks blink into formatted place. Bold and italic are visible *during*
generation. List bullets render the moment a `-` lands.

**What to do.**
- Wrap each prose region in a `rich.live.Live` context. Lifecycle:
  - **Open** when the first prose token of a region arrives (turn start, or
    immediately after a code Panel renders).
  - **Update** on every `feed()` call: `live.update(Markdown(prose_buffer))`.
    Rich coalesces updates at its own refresh rate.
  - **Close** when (a) a fence opens (so the code Panel renders below the
    finalized Markdown), or (b) the turn ends in `finish()`.
- Set `Live(refresh_per_second=12, vertical_overflow="visible")`. 12Hz is the
  sweet spot — fast enough to feel responsive, slow enough to avoid flicker.
  `vertical_overflow="visible"` lets long prose grow past the initial viewport
  instead of being truncated.
- Tearing down Live at every fence is what keeps long replies from breaking:
  each prose region becomes its own bounded Live, capped in height by however
  much prose appeared between code blocks.
- Spinner before first token: keep the existing spinner; stop it the instant
  the first prose token *or* fence arrives, then open Live.

**Trade-offs.**
- Lose token-by-token cursor crawl. Cannot be recovered — Markdown can't
  format `**bol` mid-word, so re-rendering is fundamental.
- Live re-renders the entire region each tick. For very long prose blocks
  (thousands of tokens with no code fence to break them up), each re-render
  parses+lays-out the whole accumulated Markdown. Likely fine on modern
  terminals; worth a manual smoke test with a long monologue.
- Terminal resize during a Live region: Rich handles it but may briefly look
  odd. Acceptable.

**Default.** `render_markdown: true` if this option ships — the formatting
win is the whole point of the feature.

**Done when.**
- Prose renders as formatted Markdown while streaming, in chunks.
- Code blocks still render as titled Panels with `/copy N` working.
- `render_markdown: false` returns to today's exact behavior.
- Long replies (>1 screen of prose between fences) don't break the layout.

---

## Option B — Hybrid (raw stream now, Markdown re-render at turn end)

**Feel.** Identical to today *during* generation: tokens crawl across the
screen one at a time. At turn end, the just-streamed prose region is replaced
in-place with its Markdown-formatted version. Brief flicker as raw → formatted.

**What to do.**
- During the turn, prose writes to stdout as today (no Live, no buffering for
  display purposes — but still append to `prose_buffer` so we have the source
  for re-rendering).
- Track the cursor position (or line count) at the start of each prose region
  so we know how many lines to erase at turn end.
- At turn end (in `stream_chat`, after `streamer.finish()`), for each prose
  region: move cursor up N lines, clear to end of screen
  (`\033[{N}A\033[J`), then `_console.print(Markdown(prose_buffer))`.
- Code blocks render live via the existing Panel flow during generation —
  unchanged. They are *not* re-rendered at turn end (they already look good).
- Multi-region case: if the assistant produced
  `prose1 → code1 → prose2 → code2 → prose3`, only the prose regions get the
  re-render treatment. Track each region's start line independently.

**Trade-offs.**
- The cursor-up + clear trick is fragile. If the user resized the terminal
  mid-stream, line counts may be wrong and we'll erase the wrong region.
  Mitigation: skip the re-render entirely if we detect a resize (compare
  terminal width at region-start vs turn-end). Falls back to "raw text stays,
  no Markdown" — acceptable degradation.
- Brief visual jump as raw text gets replaced with formatted text. Some users
  will love it ("oh, it cleaned itself up"); others will find it jarring.
- More code than Option A. The cursor accounting is the gnarly part.
- Ctrl+C mid-stream: prose stays in raw form (we never reach the re-render).
  That's actually fine — interrupted output doesn't need to be pretty.

**Default.** `render_markdown: true` makes sense here too, since the streaming
feel is preserved.

**Done when.**
- During generation, behavior is byte-identical to today.
- At turn end, each prose region is replaced in-place with rendered Markdown.
- Code Panels are untouched by the re-render.
- Terminal resize during stream → re-render is skipped, raw text stays.
- `render_markdown: false` short-circuits the re-render.

---

## Recommendation

Option A if you trust users to value formatting > cursor-crawl. It's simpler,
more robust, and the "blink into place" feel is genuinely pleasant once you
adjust to it.

Option B if cursor-crawl is non-negotiable. It's more work and more fragile,
but the streaming feel during generation is preserved exactly.

Both are mutually exclusive — pick one. The shared scaffolding (config flag,
prose_buffer, fence handling) is identical either way, so switching later
isn't catastrophic, but is also not free.

---

## Testing

- `python -m pytest tests/ -x -q` should stay green. Existing tests assert
  on streamed output bytes; expect to update assertions for the chosen option.
- Manual smoke tests:
  - Short reply with bold and a list.
  - Reply with code block sandwiched between two prose paragraphs.
  - Long monologue (>1 screen) with no code blocks.
  - Ctrl+C mid-stream.
  - `NO_COLOR=1` run.
  - Resize terminal mid-stream (Option B specifically).

## Files that may need edits

- `headroom.py` — all behavior changes.
- `config.example.json` — add `render_markdown` key with chosen default.
- `README.md` — document the new config flag and the visual trade-off.
- `requirements.txt` — no new deps; `rich>=13.0` already present.
