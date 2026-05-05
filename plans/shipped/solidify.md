# Solidify pass

> **Status: planning.** Drafted 2026-04-20 after a review of
> `headroom.py` with a "slow down and firm up" lens. Three small,
> independent fixes plus one targeted test pass. No new features.
> No refactor. Land before resuming the feature sequence in
> `plans/roadmap.md`.

## Why

Features shipped fast over the last few weeks. This pass closes the
gaps that review turned up before more code piles on top of them:

- One real state-leak bug in `/load`.
- One real robustness gap: mid-stream network failures escape
  `stream_chat` and crash the REPL.
- The most intricate piece of the code — `CodeBlockStreamer`'s fence
  detection — has no direct unit tests. The last two commits
  (`98886eb`, `443e1aa`) were both regressions in that state machine,
  caught by eye rather than by tests.

Everything else on the review was either already captured in another
plan (`plans/security-fixes.md`) or not worth acting on.

## Changes

### 1. `/load` must fully reset session-scoped state

**Problem.** `do_load` at `headroom.py:785` sets `messages`,
`context_tokens`, and `pending_warmup`, but leaves `last_blocks`,
`last_eval_count`, and `last_eval_duration_ns` untouched. After a
`/load`, `/copy 1` can pull a code block from the *previous*
conversation, and the status line shows tok/s from the pre-load turn
until the next response completes.

**Fix.** Call `state.reset()` before repopulating from the file.
`reset()` already wipes all three fields plus `messages` and
`context_tokens`. `do_load` then overwrites `messages` and sets
`pending_warmup = True` as today.

The guard at `headroom.py:739` (refuse to load when current
conversation is non-empty) already runs before we'd call `reset()`,
so we're not silently nuking user work.

One-line effective change inside `do_load`.

### 2. Mid-stream errors must not escape `stream_chat`

**Problem.** `stream_chat` catches `KeyboardInterrupt` inside the
`for line in resp` loop at `headroom.py:542-591` but nothing else.
A dropped connection mid-stream (Ollama crash, laptop sleep,
network blip) raises `urllib.error.URLError`,
`http.client.IncompleteRead`, or `ConnectionError` — all of which
currently bubble out of `stream_chat`, past `repl`, and crash
`main`. The user loses the REPL over a recoverable hiccup.

The initial request at `headroom.py:534` already catches `URLError`
and returns gracefully; the streaming loop just needs the same
treatment.

**Fix.** Widen the `try` at `headroom.py:542` to also catch
`urllib.error.URLError`, `ConnectionError`, and
`http.client.IncompleteRead`. On catch:

- Stop the spinner if still running (it usually isn't by this point,
  but be defensive — the first-token path may not have fired).
- Print `error: stream interrupted: {e}` in red to stderr.
- Fall through to the existing `finally` (closes the response,
  finishes the streamer).
- Keep whatever `assistant_content` accumulated before the break —
  same posture as `KeyboardInterrupt`. Don't update
  `state.context_tokens` (we never got the `done` chunk, so we don't
  have authoritative counts). Next successful turn self-corrects.

Add `import http.client` at the top.

### 3. Unit tests for `CodeBlockStreamer` chunk-boundary behavior

**Problem.** `tests/test_streaming.py` exercises `stream_chat` end-
to-end (thinking/content rendering, malformed JSON, connection
failure, spinner lifecycle) but never touches `CodeBlockStreamer`
directly. The recent regressions both lived in `feed()`'s decision
about whether to hold or flush a partial line:

- `443e1aa` — inline code and bold-in-list stalled because
  `_update_live` over-held on a line whose compact form wasn't a
  real thematic break.
- `98886eb` — a fence opener was flushed to prose before the newline
  arrived, so `_handle_line` never switched into code mode.

Both are easy to express as tests against a streamer fed with
adversarial chunk splits.

**Fix.** Add `tests/test_code_block_streamer.py`. No Rich rendering
assertions — we're testing the state machine, not the output. Route
prose to a captured buffer by passing `render_markdown=False` so
partial prose hits `sys.stdout` (capturable via `redirect_stdout`)
and code blocks still accumulate in `streamer.blocks`.

Cases to cover:

- **Fence opener split across chunks.** Feed ` ``` ` one character
  at a time, then `python\n`, then a body line, then ` ``` \n`. After
  the close, `streamer.blocks` has one entry with `lang="python"` and
  the body. No prose leaked the opener characters. Regression guard
  for `98886eb`.
- **Inline backtick at line start is not held.** Feed `` `word` more
  text\n``. Prose stream contains the full line. No code block
  captured. `_could_be_fence` returns False for one-backtick runs.
- **Bold-in-list streams through.** Feed `- **bold** item\n` chunk-
  split after `- **`. Prose buffer receives partial content before
  the newline — doesn't stall waiting on a thematic-break resolution.
  Regression guard for `443e1aa`.
- **Thematic break is held until newline.** Feed `---` with no
  newline. Prose buffer does *not* yet contain the dashes (held in
  `_buf`). Feed `\n`; now they appear. This documents the *intended*
  hold behavior that the bold-in-list fix was careful to preserve.
- **Tilde fence works identically to backtick.** Feed `~~~js\ncode\n~~~\n`.
  One block captured, `lang="js"`.
- **Unclosed fence on `finish()` still captures a block.** Feed
  ` ```python\nhalf\n` then call `finish()`. `streamer.blocks` has
  one entry so `/copy` still works on interrupted replies.
- **Multiple blocks accumulate indexed from the existing length.**
  Pre-populate `blocks` with one entry, stream two more blocks, check
  final length is 3 and order is preserved.

Seven small tests. Use `render_markdown=False` throughout so we don't
need to mock Rich. Target: all pass in under a second.

## Done when

- `/load` from a file clears `last_blocks` and `last_eval_*` fields
  — verified by a short test added to `tests/test_load.py` (load a
  file after seeding `state.last_blocks` with a stub entry; assert
  empty after).
- Killing Ollama mid-stream drops back to the prompt with a red
  error line, history intact, next turn works. Manual smoke;
  `tests/test_streaming.py` gets one new case that raises
  `URLError` from inside `RawStream.__iter__` and asserts
  `stream_chat` returns normally.
- `tests/test_code_block_streamer.py` exists with the seven cases
  above, all passing.
- `python -m pytest tests/ -x -q` is green.

## Testing

Automated: `python -m pytest tests/ -x -q`.

Manual smoke pass after the code changes:

1. Start a conversation, get a reply with a code block, `/save foo`.
2. `/clear`, `/load foo`, `/copy 1` → should say "no code blocks in
   the most recent reply" (not copy a stale block).
3. Start a long reply, `pkill ollama` mid-stream → REPL survives with
   a visible error, prompt returns, next `>` input works.
4. Send a reply with inline ``backticks`` and a `- **bold**` list —
   confirm both still render without stalls (regression check on the
   recent fixes).

## Rollback

Three independent commits; any one revertable in isolation:

1. `do_load` reset fix.
2. Mid-stream error handling in `stream_chat`.
3. New test file `tests/test_code_block_streamer.py` + new case in
   `test_streaming.py` + new case in `test_load.py`.

## Non-goals

- No refactor of `CodeBlockStreamer`. Tests document current
  behavior; don't reshape the code under them.
- No new features. The `/copy` line-count expression at
  `headroom.py:852` is ugly but correct — leave it.
- No config or schema changes.
- Not touching the orthogonal items in `plans/security-fixes.md` or
  `plans/arg-completion.md`; they remain independently landable.

## After this lands

Move this file to `plans/shipped/` and resume the feature sequence
from `plans/roadmap.md` step 2 (locked-view streaming).
