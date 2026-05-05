# Copyable replies: Panel word-wrap fix + `/fence` + `/copy all`

> **Status: planned.** Replaces the earlier standalone `/fence` and
> `/copy all` plans. Bundles three small, composing changes into one
> coherent feature: making it easy to get the assistant's reply onto
> the clipboard.

## Why one plan

- Phase 1 (word-wrap fix) is a prerequisite for Phase 2 — without it,
  `/fence`-wrapped replies render as long unwrapped lines inside the
  Panel, which is what broke the original `/fence` experiment.
- Phase 2 (`/fence`) gives a deterministic, pretty path: titled Panel,
  syntax-lexed, `/copy 1` grabs it.
- Phase 3 (`/copy all`) is the post-hoc safety net for replies where
  the model ignored the fence instruction or where the user forgot to
  use `/fence`. Complements Phase 2 rather than replacing it.

Ship phases in order. Each is independently revertable.

---

## Phase 1 — Fix Panel word-wrap (surgical)

### Problem

Fenced code blocks render via `Panel(Syntax(code, lexer, ..., word_wrap=True))`
at `headroom.py:285-288`. The `word_wrap=True` on Syntax should wrap long
lines. It doesn't, because the Panel is printed to `_console`, which was
created with `soft_wrap=True` at `headroom.py:61`:

```python
_console = Console(soft_wrap=True, highlight=False)
```

In Rich, `soft_wrap=True` means "don't do my own wrapping; let the
terminal soft-wrap at character boundaries." That overrides the
Syntax's `word_wrap=True`, so long prose inside a fenced reply flows
off the right edge and the terminal hard-breaks mid-word or
mid-border-character. The comment next to the `_console` declaration
mis-describes the behavior ("panels manage their own width") — update
it.

### Change

1. **Use `_prose_console` for Panel output.** `_prose_console =
   Console(highlight=False)` at `headroom.py:63` has no `soft_wrap`
   override, so `Syntax(word_wrap=True)` inside a Panel actually wraps.
   Switch the print at `headroom.py:288`:

   ```python
   # Before
   _console.print(Panel(body, title=title, title_align="left"))
   # After
   _prose_console.print(Panel(body, title=title, title_align="left"))
   ```

2. **Correct the misleading comment** at `headroom.py:59-61`:

   ```python
   # Shared Rich console for status messages and other non-panel output.
   # soft_wrap=True means Rich emits full lines and lets the terminal
   # soft-wrap — fine for short status lines. Panels and Markdown render
   # via _prose_console so their own word_wrap settings take effect.
   _console = Console(soft_wrap=True, highlight=False)
   ```

### Why not remove `soft_wrap=True` from `_console` entirely

Cheaper audit, same surgical effect. `_console` is also used for
status messages (`headroom.py:446-450`, `headroom.py:485`,
`headroom.py:495`, the model-switch message at `headroom.py:401`,
and others). Those short one-line messages are fine either way, but
not worth re-testing just to consolidate consoles. Keep the change
scoped to the Panel output.

### Done when

- A long line of prose inside a fenced block renders wrapped inside
  the Panel borders, not overflowing the right edge.
- Normal code blocks (e.g. a Python function) still render as today —
  long lines wrap if they exceed terminal width, short lines unchanged.
- Status messages and other `_console.print(...)` calls look the same
  as before.

### Testing

- Manual: ask the model to produce a fenced block containing one very
  long prose paragraph. Confirm it wraps inside the Panel.
- Manual: ask for a Python snippet with an intentionally long line.
  Confirm syntax highlighting + wrapping both work.
- `python -m pytest tests/ -x -q` should stay green.

---

## Phase 2 — Add `/fence <prompt>`

Depends on Phase 1. Without the word-wrap fix, prose inside the
fence won't render readably.

### Behavior

- `/fence write me a haiku about context windows` → sends
  `<prompt>\n\n<FENCE_INSTRUCTION>` to the model. Reply streams, the
  streamer catches the opening ` ``` `, response renders as Panel
  `[1]`, `/copy 1` grabs the whole thing.
- `/fence` with no argument → prints usage, does not send a turn.
- `/fence   ` (whitespace only) → same as no argument.

### Design decisions

1. **Instruction appended, not prepended.** Models follow format
   instructions more reliably when they're the last thing in the
   prompt. User's question first, meta-instruction last.

2. **Wrapped prompt enters history.** `state.messages` stores the
   prompt *with* the instruction appended, not the raw user text.
   Keeps the conversation self-consistent: on the next turn the
   model sees its own fenced reply in context with the instruction
   that produced it.

3. **`/fence` is for prose, not code.** If the prompt asks for
   code, the model's inner ` ``` ` will prematurely close the
   outer fence. Document in `/help` and README as a prose tool.
   Upgrading to `~~~` outer / ` ``` ` inner is possible later if
   it bites often.

4. **Tab completion.** Add `/fence` to `SLASH_COMMANDS`.

### Changes

**`headroom.py`**

1. **Add the instruction constant** near other top-level constants
   (around `headroom.py:38-69`):

   ```python
   FENCE_INSTRUCTION = (
       "Wrap your entire response in a fenced code block. "
       "Put ``` on its own line before the response starts, "
       "and ``` on its own line after the response ends. "
       "Do not include any text outside the fence."
   )
   ```

2. **Register the command** in `SLASH_COMMANDS` at
   `headroom.py:65-69`: add `"/fence"`. No short alias.

3. **Dispatch `/fence`** in the slash-command dispatcher (the block
   around `headroom.py:881-882` where `/copy` is dispatched). Shape:

   ```python
   elif cmd == "/fence":
       prompt = arg.strip()
       if not prompt:
           print(f"{DIM}usage: /fence <your prompt>{RESET}")
           continue
       wrapped = f"{prompt}\n\n{FENCE_INSTRUCTION}"
       stream_chat(state, wrapped)
       continue
   ```

   `stream_chat` appends the message to `state.messages` at
   `headroom.py:425`, so the wrapped form enters history for free.

4. **`/help`** at `headroom.py:586` (and nearby lines): add

   ```
   /fence <prompt>       send prompt; ask the model to wrap the
                         reply in a fenced code block (then /copy 1)
   ```

### Done when

- `/fence <prompt>` sends the wrapped prompt; the reply renders as
  Panel `[1]`; `/copy 1` copies the contents.
- `/fence` with no argument prints usage; does not send a turn.
- `/fence` autocompletes.
- History contains the wrapped user message; follow-up turns have
  coherent context.
- Prose inside the resulting Panel wraps (depends on Phase 1).

### Edge cases

- Model ignores the instruction → reply renders as normal prose,
  `/copy 1` fails with the existing "no block" error, user falls
  back to `/copy all` (Phase 3).
- Model adds text outside the fence → prose before/after renders
  normally; `/copy 1` still grabs the fenced portion.
- Model uses `~~~` instead of ` ``` ` → streamer accepts both
  (`headroom.py:234`); unchanged.
- Nested fence (user asks for code inside `/fence`) → known
  limitation, document it.
- Ctrl+C mid-stream → unchanged; partial reply goes into history.
- Save/load → wrapped prompt round-trips; no special handling.

### Testing

- Manual: `/fence summarize headroom.py in two sentences` → Panel
  renders, text wrapped, `/copy 1` copies.
- Manual: `/fence` alone → usage message.
- Manual: `/fence` followed by a follow-up question without `/fence`
  → model has coherent context.
- Manual: `/save` a session with a `/fence` turn, `/load` it, inspect
  history — wrapped prompt preserved.
- `python -m pytest tests/ -x -q` stays green.

---

## Phase 3 — `/copy all` (fallback)

Independent of Phase 2, but only useful once copy paths exist.

### Behavior

- `/copy all` → copies the full text of the last assistant reply,
  regardless of fences.
- `/copy` (no arg), reply had zero fenced blocks → falls through to
  full-reply copy. No-arg shortcut for pure-prose replies.
- `/copy` (no arg), reply had one fenced block → unchanged (copies
  the block).
- `/copy` (no arg), reply had multiple fenced blocks → unchanged
  (prints usage — ambiguous).
- `/copy <n>` → unchanged.
- `/copy all` with no prior assistant reply → clean error, no
  clipboard invocation.

### Design decisions

1. **`all` as the keyword**, not `0` or a flag. Explicit, reads
   naturally, doesn't collide with 1-indexed block numbering.

2. **No new state.** Full reply text is already in
   `state.messages[-1]["content"]` when the last role is `assistant`.
   Don't duplicate it into a parallel field.

3. **Interrupted replies are fair game.** `stream_chat` appends partial
   content at `headroom.py:523-524` before the status line, so a
   Ctrl+C'd reply is in history and `/copy all` copies the partial.
   That's probably what the user wants; don't special-case.

4. **Thinking output not included.** `message.thinking` doesn't enter
   `assistant_content`, so it's not in `state.messages` either. `/copy
   all` correctly skips it.

### Changes

**`headroom.py`**

1. **Rework `do_copy`** at `headroom.py:733-773`. Sketch:

   ```python
   def do_copy(state: ChatState, raw_arg: str) -> None:
       arg = raw_arg.strip().lower()

       if arg == "all":
           _copy_full_reply(state)
           return
       if not arg and not state.last_blocks:
           _copy_full_reply(state)
           return

       # Existing block-index path below, unchanged.
       if not state.last_blocks:
           print(f"{DIM}no code blocks in the most recent reply{RESET}")
           return
       # ...
   ```

   Extract `_copy_full_reply(state)` that:
   - Returns early with `{DIM}no assistant reply to copy{RESET}` if
     `state.messages` is empty or the last role isn't `assistant`.
   - Reuses `_clipboard_command()` and the same subprocess flow as
     the block-copy path. Factor out the clipboard-write+error
     handling if that reads cleaner; otherwise inline is fine.
   - On success, prints `copied full reply (L lines, C chars) to
     clipboard` in the existing `{DIM}...{RESET}` style.

2. **Update `/help`** at `headroom.py:586`:

   ```
   /copy, /cp <n>        copy code block N from the most recent reply
   /copy, /cp all        copy the full text of the most recent reply
   ```

### Done when

- `/copy all` copies the full last reply and prints the summary.
- `/copy` on a prose-only reply falls through to full-reply copy.
- All existing `/copy N` / multi-block / single-block behaviors
  preserved.
- `/copy all` with no prior reply prints a clean error.
- `/help` documents the new form.

### Testing

- Manual: prose-only reply, `/copy all` → full text copied.
- Manual: prose-only reply, `/copy` (no arg) → full text copied via
  fallback.
- Manual: one-block reply, `/copy` (no arg) → block copied (existing).
- Manual: multi-block reply, `/copy` (no arg) → usage message
  (existing).
- Manual: multi-block reply, `/copy all` → full text including fences.
- Manual: fresh session, `/copy all` → clean error.
- Manual: Ctrl+C mid-reply, `/copy all` → partial on clipboard.
- Manual: `NO_COLOR=1` run — messages plain.
- `python -m pytest tests/ -x -q` stays green.

---

## README / docs

Update `README.md` in one pass after all three phases ship:

- Document `/fence <prompt>` as "wrap the reply in a Panel for easy
  copying, prose only."
- Document `/copy all` as the fallback for any reply.
- Clarify that `/copy` with no arg now has a smart default: single
  block → that block; no blocks → full reply; multiple blocks →
  usage.

## Rollback

Each phase is one small commit, independently revertable:

- Phase 1: revert the console swap and comment edit.
- Phase 2: remove the constant, `SLASH_COMMANDS` entry, dispatch
  branch, help line.
- Phase 3: restore the original `do_copy` and help line.

No schema, no config, no state migration at any phase.

## Files touched (cumulative)

- `headroom.py` — all three phases.
- `README.md` — one docs pass after Phase 3.
- `tests/` — add cases for `/copy all` if `do_copy` is tested;
  no new tests required for Phase 1 or 2.
