# Mid-conversation model switching ✓ shipped

Add `/model` so the user can change the active Ollama model without exiting or
clearing the conversation. The next turn is sent to the new model; prior
messages stay intact.

## Scope

- `/model` — show the current model.
- `/model <name>` — switch to `<name>`. Validate it exists locally (reuse
  [get_model_context_window](../headroom.py:284), which already 404-checks via
  `/api/show`). On success, update `state.model` and `state.num_ctx`.
- `/models` — list locally available models via `GET /api/tags`.

Out of scope: per-message model overrides, remote pulls, alias management,
changing `num_ctx` manually. If the new model has a smaller context window than
the current `context_tokens`, print a warning but allow the switch — the next
turn will surface the real error from Ollama.

## Implementation

All changes in [headroom.py](../headroom.py). No new files.

1. **New helper** `list_local_models(host) -> list[str]`
   - `GET {host}/api/tags`, return sorted `model["name"]` values.
   - Mirrors the error style of [check_ollama_alive](../headroom.py:270).

2. **New helper** `do_model(state, raw_arg)`
   - Empty arg → print current `state.model` and `state.num_ctx`.
   - Non-empty arg → call `get_model_context_window(state.host, name)`. If it
     returns, assign `state.model = name` and `state.num_ctx = new_ctx`.
   - If `state.context_tokens > new_ctx`, print a yellow warning noting the
     conversation may not fit.
   - Do not touch `state.messages`, `state.context_tokens`,
     `state.last_eval_*`, or `pending_warmup`. The existing status bar picks up
     the new `num_ctx` on the next render.

3. **New helper** `do_models(state)`
   - Print the list from `list_local_models`, marking the current one.

4. **Wire into the REPL** (around [headroom.py:762](../headroom.py:762))
   - Add `elif cmd == "/model": do_model(state, arg)`
   - Add `elif cmd == "/models": do_models(state)`

5. **Completer + help**
   - Add `"/model"`, `"/models"` to `SLASH_COMMANDS`
     ([headroom.py:61](../headroom.py:61)).
   - Add two lines to [print_help](../headroom.py:482).
   - Add the active model line to [print_info](../headroom.py:473) — already
     present, no change needed.

6. **Save/load**
   - No format change. A saved file records the model at save time; on load the
     session keeps whatever model is currently active. (Matches current
     behavior — `do_load` does not override `state.model`.)

## Tests

Add to [tests/test_e2e.py](../tests/test_e2e.py) (or a new `test_model.py` if
the file is getting crowded):

- `/model` with no arg prints the current model.
- `/model <bogus>` leaves `state.model` unchanged and surfaces the 404 error
  path (mock `_http_post` to raise `HTTPError(code=404)`).
- `/model <valid>` updates `state.model` and `state.num_ctx`, leaves
  `state.messages` and `state.context_tokens` untouched.
- `/models` lists names returned by a mocked `/api/tags`.

## Risks

- `get_model_context_window` calls `sys.exit(1)` on 404. That's fine for
  startup but wrong mid-session. Refactor: extract the parsing into a pure
  helper, and have `do_model` catch `HTTPError` itself and print without
  exiting. Startup path stays the same.
- Context-bar math uses `state.num_ctx`; after a switch the percentage will
  jump. Acceptable and informative; no code change needed.

## Non-goals (explicit)

- No mid-stream switching (can't change model while a response is generating).
- No automatic re-fit / trimming if the new context window is smaller.
- No persistence of preferred model across sessions beyond what config already
  does.
