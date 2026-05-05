# Beautify plan

Five polish passes on the headroom REPL UX, ordered for merging one-at-a-time.
Each item is self-contained — pick any and execute without needing the others.

Target file for all changes: `headroom.py` (single-file project).
Tests live in `tests/`; run with `python -m pytest tests/ -x -q`.

---

## 1. Role gutters + Rich palette migration ✓ DONE

**Goal.** Replace the wall-of-text look with a visibly separated "you" / "assistant"
message boundary, and unify styling through Rich so `NO_COLOR`, `--no-color`
terminals, and future theme work all come for free.

**What to do.**
- Before each assistant turn begins streaming, print a gutter tag with the
  **model name** (not the word "assistant") — e.g. `llama3.2:3b ▍` — in
  a distinct dim/green style on its own line (not inline with the first token —
  that would collide with the spinner-clear). Decided: model name is more
  informative than a static label, especially when switching models.
- Echo the user's message with a `you ▍` tag. Today we rely on prompt_toolkit's
  `> ` prompt and the message never re-appears; adding an echo after submit
  gives visual symmetry. Decide with the user whether to show this echo or
  only the assistant gutter — prompt_toolkit already shows `> hello`, so an
  echo is arguably redundant. Default to **assistant gutter only** unless asked.
- Migrate the raw ANSI constants (`DIM`, `YELLOW`, `RED`, `BOLD`, `ITALIC`,
  `RESET`) *incrementally*. Start with `render_status_line`, `print_info`,
  `print_help`, and the warmup / load / save / copy messages — these are
  low-risk, non-streaming. Leave the streaming write paths (`stream_chat`'s
  thinking + prose printing) on raw ANSI for now; Rich's `print` flushes
  whole strings and would interfere with token-by-token streaming.
- Pattern for migrated sites:
  ```python
  _console.print("saved 12 messages", style="dim")
  ```
  instead of `print(f"{DIM}saved 12 messages{RESET}")`.

**Trade-offs / gotchas.**
- The `CodeBlockStreamer` uses `sys.stdout.write` for the live status line and
  for prose. Keep it that way — mixing Rich's buffered printing with raw
  `\r\033[K` writes causes flicker. Rich is only for the non-streaming
  messages and the code panels (already Rich).
- Tests in `tests/` assert on some printed strings. Migrating to Rich may
  change escape sequences. Grep for assertions on ANSI codes before touching
  a particular message; adjust tests rather than preserving byte-identical
  output.

**Done when.**
- All non-streaming user-visible messages route through `_console`.
- `NO_COLOR=1 python headroom.py` produces clean plain output (Rich honors
  `NO_COLOR` automatically).
- Gutter appears once per assistant turn, immediately before first token.

---

## 2. Tokens/sec + progress bar in the status line ✓ DONE

**Goal.** Replace the plain `[ctx 12,345/40,000 · 31%]` with a bar + speed
readout so it's obvious the model is doing work and how loaded the context is.

**What to do.**
- Capture `total_duration` (nanoseconds) and `eval_duration` (nanoseconds)
  from the `done` chunk in `stream_chat`. Also already capturing
  `eval_count` and `prompt_eval_count`. Add fields to `ChatState`:
  `last_eval_count: int`, `last_eval_duration_ns: int`.
- Compute tokens/sec as `eval_count / (eval_duration_ns / 1e9)`. Guard
  against division by zero and the interrupted-before-done case (same rule
  as the existing `context_tokens` update: skip if interrupted).
- Render the status line with a small unicode bar:
  ```
  ████░░░░ 31%  ·  12,345 / 40,000 tokens  ·  42 tok/s
  ```
  Use 8-cell granularity (`█`, `▉`, `▊`, ..., `░`) and the existing
  DIM/YELLOW/RED color thresholds (70% / 90%). Rich's `rich.progress.Bar`
  is overkill for one line; a hand-rolled 8-char bar is fine.
- Omit the `tok/s` segment if we don't have a measurement yet (first prompt,
  or just after `/load` / `/clear`).

**Trade-offs / gotchas.**
- Ollama's `prompt_eval_duration` vs `eval_duration` — we want generation
  speed, which is `eval_count / eval_duration`, not total. Double-check
  against Ollama's `/api/chat` response schema; the codebase already extracts
  `prompt_eval_count` and `eval_count`, so add parallel extraction for the
  durations.
- The status line prints once per turn in `stream_chat`. No streaming
  concerns.

**Done when.**
- Status line shows bar + counts + tokens/sec after a generation turn.
- After `/clear` or `/load`, tokens/sec is omitted until the next turn.
- Existing ctx-percent color thresholds still apply to the whole line.

---

## 3. Command history + slash completion

**Goal.** Up-arrow across sessions and tab-completion for slash commands.
Biggest ergonomics win per line of code in this list.

**What to do.**
- Persist prompt_toolkit history to `~/.config/headroom/history` using
  `prompt_toolkit.history.FileHistory`. The `CONFIG_DIR` constant already
  points at `~/.config/headroom`. Create it if missing (it already exists
  for config.json / conversations/, so `parents=True, exist_ok=True` on
  first use).
  ```python
  from prompt_toolkit.history import FileHistory
  history_path = CONFIG_DIR / "history"
  CONFIG_DIR.mkdir(parents=True, exist_ok=True)
  session = PromptSession(history=FileHistory(str(history_path)))
  ```
- Add a slash-command `WordCompleter`:
  ```python
  from prompt_toolkit.completion import WordCompleter
  SLASH_COMMANDS = [
      "/help", "/h", "/info", "/clear", "/clear-screen",
      "/save", "/load", "/copy", "/think", "/exit",
  ]
  completer = WordCompleter(SLASH_COMMANDS, ignore_case=True)
  session = PromptSession(history=..., completer=completer, complete_while_typing=False)
  ```
  `complete_while_typing=False` means completion fires on Tab, not on every
  keystroke — less noisy for freeform prose.
- Only offer slash completion when the buffer starts with `/`. Subclass
  `Completer` with a 6-line `get_completions` that returns nothing unless
  `document.text_before_cursor.startswith("/")`. Otherwise `WordCompleter`
  will try to complete words inside normal messages.

**Trade-offs / gotchas.**
- `FileHistory` writes every submitted line. If the user types secrets, they
  land on disk. Probably fine for a local Ollama tool, but note it in the
  README when documenting this feature.
- Keep the slash list in one constant so it doesn't drift from the dispatch
  in `repl`. Better: derive the list from a single source of truth (e.g. a
  dict mapping command → handler) — but that's a refactor, not required
  for this pass.

**Done when.**
- Up-arrow recalls commands from previous sessions.
- Typing `/co<Tab>` completes to `/copy`.
- Typing prose and pressing Tab does nothing (no completion menu).

---

## 4. Copy hint in panel title ✓ DONE

**Goal.** Make `/copy N` discoverable the first time someone sees a code block.

**What to do.**
- In `CodeBlockStreamer._render_block`, change:
  ```python
  title = f"[{n}] {self._lang}" if self._lang else f"[{n}] code"
  ```
  to:
  ```python
  label = self._lang or "code"
  title = f"[{n}] {label} · /copy {n}"
  ```
- Also update the live status line in `_write_status` to match:
  `⏳ writing code block [{n}] {lang} · {count} {noun}...` (already close;
  optional: show `· /copy {n}` only after the block is rendered, not
  during — the command isn't useful until the block exists).

**Trade-offs / gotchas.**
- If the panel title ever gets truncated on narrow terminals, Rich drops
  from the right — the `/copy N` part would vanish first. Acceptable; the
  user just sees `[1] python`.

**Done when.**
- Every rendered code panel title ends with ` · /copy N`.

---

## 5. ~~Markdown-render the assistant's final prose (OPTIONAL — streaming fork)~~ ✗ SKIPPED — not worth losing live prose streaming

**Goal.** Pretty bold/italic/lists/inline-code in the assistant's non-code
output. This is the one idea with a real UX trade-off — you lose live
token-by-token prose streaming.

**Decision required from user before implementing.** Confirm they want to
trade streaming for pretty-rendered prose. If unsure, **skip this item.**

**What to do (if approved).**
- Extend `CodeBlockStreamer` to buffer prose between fences as well as code.
  Prose lines get appended to a `prose_buffer` instead of written to stdout
  immediately. Code blocks render live (unchanged).
- At turn end (in `stream_chat`, after `streamer.finish()`), flush the
  accumulated prose through `rich.markdown.Markdown`:
  ```python
  from rich.markdown import Markdown
  _console.print(Markdown(prose_buffer))
  ```
- The live status line becomes more important — without prose streaming,
  the user sees nothing between the spinner and the final render. Change
  the spinner text to `⠋ writing...` and keep it running until either a
  code fence opens (spinner stops, live code status takes over) or the
  turn ends (spinner stops, Markdown renders).
- Thinking output stays as-is (italic/dim, streams live) — only the
  `message.content` stream gets Markdown-buffered.

**Trade-offs / gotchas.**
- **This is the big one:** no more watching the model "type." Some users
  love it, some hate it. Offer a config flag `render_markdown: false` that
  preserves current behavior and makes Markdown rendering opt-in.
- Markdown rendering of partial content is lossy (unclosed bold, half lists).
  That's why we wait for turn end rather than trying a Live re-render —
  same reasoning as the original code-block decision.
- If the assistant produces very long prose (thousands of tokens), holding
  it all in memory and rendering at once is fine — it's already in
  `assistant_content` anyway.

**Done when.**
- Config flag controls on/off; default depends on user preference at
  implementation time.
- With flag on, prose renders as Markdown after the turn completes; code
  blocks still stream their live status line mid-turn.
- With flag off, behavior is identical to today.

---

## Implementation order rationale

1 and 4 are pure polish, no UX trade-offs — safe first.
2 needs small state additions but no streaming changes.
3 is independent of everything else and low-risk.
~~5 is last because it's the only item that changes streaming semantics; ship
the other four first so the project has momentum and a known-good baseline
before touching the hot path.~~ Item 5 is skipped — live prose streaming is
worth more than Markdown rendering.

## Testing

- After each item, run `python -m pytest tests/ -x -q` — 83 tests + 14
  subtests should stay green.
- Manual smoke test: start the REPL, send a prompt that produces a code
  block and some prose, verify visuals. No automated terminal-rendering
  test harness exists yet and probably isn't worth adding.

## Files that may need edits

- `headroom.py` — all behavior changes.
- `requirements.txt` — already has `rich>=13.0` and `prompt_toolkit>=3.0`;
  no new deps needed for any of 1–5.
- `README.md` — document `/copy`, history persistence, any new config keys.
  Do this at the end of the batch, not per-item.
- `config.example.json` — if item 5 lands with a `render_markdown` key,
  mirror it here.
