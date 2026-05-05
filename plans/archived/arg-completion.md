# Argument completion for `/load` and `/model`

> **Status: planned.** Drafted 2026-04-19. Small UX win on top of the
> existing `_SlashCompleter`. Independent of the outstanding feature
> sequence — ships whenever.

## Why

Today the two slash commands with enumerable arguments both make the
user guess:

- `/load` lists files only when invoked bare
  (`headroom.py:702-714`); to actually load one you re-type the full
  filename. No completion, no recall.
- `/model <name>` takes a free-form string that has to match an
  installed Ollama tag exactly. `/models` prints the list as a
  sibling command, so the flow is "run `/models`, read, retype under
  `/model`".

Both commands already know how to produce their candidate lists
(`CONVERSATIONS_DIR.glob("*.json")` and `list_local_models(host)`).
Wiring them into `_SlashCompleter` turns two two-step flows into one
step and removes a class of typos on long model names
(`qwen2.5-coder:14b-instruct-q4_K_M`).

## Approach

Extend `_SlashCompleter` at `headroom.py:112` to branch on the first
token of the buffer. When the buffer is `/load ` or `/ld ` (trailing
space present, or partial filename after), yield completions from the
conversations dir. When it's `/model ` or `/m `, yield from the
installed Ollama models. Otherwise fall through to the existing
command-name completion.

Show the menu as soon as the user hits space after the command. This
is a `PromptSession` behavior, not a completer one: flip
`complete_while_typing=True` at `headroom.py:890` so prompt_toolkit
polls the completer on every keystroke rather than only on Tab. Tab
still accepts the highlighted item — that's free from prompt_toolkit.

The completer needs the current `ChatState` (for `state.host`, so the
Ollama-model fetch hits the right endpoint). Pass it into
`_SlashCompleter`'s constructor at the REPL call site.

### Candidate sources

- **Conversations.** Re-use the same listing logic as
  `do_load`'s bare branch: `sorted(p.name for p in
  CONVERSATIONS_DIR.glob("*.json"))`. Cheap stat, no cache needed —
  directory is small and local.
- **Models.** Call `list_local_models(state.host)` once per
  `PromptSession` lifetime and cache in the completer instance. The
  list doesn't change mid-session often enough to justify re-fetching
  on every space-press, and each call is an HTTP round-trip. If the
  user runs `ollama pull` mid-session, they can restart headroom or
  run `/models` (still useful as a force-refresh path — see below).

### `complete_while_typing` side effects

Flipping this globally changes feel for *all* input, not just slash
commands. The existing `_SlashCompleter` already guards on
`document.text_before_cursor.startswith("/")` so prose typing won't
trigger completions — but the menu will now open the instant the
user types `/`, which is the intended behavior anyway. Worth a manual
smoke pass to confirm it doesn't feel noisy during normal prose.

## Changes

### `headroom.py`

1. **Extend `_SlashCompleter`** (`headroom.py:112-120`) to accept a
   `ChatState` and branch on the parsed first token:

   ```python
   class _SlashCompleter(Completer):
       def __init__(self, state: "ChatState") -> None:
           self._state = state
           self._inner = WordCompleter(SLASH_COMMANDS, ignore_case=True)
           self._model_cache: list[str] | None = None

       def get_completions(self, document, complete_event):
           text = document.text_before_cursor
           if not text.startswith("/"):
               return
           # First token + trailing space → argument completion.
           head, sep, tail = text.partition(" ")
           if sep:
               if head in ("/load", "/ld"):
                   yield from self._complete_conversations(tail)
               elif head in ("/model", "/m"):
                   yield from self._complete_models(tail)
               return
           yield from self._inner.get_completions(document, complete_event)
   ```

   `_complete_conversations` lists `CONVERSATIONS_DIR` and yields
   `Completion(name, start_position=-len(tail))` for each that starts
   with `tail`. `_complete_models` does the same against the cached
   model list, populating the cache on first call.

2. **Pass `state` to the completer** at `headroom.py:889`:

   ```python
   completer=_SlashCompleter(state),
   ```

3. **Flip `complete_while_typing=True`** at `headroom.py:890`.

4. **Optional: force-refresh on `/models`.** After the existing
   `/models` branch prints the list, invalidate the completer's
   model cache so a subsequent `/model ` reflects new pulls without
   a restart. One extra line if we give the completer a
   `refresh_models()` method and hold a reference in `repl()`.

### No changes needed

- `do_load`, `do_model` — behavior unchanged; they still accept a
  filename / model string and don't care whether the user typed it
  or tab-completed it.
- `SLASH_COMMANDS` constant — still used for command-name completion
  when no argument is present.
- Save-file schema, config, README — nothing user-visible beyond the
  completion menu itself.
- `requirements.txt` — prompt_toolkit already does the work.

## Done when

- Typing `/load ` (space) pops the completion menu with every
  `.json` file in `CONVERSATIONS_DIR`; typing further filters; Tab
  accepts; Enter submits the completed `/load <file>`.
- Typing `/ld ` behaves identically.
- Typing `/model ` pops the installed-models list; same filter /
  Tab / Enter behavior.
- Typing `/m ` behaves identically.
- Typing `/` alone still shows the full slash-command menu as before.
- Typing prose (no leading `/`) does not pop a menu.
- An empty `CONVERSATIONS_DIR` (or an Ollama host that fails to
  respond to `/api/tags`) yields no completions and produces no
  error spam — the menu is just empty and the user types freely.
- Startup time is unaffected: the model list is fetched lazily on
  first `/model ` space-press, not at REPL boot.

## Testing

- `python -m pytest tests/ -x -q` — should stay green. Add unit
  coverage for `_SlashCompleter.get_completions` with a stubbed
  state: empty buffer, `/`, `/lo`, `/load `, `/load foo`,
  `/model `, prose. Mock `CONVERSATIONS_DIR` and
  `list_local_models` rather than hitting the filesystem / network.
- Manual smoke:
  - Fresh session, no saved conversations: `/load ` shows empty
    menu, typing a filename still works.
  - `/save foo` then start a fresh session: `/load ` lists
    `foo.json`; Tab completes; Enter loads.
  - `/model ` shows installed models; picking one switches correctly
    (same path as typed today).
  - Ollama host unreachable: `/model ` menu is empty, no traceback.
  - Long prose paragraph with no slash: no completion menu
    flickers.

## Rollback

Single commit. Revert restores the command-only completer and
`complete_while_typing=False`. Save files, config, and user-visible
command semantics are unchanged, so a rollback is a pure UX revert —
no data compatibility concerns.

## Alternatives considered (rejected)

- **Keep `complete_while_typing=False`, trigger menu manually on
  space via a key binding.** Works, but adds a custom
  `KeyBindings` layer for a behavior prompt_toolkit already has a
  flag for. Global `complete_while_typing=True` is the idiomatic
  choice and the existing completer already short-circuits on
  non-slash input, so there's no prose-typing cost.
- **Per-command completer registry / plugin interface.** Overbuilt
  for two commands. If a third candidate appears (`/system <file>`?
  `/set <key>`?), promote the `head in (...)` branches to a dict
  lookup at that point — not before.
- **Pre-fetch the model list at REPL start.** Adds a guaranteed
  HTTP round-trip to startup for a feature the user may not use
  this session. Lazy on first space-press is cheaper in the common
  case and invisible in the feature case (the menu pops after the
  fetch, one-shot).
- **Include `/models` in the same pass (re-use cache).** Out of
  scope — `/models` already works and isn't a completion target.
  The optional cache-invalidation hook is mentioned above but not
  required for the first landing.

## Files that may need edits

- `headroom.py` — `_SlashCompleter` class, `repl()` session
  construction.
- `tests/` — new cases for the extended completer.
