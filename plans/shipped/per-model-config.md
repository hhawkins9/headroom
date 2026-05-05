# Per-model config: per-model defaults for `options` and `think`

> **Status: shipped.** Merged to main 2026-04-20. Smoke-tested: FA and
> think values confirmed correct via tcpdump across 26b → 31b → 26b
> model switches. Drafted 2026-04-20, revised same day to resolve
> via `/api/show` so custom modelfiles built `FROM` a known base
> inherit the parent's config automatically. Small, mostly single-file
> change to work around two open Ollama bugs (#15350, #15368) that
> hang Flash Attention on `gemma4:31b` Dense at agentic prompt sizes.
>
> **Branch:** `per-model-config`. All work for this plan lives on that
> branch; merge back to `main` once the smoke pass is clean.

## Problem

`stream_chat` builds the `/api/chat` payload uniformly for every model
([headroom.py:524-531](headroom.py:524)):

```python
payload = {
    "model": state.model,
    "messages": state.messages,
    "stream": True,
    "options": {"num_ctx": state.num_ctx},
}
if state.think is not None:
    payload["think"] = state.think
```

Two real Ollama bugs make uniform options the wrong default for my
local setup:

- **ollama/ollama#15350** — Flash Attention hangs indefinitely on
  `gemma4:31b` Dense once prompt eval crosses ~3-4K tokens. Short
  prompts work; MoE variants work; FA off works (slowly).
- **ollama/ollama#15368** — Same hang on Apple Silicon (M5 Max).
  Documents `gemma4:26b` MoE as unaffected; attributes the bug to
  Gemma 4's hybrid attention (50 sliding-window @ 256-dim + 10 global
  @ 512-dim) not being handled correctly in the FA kernel.

Operational consequence on this machine:

- `gemma4:26b` (MoE): FA on + thinking on → fast, reasons well.
- `gemma4:31b` (Dense): FA must be off (or every agentic prompt
  hangs). At ~15 tok/s with FA off, the thinking-token tax is
  unacceptable, so thinking is also off.

The Ollama server is launched with `OLLAMA_FLASH_ATTENTION=1`
globally. Per-request `options.flash_attention: false` overrides the
server default, so the fix is entirely client-side. Today, switching
to `gemma4:31b` via `/model` requires me to also remember to
`/think off` and there is no mechanism at all to set
`flash_attention: false` per request — it's hardcoded server-on.

A pure exact-name dict would also miss any custom modelfile (`ollama
create my-gemma4-31b -f Modelfile`) — same weights, same FA bug, but
a different name string. The bug is architectural, so a custom built
`FROM gemma4:31b` should pick up the parent's config automatically
rather than requiring me to re-add an entry every time I tweak a
modelfile.

## Approach

Add a `MODEL_CONFIG` dict near the other constants. On model resolve
(startup + every `/model` switch), call `/api/show` to get
`details.parent_model` and pick the config via:

1. Exact match on `state.model`.
2. Match on `parent_model` returned by `/api/show`.
3. `DEFAULT_MODEL_CONFIG`.

Cache the resolved config on `ChatState` so `stream_chat` doesn't
re-call per message. Merge into the payload with caller-explicit
values winning over the model-config defaults.

```python
# Per-model request defaults. Worked around for two open Ollama bugs:
#   - ollama/ollama#15350: FA hangs on gemma4:31b Dense at ~3-4K+ prompt eval
#   - ollama/ollama#15368: same hang on Apple Silicon; gemma4:26b MoE OK
# Resolution is exact name → /api/show parent_model → DEFAULT, so a
# custom modelfile `FROM gemma4:31b` inherits without an extra entry.
# Update entries here when upstream fixes land. No env var, no TOML —
# personal tool, dict-in-source is the source of truth.
MODEL_CONFIG: dict[str, dict[str, Any]] = {
    "gemma4:26b": {
        "options": {"flash_attention": True},
        "think": True,
    },
    "gemma4:31b": {
        "options": {"flash_attention": False},  # FA hang: ollama#15350, #15368
        "think": False,                          # no thinking tax without FA
    },
}
DEFAULT_MODEL_CONFIG: dict[str, Any] = {"options": {}, "think": None}
```

Note: `DEFAULT_MODEL_CONFIG["think"]` is `None`, not `False` as in the
prompt sketch. Reason: the existing `ChatState.think` three-state
contract ([headroom.py:150](headroom.py:150)) treats `None` as "let
Ollama decide" and only emits the `think` field when it's a bool. An
unknown model with no opinion should preserve that auto behavior, not
silently force thinking off.

### Resolution: `/api/show` and caching

`/api/show` is on the same `state.host` (existing `_http_post` works
against it; sub-millisecond locally). The relevant response field is
`details.parent_model` — Ollama populates this from the modelfile's
`FROM` line for custom models, and leaves it empty (`""`) for base
models pulled directly from the registry.

New helper, sketch:

```python
def _resolve_model_config(host: str, model: str) -> dict[str, Any]:
    """Pick the MODEL_CONFIG entry for `model`, falling back to its
    parent_model (per /api/show) then DEFAULT_MODEL_CONFIG. Diagnostic
    prints on the unhappy paths; never raises."""
    if model in MODEL_CONFIG:
        return MODEL_CONFIG[model]
    parent = ""
    try:
        resp = _http_post(f"{host}/api/show", {"name": model}, stream=False)
        parent = (json.loads(resp).get("details") or {}).get("parent_model", "") or ""
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
        print(
            f"{RED}model config: /api/show failed for {model}: {e}; "
            f"using defaults{RESET}", file=sys.stderr,
        )
        return DEFAULT_MODEL_CONFIG
    if parent and parent in MODEL_CONFIG:
        _console.print(
            f"model config: {model} → matched via parent {parent}",
            style="dim",
        )
        return MODEL_CONFIG[parent]
    _console.print(
        f"model config: no entry for {model} "
        f"(parent: {parent or 'none'}); using defaults",
        style="dim",
    )
    return DEFAULT_MODEL_CONFIG
```

Three diagnostic prints, all fire at most once per resolve (i.e., per
`/model` switch + once at startup), none per-request:

1. **`/api/show` failure** → stderr in `RED`. Surfaces "Ollama briefly
   unreachable" without blocking the chat.
2. **Parent-model match succeeded** → dim line. This is the case the
   user explicitly wants to see fire (custom modelfile auto-inherits).
   Its absence on a custom-of-custom tells you the one-level-deep
   caveat just bit.
3. **Unmapped model, defaults used** → dim line including the parent
   value (or `"none"`). Tells you what dict key to add if you want
   custom config for it.

Cache the result on `ChatState`. Add:

```python
resolved_model_cfg: dict[str, Any] = field(
    default_factory=lambda: dict(DEFAULT_MODEL_CONFIG)
)
```

and a small helper `state.refresh_model_config()` that calls
`_resolve_model_config(self.host, self.model)` and stores the result.
Call it at startup (after `ChatState` construction in `main`) and at
the end of the `/model <name>` handler ([headroom.py:1043](headroom.py:1043)).

### Precedence

For both `options` keys and the top-level `think`:

1. **Explicit caller value wins.** If `state.think` is not `None`
   (set via `--think` CLI or `/think on|off`), it overrides the
   resolved config's `think`. Caller-set keys in the `options` dict
   win over config defaults.
2. **Resolved model config fills gaps.**
3. **Hardcoded fallback last.** Today that's `num_ctx` in `options`
   and "omit `think`" at top level — both already handled.

The `state.think` override matters: `/think on` while `gemma4:31b` is
active should send `think: true`, not silently get clobbered by the
model config's `think: False`.

## Changes

### `headroom.py`

1. **Add `MODEL_CONFIG` and `DEFAULT_MODEL_CONFIG`** in the constants
   block ([headroom.py:42-49](headroom.py:42)), directly after
   `DEFAULT_MODEL`. Include the comment block linking the two Ollama
   issues and noting the resolution chain.

2. **Add `_resolve_model_config(host, model)`** alongside other module
   helpers. Per the sketch above. Catches `URLError`,
   `JSONDecodeError`, `OSError` from `_http_post` / `json.loads`;
   never raises.

3. **Extend `ChatState`** ([headroom.py:143-160](headroom.py:143)):
   - Add `resolved_model_cfg: dict[str, Any] = field(...)` defaulting
     to a copy of `DEFAULT_MODEL_CONFIG`.
   - Add method `refresh_model_config(self)` that sets it via the
     helper above. Keep `ChatState` decoupled from network concerns
     by passing `host` / `model` from its own fields rather than
     importing globals.

4. **Modify `stream_chat`** ([headroom.py:524-531](headroom.py:524))
   to merge from the cached config (no network call here):

   ```python
   model_cfg = state.resolved_model_cfg

   options: dict[str, Any] = {"num_ctx": state.num_ctx}
   for k, v in model_cfg.get("options", {}).items():
       options.setdefault(k, v)  # caller-set keys win

   payload = {
       "model": state.model,
       "messages": state.messages,
       "stream": True,
       "options": options,
   }
   think_val = state.think if state.think is not None else model_cfg.get("think")
   if think_val is not None:
       payload["think"] = think_val
   ```

5. **`/model` handler** ([headroom.py:1043](headroom.py:1043)) — after
   it mutates `state.model`, call `state.refresh_model_config()`.
   This is the only behavior-adjacent change to the command itself
   (it still doesn't take any new args or print anything new beyond
   what the helper emits).

6. **`main`** ([headroom.py:1112](headroom.py:1112)) — after
   constructing `ChatState`, call `state.refresh_model_config()` once
   so the startup model is resolved before the first message.

### `README.md`

Add a brief "Per-model config" section. Cover:

- What `MODEL_CONFIG` is and where it lives.
- How to add a model: a dict entry with `options` (merged into the
  request `options`) and/or `think` (top-level default; `None` to
  defer to Ollama).
- The exact → parent → default resolution order, and the implication
  that a custom modelfile built `FROM` a known base inherits the
  base's config automatically (one level deep).
- Why `gemma4:31b` ships with `flash_attention: false` and
  `think: False` — link the two issue numbers, note the dependency
  on `OLLAMA_FLASH_ATTENTION=1` server-side and the per-request
  override behavior.
- That CLI/`/think` overrides win over the dict.

Don't bootstrap any config-file or env-var docs — the dict is the
source of truth and stays that way until it isn't.

### No changes needed

- `--think`, `/think`, and `ChatState.think` semantics — preserved.
  `auto` still means "defer," only now it defers to the model config
  before falling through to Ollama.
- Server launch / `OLLAMA_FLASH_ATTENTION` — out of scope per the
  task. Server stays FA-global-on.
- `do_load`, `do_save`, save-file schema — untouched.
  `resolved_model_cfg` is runtime-only state, not persisted.
- Slash commands other than `/model` — untouched.

## Done when

- With `state.model == "gemma4:31b"` and no explicit `--think` /
  `/think`, the outgoing `/api/chat` body has
  `options.flash_attention == False` and top-level `think == False`.
- After `/model gemma4:26b`, the next request body has
  `options.flash_attention == True` and `think == True`.
- `ollama create my-gemma4-31b -f <Modelfile FROM gemma4:31b>` then
  `/model my-gemma4-31b` prints
  `model config: my-gemma4-31b → matched via parent gemma4:31b` and
  the next request body has FA off + `think: false`.
- `/model llama3.3:latest` (or any unmapped model with no mapped
  parent) prints
  `model config: no entry for llama3.3:latest (parent: none); using
  defaults` and the body has `options == {"num_ctx": ...}` with no
  `flash_attention` or `think` keys.
- `/think on` while `gemma4:31b` is active forces `think: true` on
  the wire (caller override wins). `/think auto` reverts to the
  model-config default.
- If Ollama is unreachable when `/model` is invoked, a single red
  stderr line names the failure, the chat stays alive, and the
  resolved config falls back to `DEFAULT_MODEL_CONFIG`.
- `python -m pytest tests/ -x -q` stays green.

## Testing

- **Unit test** (`tests/test_model_config.py`, new file). Tight
  scope, not a framework. Cover:
  - `_resolve_model_config` with exact match → returns that entry,
    no network call (mock `_http_post` and assert it wasn't called).
  - `_resolve_model_config` with unknown model + parent in dict →
    returns parent's entry; `/api/show` was called once.
  - `_resolve_model_config` with unknown model + no/unmapped parent
    → returns `DEFAULT_MODEL_CONFIG`.
  - `_resolve_model_config` with `_http_post` raising `URLError` →
    returns `DEFAULT_MODEL_CONFIG`, no exception escapes.
  - Payload merge: caller-set `state.think == True` on `gemma4:31b`
    → payload has `think: true` (caller wins over config's `False`).
  - Payload merge: caller pre-populates `options["flash_attention"]
    = True` on `gemma4:31b` → payload keeps `True` (caller wins).
  - Unknown model + `state.think is None` → no `think` key emitted.
- **Manual smoke**:
  - Start headroom with `gemma4:31b`. Send a message. Confirm
    payload via a temporary `print(json.dumps(payload))` before
    `_http_post`, or `mitmproxy` against `localhost:11434`. Expect
    FA off, `think` false.
  - `/model gemma4:26b`, send another, confirm FA on, `think` true.
  - `ollama create test-31b -f` a one-line modelfile `FROM
    gemma4:31b`. `/model test-31b`. Confirm parent-match dim line
    fires and request body has FA off + `think: false`.
  - `/model llama3.3:latest` (or anything unmapped). Confirm the
    "no entry" dim line and clean fallback body.
  - `/think on` on `gemma4:31b`, confirm `think: true` on wire.
    `/think auto`, confirm `think: false` returns.
  - Stop the Ollama server, then `/model gemma4:26b` → red stderr
    line, chat doesn't crash. Restart server, `/model` again,
    normal resolution resumes.
- The prompt asks for end-to-end FA behavior verification, but the
  client can only assert on what it sends. We verify the request
  body, not that the bug stops triggering — Ollama upstream owns
  the latter.

## Rollback

Single commit covering the dict, helper, `ChatState` field +
refresh, `stream_chat` merge, `/model` and `main` call sites, README
section, and test file. Revert restores uniform options, the
existing `state.think`-only think handling, and the no-`/api/show`
startup path. Save files written before/during/after this change are
interchangeable — `resolved_model_cfg` is runtime-only.

## Alternatives considered (rejected)

- **Externalize to TOML / env / `~/.config/headroom/models.json`.**
  Premature. One user, two affected models, dict-in-source is
  reviewable and lives next to the code that reads it.
- **Add a `/config` or `/set flash_attention` runtime command.**
  Out of scope per the task; this is a "fix the default" change,
  not a "expose another knob" change.
- **Push the FA toggle into a shell wrapper or launchd plist.**
  Server-side toggle is global, not per-request.
- **Pure exact-name dict, no `/api/show`.** Originally proposed;
  user pushed back because it would force re-adding an entry every
  time they iterate on a custom modelfile. The `/api/show` call is
  local, sub-millisecond, and only fires on resolve, so the cost is
  negligible compared to the ergonomic win.
- **Recursive parent walk for custom-of-custom.** Skipped for v1.
  The "no entry, parent: <name>" diagnostic will tell us if this
  ever bites in practice; trivial to add a `while parent and parent
  not in MODEL_CONFIG` loop later.
- **Heuristic match on substring (e.g. `"gemma4:31b" in
  state.model`).** Brittle — false positives on unrelated similarly-
  named models. The `/api/show` parent lookup is the structural
  version of the same idea.
- **Set `DEFAULT_MODEL_CONFIG["think"] = False`** (as in the prompt
  sketch). Would silently override the existing "auto = let Ollama
  decide" semantic for every unmapped model. `None` preserves
  current behavior.
- **Per-request payload-applied logging.** Considered for debugging
  the parent-resolution caveat but rejected as steady-state noise.
  The three resolve-time prints cover the same ground without
  firing on every message.

## Files that may need edits

- `headroom.py` — `MODEL_CONFIG` constants block,
  `_resolve_model_config` helper, `ChatState` field +
  `refresh_model_config`, `stream_chat` payload assembly, `/model`
  handler, `main` startup.
- `README.md` — new "Per-model config" section.
- `tests/test_model_config.py` — new, small.
