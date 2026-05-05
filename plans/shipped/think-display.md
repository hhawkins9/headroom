# Think display modes

> **Status: shipped.** Drafted 2026-05-01 on
> `hh-dev`. Two-source thinking pipeline (Ollama-native field +
> qwen-style raw `<think>` tags in `content`) collapsed into one
> renderer with three display modes.

## Why

Two model behaviors observed in the wild:

1. **Ollama-native thinking** (gemma, others): chain-of-thought
   arrives in `msg["thinking"]`, separate from `msg["content"]`.
   Already rendered dim+italic with a `---` separator at
   [headroom.py:768](headroom.py:768).
2. **Raw `<think>` tags in content** (qwen3): the model emits
   literal `<think>...</think>` inside `msg["content"]`. Today
   those tags stream through the markdown pipeline as-is — user
   sees `<think>` and `</think>` literally on screen and the
   reasoning prose renders as plain content (sometimes styled by
   the bold/italic regexes when the thinking happens to use
   markdown). Bug, not feature.

Independently, "I want the model to think but I don't want to see
it" is a real preference today even for the gemma path. `/think
off` disables thinking compute, but there's no knob for "think
silently." A display-mode setting decoupled from the API flag
gives both knobs:

- `/think` — should the model think? (existing, unchanged)
- `/think-show` — how do I want to see thinking? (new)

The same display setting governs both sources, so the user
experience is identical regardless of which model they're on.

## Approach

Single feature, single file, three pieces:

1. **Tag splitter** for `msg["content"]` — a small streaming
   parser that yields `(kind, text)` chunks where `kind` is
   `"thinking"` or `"content"`. Handles partial tags across chunk
   boundaries. ~30 lines, no regex, pure state machine.
2. **Unified `_render_thinking`** helper — pull the inline
   dim+italic+wrap+separator block from
   [headroom.py:770–796](headroom.py:770) into a function called
   by both the `msg["thinking"]` path and the splitter's
   `"thinking"` output.
3. **Display mode** on `ChatState`:
   `think_display: Literal["hide", "dim", "full"] = "dim"`. Drives
   `_render_thinking`. New `/think-show` command (alias `/ts`)
   sets it.

### Mode semantics

- **`hide`** — thinking text consumed but not printed. No
  separator. No `was_thinking` side effects. Final response
  appears as if the model didn't think at all.
- **`dim`** — today's behavior, applied uniformly to both
  sources. Dim+italic, soft-wrapped, `---` divider before
  content.
- **`full`** — thinking text printed plain (no dim, no italic),
  same word-wrap. Same `---` divider before content. For
  tag-parsed sources the surrounding `<think>` / `</think>` are
  re-emitted as literal text so the boundaries are visible;
  Ollama-native thinking has no tags to re-emit and renders
  plain.

The asymmetry in `full` mode is honest: if the source had tags,
you see them; if it didn't, you don't. This is debugging mode —
it should reflect what actually came over the wire.

### Splitter (sketch)

Module-level, near the existing streamer code:

```python
class _ThinkSplitter:
    """Splits content stream on <think>...</think> tags.

    Holds at most 7 chars of partial-tag prefix between feeds.
    Yields (kind, text) where kind ∈ {"thinking", "content"}.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self.in_think = False
        self.buf = ""  # partial "<" or "</" prefix from prior feed

    def feed(self, piece: str) -> Iterator[tuple[str, str]]:
        text = self.buf + piece
        self.buf = ""
        i = 0
        while i < len(text):
            if not self.in_think:
                j = text.find("<", i)
                if j < 0:
                    yield ("content", text[i:]); return
                if j > i:
                    yield ("content", text[i:j])
                if len(text) - j < len(self._OPEN):
                    self.buf = text[j:]; return
                if text[j:j+len(self._OPEN)] == self._OPEN:
                    self.in_think = True
                    i = j + len(self._OPEN)
                else:
                    yield ("content", "<")
                    i = j + 1
            else:
                j = text.find("</", i)
                if j < 0:
                    yield ("thinking", text[i:]); return
                if j > i:
                    yield ("thinking", text[i:j])
                if len(text) - j < len(self._CLOSE):
                    self.buf = text[j:]; return
                if text[j:j+len(self._CLOSE)] == self._CLOSE:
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
```

Bounded buffer: at most `len("</think>") - 1 = 7` chars held
across feeds. No unbounded accumulation. Malformed/nested tags
flush as the surrounding kind — no nested-state pretzels.

### Integration in `stream_chat`

Replace the inline thinking + content blocks at
[headroom.py:768–798](headroom.py:768) with:

```python
splitter = _ThinkSplitter()
# ... in the chunk loop:

thought = _strip_controls(msg.get("thinking", ""))
if thought:
    _render_thinking(state, thought, ctx)  # ctx holds first_token,
                                           # was_thinking, wrap state

piece = _strip_controls(msg.get("content", ""))
if piece:
    for kind, text in splitter.feed(piece):
        if kind == "thinking":
            _render_thinking(state, text, ctx)
        else:
            _render_content(state, text, ctx, streamer, assistant_content_ref)
```

At end-of-stream (after the `done` chunk), drain
`splitter.flush()` the same way.

### `assistant_content` change

Today `assistant_content += piece` captures the entire `content`
field, including raw `<think>` blocks for qwen. With the
splitter, only `kind == "content"` text accumulates into
`assistant_content`. Side effects:

- Saved conversations no longer carry qwen's chain-of-thought —
  matches gemma's behavior, which already excludes thinking from
  saved content.
- Replayed history is smaller and cleaner (qwen won't re-ingest
  its own prior reasoning on `/load`).
- `/copy` over a code block inside thinking would no longer find
  it. This is the desired behavior — code blocks the model
  considered-but-rejected during thinking shouldn't appear in
  `last_blocks`. (Verify in smokes; if a real use-case for
  copying from thinking emerges, add a separate hook.)

## Impact surface

Single-file change on `headroom.py` plus tests. No save schema
change, no config change, no API change.

- **`stream_chat`** ([headroom.py:696](headroom.py:696)) — the
  inline thinking+content rendering at lines 746–798 becomes
  `_render_thinking` / `_render_content` calls + splitter
  integration. The separator-flushing logic at 788–796 moves
  into `_render_content` (it fires when content arrives after
  thinking, which is unchanged behavior except gated on
  `think_display != "hide"` so we don't print a divider for
  suppressed thinking).
- **`ChatState`** ([headroom.py:201](headroom.py:201)) — add one
  field: `think_display: Literal["hide", "dim", "full"] = "dim"`.
  Default `"dim"` matches today's behavior verbatim for the
  Ollama-native path and is a strict improvement for qwen
  (visible tags become rendered thinking).
- **Slash commands** ([headroom.py:1224](headroom.py:1224)) — add
  `/think-show` (alias `/ts`) handler. Don't touch `/think`.
- **`SLASH_COMMANDS`** completion list
  ([headroom.py:182](headroom.py:182)) — add `/think-show`,
  `/ts`.
- **`print_help`** ([headroom.py:911](headroom.py:911)) — one
  new line for `/think-show`.
- **`print_info`** ([headroom.py:902](headroom.py:902)) — surface
  `think_display` next to `think`.
- **`/copy` / `/save` / `/load`** — orthogonal in spirit, but
  see the `assistant_content` note above. Behavior change for
  qwen sessions: saved files no longer contain `<think>` blocks.
  Old saved files with embedded thinking still load fine — they
  just replay the thinking as content (today's behavior).
- **`CodeBlockStreamer`** — untouched. The splitter sits
  upstream of it; `streamer.feed` only ever sees the content
  parts. Existing markdown/code-block behavior unchanged.
- **`NO_COLOR`** — `_render_thinking` uses the existing `DIM`/
  `ITALIC` constants which are zeroed under `NO_COLOR`, so
  `dim` mode degrades to plain (today's behavior). `full` is
  already plain. `hide` is independent of color.
- **Non-TTY / piped output** — splitter runs regardless of TTY
  status. In `hide`/`dim` modes, thinking is suppressed or
  styled; in `full` mode, plain text passes through. Saved
  sessions are unaffected by display mode (only by the
  `assistant_content` change above).
- **Ctrl+C mid-thinking** — splitter state is local to
  `stream_chat`; on interrupt, partial buffer is dropped along
  with the stream. No bleed into next turn.
- **Ollama API contract** — unchanged. `payload["think"]` still
  driven by `state.think`. Display mode is purely client-side.

### Footguns

1. **Tag mid-buffer (`<thi` | `nk>`).** Covered by the 7-char
   bounded buffer. Test with synthetic chunk boundaries.
2. **`<` in normal prose** (e.g. `if x < 10`). Splitter peeks 7
   chars; if they don't match `<think>`, the `<` flushes as
   content and parsing resumes at the next char. No regression.
3. **Unclosed `<think>` at end of stream.** `flush()` drains
   the buffer as `"thinking"`. The model gave us garbage; we
   render what we have under the current display mode.
4. **Nested `<think>` inside thinking.** First `</think>` closes
   the block; subsequent `<think>` re-opens. Treat as two
   separate thinking blocks. No special handling needed — the
   state machine already does this.
5. **Whitespace adjacent to tags.** `<think>\n` is common; the
   splitter doesn't strip. Newlines inside thinking flow to the
   render path, which already handles them via `_wrap_write`.
   Newlines between `</think>` and the start of content prose
   are also preserved — the existing `---` divider logic
   handles the visual transition.
6. **`hide` mode + Ollama-native thinking on first token.**
   Today, the first token of any kind triggers the model header
   (`model ────`). With `hide`, suppressed thinking can't trigger
   that header — the header must fire on the first *visible*
   output. Solved by checking `think_display != "hide"` before
   treating thinking as "first token."
7. **`hide` mode + thinking-only response.** If the model emits
   only thinking and no content (rare, but possible on
   interruption), `hide` produces zero output. The model header
   never fires. Acceptable: there's nothing to show. The status
   line afterward still reflects token counts.
8. **Splitter state leaks across turns.** New `_ThinkSplitter`
   per call to `stream_chat`. State is local. No leak.

## Changes

1. **Add `_ThinkSplitter`** at module scope, near
   `CodeBlockStreamer` (around
   [headroom.py:339](headroom.py:339)). ~40 lines including
   docstring.

2. **Add `think_display` field** to `ChatState` at
   [headroom.py:208](headroom.py:208):

   ```python
   think_display: Literal["hide", "dim", "full"] = "dim"
   ```

3. **Extract `_render_thinking(state, text, ctx)` helper** from
   the inline block at
   [headroom.py:770–779](headroom.py:770). Branches on
   `state.think_display`:
   - `"hide"`: return without side effects (no header trigger,
     no `was_thinking` flag, no output).
   - `"dim"`: today's behavior — header trigger, `DIM+ITALIC`
     prefix, `_wrap_write`, set `was_thinking=True`.
   - `"full"`: header trigger, plain `_wrap_write` (no styling
     codes), set `was_thinking=True`.

   `ctx` holds the per-stream rendering state currently kept as
   locals (`first_token`, `was_thinking`, `thinking_col`,
   `thinking_word_buf`, `wrap_enabled`). Cleanest as a small
   dataclass or `SimpleNamespace`; pass by reference so callees
   mutate.

4. **Extract `_render_content(state, text, ctx, streamer)`
   helper** from
   [headroom.py:782–798](headroom.py:782). Same structure:
   header trigger on first content token, separator flush when
   `was_thinking` was true, then `streamer.feed(text)` and
   `assistant_content += text`.

5. **Replace the inline thinking/content blocks** in
   `stream_chat` with the splitter loop sketched above. Drain
   `splitter.flush()` after the `done` break.

6. **Add `/think-show` command** at
   [headroom.py:1234](headroom.py:1234), modeled on the
   existing `/think` handler:

   ```python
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
       _console.print(
           f"think-show set to {state.think_display}", style="dim"
       )
   ```

7. **Add `/think-show`, `/ts`** to `SLASH_COMMANDS` at
   [headroom.py:182](headroom.py:182).

8. **Add help line** in `print_help` at
   [headroom.py:919](headroom.py:919):

   ```
   /think-show [hide|dim|full]  how to display chain-of-thought
   ```

9. **Add info line** in `print_info` at
   [headroom.py:908](headroom.py:908):

   ```python
   print(f"{BOLD}think-show{RESET} {state.think_display}")
   ```

No CLI flag for initial display mode in v1. Add later if there's
demand. Default `"dim"` is the right zero-config behavior.

### Tests

Add `tests/test_think_splitter.py` (new file) for the splitter:

- **Whole tags single feed.** `<think>foo</think>bar` →
  `[(thinking,"foo"),(content,"bar")]`.
- **Open tag split across feeds.** `<thi`, `nk>foo</think>bar`
  → splitter holds `<thi` after first feed, emits correctly on
  second.
- **Close tag split across feeds.** `<think>foo</thi`,
  `nk>bar` → same.
- **Open tag at start.** `<think>foo</think>` (the qwen
  cold-open shape) → starts in content mode, transitions
  cleanly.
- **No tags.** `plain content` → single `[(content,"plain
  content")]`.
- **Multiple think blocks.** `<think>a</think>b<think>c</think>d`
  → four chunks alternating.
- **Bare `<` in prose.** `if x < 10 then <think>r</think>ok` →
  `<` and surrounding text emit as content; only `<think>`
  triggers state change.
- **Bare `</` in thinking.** `<think>x </y> z</think>q` —
  `</y>` doesn't match `</think>`, flushes as thinking content.
- **Unclosed open at flush.** `<think>incomplete` then `flush()`
  → `[(thinking,"incomplete")]`.
- **Held buffer at flush.** `<thi` then `flush()` →
  `[(content,"<thi")]` (buffer drains as the surrounding
  kind — content here because state never flipped).
- **Nested-ish.** `<think>a<think>b</think>c` — first
  `<think>` opens, no nested handling, `</think>` closes,
  remainder is content. Verifies state machine doesn't get
  confused.
- **Char-by-char chunking.** Feed `<think>foo</think>bar` one
  char at a time; aggregated output equals whole-feed output.
  Stress test for boundary conditions.

End-to-end via existing test infrastructure if practical;
otherwise rely on the splitter tests + manual smokes for
integration.

## Done when

- **Default behavior unchanged for gemma path.** Thinking still
  renders dim+italic with `---` divider; saved sessions still
  exclude thinking. Bit-identical scrollback for an existing
  conversation.
- **Qwen `<think>...</think>` tags no longer leak into
  scrollback.** With default `dim`, qwen's reasoning renders
  styled identically to gemma's. With `hide`, qwen replies look
  like a thinking-disabled model.
- **`/think-show hide`** suppresses thinking on both source
  paths; final response renders normally; no orphan separator.
- **`/think-show full`** prints thinking plain (no dim/italic);
  for qwen the `<think>` and `</think>` markers are visible
  (debugging confirmation that the splitter saw them).
- **`/think-show` cycles** correctly via explicit args. `/info`
  reports the current setting. Tab completion includes
  `/think-show` and `/ts`.
- **Splitter handles partial tags** at any chunk boundary —
  test suite green.
- **`/copy`, `/save`, `/load` round-trip** for both gemma and
  qwen with thinking on. Saved content excludes thinking
  blocks (qwen behavior change). Code blocks captured by
  `/copy` come only from the actual response, not from any
  reasoning that happened to include fenced code.
- **`NO_COLOR=1`** — `dim` and `full` both produce identical
  plain text; `hide` still hides.
- **Non-TTY pipe** — `dim` produces plain thinking text,
  `hide` suppresses, `full` produces plain text. No ANSI
  escapes leak to the file in any mode.
- **Ctrl+C mid-thinking** in any mode — partial output
  retained, no bleed into next prompt, no leftover tag
  buffer.
- **`python -m pytest tests/ -x -q`** green.

## Testing

Automated: `python -m pytest tests/ -x -q`.

### Manual smoke tests

Run on the `think-display` branch with both qwen3 (raw tag
emitter) and a gemma-class model (Ollama-native thinking).

**A — Gemma default (regression).**
On gemma, `/think-show` defaults to `dim`. Ask a normal
question. Expect: identical to today — dim+italic thinking,
`---`, response. Compare to scrollback from `main`.

**B — Qwen default.**
On qwen, `/think-show` defaults to `dim`. Ask the same
question. Expect: thinking renders dim+italic (as gemma does);
no literal `<think>`/`</think>` in scrollback; response
follows after `---`.

**C — Hide on gemma.**
`/think-show hide`, then ask. Expect: response only, no
thinking, no `---`, no orphan model header before silent
thinking. Status line still reflects compute time.

**D — Hide on qwen.**
Same as C on qwen. Expect: indistinguishable from a
thinking-disabled model. No tags, no thinking prose, no
divider.

**E — Full on gemma.**
`/think-show full`, then ask. Expect: thinking renders plain
(no dim, no italic); `---`; response.

**F — Full on qwen.**
Same on qwen. Expect: thinking renders plain *and* the
literal `<think>` / `</think>` strings are visible at the
boundaries (because qwen emitted them). Confirms splitter is
seeing tags.

**G — Mode swap mid-session.**
Mid-conversation, swap modes (`/ts hide` → `/ts full` →
`/ts dim`). Each subsequent reply uses the new mode. Prior
scrollback unchanged.

**H — Aliases.**
Confirm `/ts hide`, `/ts dim`, `/ts full` all work. Tab-
complete `/t` should offer `/think`, `/think-show`, `/ts`.

**I — Bare `<` in prose.**
Ask a model: *"Write a sentence that uses the literal
characters `<` and `>` to describe HTML, like 'use `<div>`
not `<span>`'."* Expect: angle brackets render as content,
no spurious thinking-state flips.

**J — `/info` reflects state.**
Run `/info` after each `/ts` change. Expect:
`think-show dim|hide|full` shown alongside `think on|off|
auto`.

**K — `/copy` from a thinking-heavy reply.**
Ask qwen: *"Show me a Python one-liner to flatten a list of
lists."* Expect: any code blocks the model considered inside
`<think>` are not in `last_blocks`; only blocks in the final
response are copyable. Run `/copy 1` and confirm contents.

**L — `/save` + `/load` round-trip on qwen.**
Save a qwen session with thinking content. Inspect the JSON:
`assistant_content` for assistant turns should not contain
`<think>` blocks. `/load` in a fresh session and continue —
context size matches what `/info` shows; no replay confusion.

**M — `NO_COLOR=1`.**
Run `NO_COLOR=1 headroom` on both models. `dim` and `full`
both produce plain thinking text; `hide` hides. No escapes
on screen.

**N — Pipe to file.**
`headroom <<< "..." > out.txt` in each mode. `cat -v out.txt`
shows no `^[` escapes; thinking content present (`dim`/
`full`) or absent (`hide`) per mode.

**O — Ctrl+C mid-think on qwen.**
Ask a long question; Ctrl+C while qwen is mid-`<think>`.
Expect: partial thinking retained on screen; `[interrupted]`
follows; next prompt is clean. No dangling `<` or partial-
tag buffer leaks visually.

**P — Ctrl+C mid-think on gemma.**
Same on gemma. Same expectation.

**Q — Live-with-it window.**
After A–P pass, live on the branch for at least one normal
day across both models. Confirm `dim` is the right default
(or, if scrollback is too busy for normal use, swap default
to `hide` before merge — but that's a config change, not a
new mode).

## Branch workflow

Single branch `think-display`, stacked on whatever lands first
between this and the existing `hh-dev` work. Likely 2–3 commits:

```
git checkout main         # or hh-dev if that lands first
git checkout -b think-display
# commit 1: _ThinkSplitter + tests/test_think_splitter.py
python -m pytest tests/ -x -q
# commit 2: ChatState.think_display, _render_thinking/_render_content,
#           splitter integration in stream_chat
# commit 3: /think-show command, help, info, completion
python -m pytest tests/ -x -q
# manual smokes A–P
# live-with-it window (smoke Q)
```

Rollback:
- **Misbehaves before merge:** `git checkout main`; branch
  stays for inspection. Default-`dim` keeps gemma scrollback
  identical to today, so the only "broken" surface is qwen
  (which is already broken on `main`) and `hide`/`full` modes
  (which only fire on explicit user action).
- **Lands on `main` and the splitter has a parsing bug:** the
  failure mode is benign — malformed parse flushes as the
  surrounding kind, which means at worst tags become visible
  again (qwen reverts to today's behavior). Not data-loss
  shaped. Single revert is clean.
- **Lands and `assistant_content` change causes `/load` issues
  with old saves containing `<think>` blocks:** those still
  load (they just replay the thinking as content, today's
  behavior). The change is forward-only. No migration needed.

Don't merge to `main` until smokes A–P pass and smoke Q has
confirmed `dim` is the right default in lived use.

## Rollback

Detailed above. Key invariants:

- No save schema change. Old saves load. New saves are smaller.
- No config change. No new CLI flags.
- No dependency change.
- No HTTP/API change. `payload["think"]` driven by the same
  `state.think` as today.
- Default behavior on gemma path is bit-identical to `main`.
- Three-commit revert is clean; no schema migration.

## Alternatives considered (rejected)

- **Overload `/think` to cycle display modes** (the original
  prompt's design). Conflates two orthogonal knobs (compute
  vs display) under one command. Confusing in `/info`,
  confusing in `/help`, breaks the existing `/think on|off|
  auto` semantics. Separate command.
- **Per-model config flag (`thinks_in_content: True`) gating
  the splitter.** Splitter is cheap (bounded buffer, no
  unbounded state, no regex), runs unconditionally, and the
  benign-failure mode (tags pass through if parsing
  misbehaves) is identical to today's qwen behavior. No
  config necessary.
- **Strip tags but leave thinking in `assistant_content`.**
  Inconsistent with the gemma path, which never adds
  thinking to `assistant_content`. Bloats history. Reject.
- **Keep tags in `assistant_content` for qwen specifically.**
  Same problem — divergent behavior across models. Reject.
- **Render thinking via a Rich Panel** (like code blocks).
  Heavier. Stream rendering doesn't fit the panel-when-closed
  model — thinking is paragraph-shaped, not block-shaped, and
  word-wrapped streaming is the right shape. The current
  dim+italic+`---` separator is already the lived design; no
  reason to change.
- **Cycling `/think-show` (no arg).** Original prompt
  suggested cycling. Explicit args match the existing `/think`
  pattern, work better with tab completion, and are
  scriptable. If cycling becomes a real ergonomic ask, add a
  bare-`/ts` cycle later.
- **CLI flag `--think-show hide|dim|full`.** Easy to add; no
  demand yet. Defer.

## Files that may need edits

- `headroom.py` — `_ThinkSplitter` near streamer code,
  `think_display` field on `ChatState`, `_render_thinking`/
  `_render_content` helpers in `stream_chat`, `/think-show`
  handler, `SLASH_COMMANDS`, `print_help`, `print_info`.
- `tests/test_think_splitter.py` — new file, splitter unit
  tests.
- `plans/roadmap.md` — note `think-display` as in-flight,
  update on ship.

No changes to `config.example.json`, `README.md`, save schema,
or other plan docs.
