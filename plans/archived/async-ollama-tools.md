# Async transport + tool-calling loop (ollama SDK adoption)

> **Status: planned.** Drafted 2026-04-20 after a comparison with
> `oterm`'s streaming architecture. Swaps the hand-rolled
> `urllib`-over-stdlib transport for the official `ollama` Python
> SDK, flips the REPL to `asyncio`, and adds a tool-calling loop —
> keeping `CodeBlockStreamer` and the rest of the rendering model
> untouched. Privacy posture (local-only by default) is preserved.

## Why

Three wins, unbundled:

1. **Transport cleanup.** Delete `_http_post` / `_http_get`, the
   JSON-line parsing loop, and the recent `http.client.IncompleteRead`
   patch (commit `d8b44c9`). All three concerns live inside the SDK.
   Typed `ChatResponse` / `Message` objects replace dict digs.
2. **Async event loop.** `asyncio.CancelledError` replaces
   `KeyboardInterrupt` for cancel — cleaner teardown, no
   `finally`-block terminal cleanup. Unblocks future work (keystroke
   cancel during stream, parallel subrequests) without another
   rewrite.
3. **Tool-calling loop.** Native Ollama function calling works on
   every tool-capable local model (llama 3.1/3.2, qwen2.5, etc.).
   Lands as plumbing only — zero tools registered on ship — so it's
   foundational without widening scope.

No UI framework change. This is not a Textual migration; `Rich.Live`
and `CodeBlockStreamer` stay.

## Non-goals

- MCP integration. A follow-up plan, gated on actual demand.
- Textual TUI. Different product; see the oterm comparison for why.
- Any built-in tool (filesystem, shell, web). Shipping the loop
  without tools is intentional — tools are trust-sensitive and
  deserve their own plan.
- Changing save-file schema. Tool interactions are transient within
  a turn; only the final assistant text persists in
  `state.messages`.

## Approach

Two phases, each a single revertable commit.

### Phase 1 — SDK + async

- Add `ollama>=0.4` to `requirements.txt`.
- Convert `main` / `repl` to async (`asyncio.run(main())`,
  `PromptSession.prompt_async()`).
- Rewrite `stream_chat` as `async def` using
  `ollama.AsyncClient(host=state.host).chat(..., stream=True)`.
  Iterate with `async for response in stream`; feed
  `response.message.content` through `CodeBlockStreamer.feed`
  exactly as today.
- Rewrite `check_ollama_alive`, `get_model_context_window`,
  `list_local_models`, `do_model`'s `/api/show` call as async using
  the same `AsyncClient`.
- Replace `KeyboardInterrupt` with `asyncio.CancelledError`;
  preserve the "partial response kept in history" behavior.
- Delete `_http_post`, `_http_get`, the JSON-line loop, and the
  `IncompleteRead` handler.

### Phase 2 — tool loop

- Introduce `ToolCall` type (dict with `tool` JSON schema +
  `callable`) and a module-level `TOOL_DEFS: list[ToolCall] = []`
  registry. Empty on ship.
- In `stream_chat`, mirror oterm's pattern: collect `tool_calls`
  from the stream, execute after the stream completes, re-enter a
  recursive `_stream_turn` with the tool-response messages, yield
  through to the same `streamer`.
- Tool interactions live in an ephemeral `tool_messages` list
  scoped to the turn. Only the final assistant text appends to
  `state.messages`. `/save` and `/load` unchanged.
- `/tools` slash command lists registered tools (prints "none" on
  ship). Provides a visible handle for the feature even with an
  empty registry.

## Design decisions

- **Fully async, not hybrid.** `prompt_toolkit` supports
  `prompt_async` cleanly; running one-shot API calls sync inside an
  async REPL means either nesting event loops or blocking the loop.
  Flipping the whole REPL is simpler than a partial conversion.
- **Keep `state.messages` as `list[dict]`.** The SDK accepts
  dict-shaped messages interchangeably with `Message`. No state
  migration, no save-file schema change, no `/load` compatibility
  break.
- **Tool interactions stay out of persisted history.** The assistant
  message stored to `state.messages` is the *final* text only —
  tool-call request messages and tool-response messages are scratch
  within the turn. Matches oterm's `self.history.append(Message(
  role="assistant", content=text))` on line 163 of `ollamaclient.py`.
  Keeps save files forward- and backward-compatible.
- **Preserve `CodeBlockStreamer` verbatim.** The streamer is fed
  `piece` strings today and that interface stays. Async only
  changes *who calls `feed`*, not the streamer itself.
- **Cancellation via task + signal handler.** `repl` creates
  `asyncio.create_task(stream_chat(...))`; a `SIGINT` handler
  registered for the duration of the stream calls `task.cancel()`.
  `stream_chat` catches `CancelledError`, prints `[interrupted]`,
  preserves partial `assistant_content`, re-raises after cleanup so
  the REPL sees a clean cancel. Identical UX to today's
  Ctrl+C-keeps-partial behavior.
- **Spinner stays sync.** `Spinner` writes to stdout on a thread
  today. That's fine inside an async program; no reason to convert
  it. Start/stop calls are already sync.
- **Tool-call recursion depth cap.** Borrow oterm's shape but add a
  max-depth guard (default 5). Prevents a misbehaving model from
  looping tool calls forever. Configurable later if needed; not
  exposed on ship.
- **`/tools` exists on ship.** Lists registered tools. Needed for
  Phase 2 to be observable even with an empty registry; also the
  command users will look for.

## Changes

### `requirements.txt`

Add `ollama>=0.4`. Recheck at implementation time: the SDK pulls in
`httpx` and `pydantic` transitively, which may already cover
anything we were about to add otherwise. If `prompt_toolkit` or
`rich` bumps become necessary for async compatibility, bump them in
the same commit rather than splitting a dependency change across
two PRs. Leave a `# transitive deps from ollama` comment above the
new line if the transitives are worth calling out.

### `headroom.py` (Phase 1)

1. **Top-of-file imports:** add
   `from ollama import AsyncClient, ResponseError`. Drop
   `urllib.request`, `urllib.error`, `http.client` once the callers
   below are converted.

2. **Module-level client helper:** `_client(host)` returns
   `AsyncClient(host=host)`. Constructed per-call so `state.host`
   changes (via config reload, future `/host` command) take effect
   without restart.

3. **`check_ollama_alive`** (`headroom.py:394`): `async def`. Call
   `await client.ps()` (or `client.list()` — cheapest liveness
   probe). Catch `ResponseError` and `httpx`-family exceptions;
   print the same "Is `ollama serve` running?" message.

4. **`get_model_context_window`** (`headroom.py:423`),
   **`list_local_models`** (`headroom.py:443`),
   **`do_model`** (`headroom.py:453`): `async def`. Use
   `await client.show(model)` and `await client.list()`.
   `_parse_context_window` stays sync — it just inspects a dict.

5. **`stream_chat`** (`headroom.py:497`): `async def`. Replace the
   `_http_post(..., stream=True)` + `for line in resp` block with:
   ```python
   stream = await client.chat(
       model=state.model,
       messages=state.messages,
       options={"num_ctx": state.num_ctx},
       stream=True,
       think=state.think,
   )
   async for response in stream:
       msg = response.message
       thought = msg.thinking or ""
       piece = msg.content or ""
       # ... existing spinner / thinking / piece handling ...
       if response.done:
           prompt_eval_count = response.prompt_eval_count or 0
           eval_count = response.eval_count or 0
           eval_duration_ns = response.eval_duration or 0
           break
   ```
   Replace `except KeyboardInterrupt` with
   `except asyncio.CancelledError` — same body, re-raise after
   cleanup.  Replace
   `except (urllib.error.URLError, ConnectionError,
   http.client.IncompleteRead)` with
   `except (ResponseError, httpx.HTTPError)` (or catch broader
   `Exception` and log — the SDK's exception hierarchy is the
   surface to match here).

6. **`repl`** (`headroom.py:900`): `async def`. Swap
   `session.prompt(...)` for `await session.prompt_async(...)`.
   Await each command handler that became async
   (`stream_chat`, `do_model`, `do_models`).

7. **`main`** (`headroom.py:1022`): `async def main()` body,
   wrapped at the entrypoint with
   `if __name__ == "__main__": asyncio.run(main())`.

8. **Signal handling during stream:** in `stream_chat`, register a
   `SIGINT` handler on the running loop that cancels the current
   task; unregister in `finally`. Keeps Ctrl+C behavior identical
   from the user's seat.

9. **Comment/docstring pass.** Several comments narrate the
   soon-to-be-deleted transport:
   - `stream_chat`'s docstring at `headroom.py:498` mentions
     `/api/chat` and "stream tokens to stdout" — rewrite to say
     "stream via `ollama.AsyncClient`".
   - The "Handles Ctrl+C mid-stream" line (`headroom.py:502`)
     becomes "Handles `asyncio.CancelledError` mid-stream".
   - `_http_post`'s docstring disappears with the function; verify
     no other site references it.
   - The inline comment at `headroom.py:610` ("Only the final chunk
     has the counts…") still applies — leave it.
   - `check_ollama_alive`'s "Hit /api/version" note (`:395`)
     becomes something like "Probe via `AsyncClient.list()`".
   - Any `# urllib`/`# http.client`-adjacent comments: delete
     alongside the imports.
   Rule of thumb: every comment that names a stdlib symbol or a
   raw HTTP path should be reread after the mechanical swap;
   either it's still accurate (rare) or it's lying about the code
   next to it (common).

### `headroom.py` (Phase 2)

1. **New `ToolCall` TypedDict** near the top, matching oterm's
   shape: `{"tool": <ollama tool JSON>, "callable": Callable}`.
   `TOOL_DEFS: list[ToolCall] = []` at module scope.

2. **Extract `_stream_turn(state, streamer, messages, depth)`**
   from `stream_chat`. Handles a single model call + tool
   dispatch. `stream_chat` calls it with the full history; the
   function recurses on tool-call responses with appended
   `tool_messages`, up to `_MAX_TOOL_DEPTH = 5`.

3. **Tool dispatch block** after the `async for`: if
   `pending_tool_call`, look up each `tool_call["function"]["name"]`
   in `TOOL_DEFS`, await/call the callable with
   `**tool_call["function"]["arguments"]`, append
   `{"role": "tool", "content": str(result), "name": name}` to
   `tool_messages`, then recurse. Mirror oterm's
   `ollamaclient.py:128-163`, minus the thinking-insertion
   subtlety (we don't persist thinking anyway).

4. **`tools` field** passed to `client.chat`: derived from
   `[td["tool"] for td in TOOL_DEFS]`. Empty list on ship → same
   wire behavior as today.

5. **`/tools` slash command**: prints each registered tool name +
   one-line description, or "no tools registered" if the list is
   empty. One handler function, one `SLASH_COMMANDS` entry, one
   `print_help` line.

### `tests/`

- `tests/test_streaming.py` — rewrite against the async SDK.
  `AsyncClient` is easy to fake (monkeypatch `client.chat` to
  return an async iterator over canned `ChatResponse` objects).
  Preserve the existing cases (connection failure, thinking
  output, malformed response).
- `tests/test_code_block_streamer.py` — no changes. Streamer
  interface unchanged.
- New `tests/test_tool_loop.py` (Phase 2): fake tool registered
  via `TOOL_DEFS`, canned stream that emits a `tool_calls` message,
  verify the tool is executed and the final text lands in history.
  Verify `_MAX_TOOL_DEPTH` short-circuits runaway recursion.

### `README.md`

Not a no-op — reread end-to-end after Phase 1 and again after Phase
2. Specific sections that need a pass:

- **Requirements / install.** If the README pins a Python version,
  confirm `ollama>=0.4` and `asyncio.run` usage are within it.
  Mention the new dep where dependencies are listed.
- **Ollama setup / "how it talks to Ollama".** Any prose that
  describes `urllib` calls, `/api/chat`, or "plain HTTP" needs to
  say "official `ollama` Python SDK" instead. Keep the
  local-only/privacy language; it's still accurate.
- **Ctrl+C behavior.** If the README documents cancel semantics
  (partial response kept, prompt returns), verify the wording
  after the `CancelledError` swap — user-visible behavior is
  unchanged but the mechanism isn't.
- **Tool calling (Phase 2).** Add a short section: what `/tools`
  does, the fact that no tools ship registered by default,
  explicit note that the loop is local-only and adding tools is a
  trust decision. One or two paragraphs, not a framework.
- **Examples / screenshots.** No visual change expected; skip
  unless a screenshot depicts stdlib module names (unlikely).

### No changes needed

- `CodeBlockStreamer`, `Spinner`, `ChatState`, save-file schema,
  `do_save` / `do_load`, `/copy`, `/fence`, `/media` (once
  shipped), `config.example.json`. All untouched.

## Edge cases

- **Older Ollama server without tool support.** Passing `tools=[]`
  is a no-op on any server version. The tool loop only activates
  when a response carries `tool_calls`, which older servers won't
  emit. Phase 2 degrades silently to Phase 1 behavior on pre-0.4
  servers.
- **Tool registered but model doesn't support tools.** Model
  ignores the `tools` field; stream emits only content. No error,
  no regression.
- **Tool callable raises.** Log the exception, append a synthetic
  `{"role": "tool", "content": f"error: {e}", "name": name}` to
  `tool_messages`, continue the recursion. Matches oterm's shape
  but without oterm's early `return` (which drops the turn).
- **Tool recursion hits depth cap.** Print a dim warning, keep the
  partial assistant text from the last stream, stop. Same
  `state.messages.append` discipline as a normal turn end.
- **Ctrl+C during tool execution.** The tool callable runs awaited
  or sync; a `CancelledError` mid-await cancels cleanly. Sync
  callables are atomic — Ctrl+C interrupts between tools, not
  inside one. Acceptable; none of our tools are registered on
  ship.
- **`/load`ing a file written by a pre-Phase-1 headroom.** Same
  shape. No migration. Save files written by Phase 1/2 headroom
  are also consumable by pre-Phase-1 (they contain the same
  user/assistant dicts).
- **`think` field on older servers.** Already handled — set to
  `None` by default in `ChatState`; SDK treats unset as absent.

## Done when

**Phase 1:**
- Default session streams identically to today — prose, code
  panels, thinking output, status line, all visually unchanged.
- `Ctrl+C` mid-stream keeps the partial response in history and
  prints `[interrupted]`; no stray terminal state, no tracebacks.
- Network failure mid-stream (kill `ollama serve` during a reply)
  is caught, partial content retained, error logged to stderr.
- `_http_post` / `_http_get` deleted; no `urllib.request` import
  remains in `headroom.py`.
- `python -m pytest tests/ -x -q` green. `test_streaming.py`
  rewritten against the SDK.

**Phase 2:**
- `/tools` command exists and prints "no tools registered" on
  ship.
- With a fake tool registered (in a test), a model response
  carrying `tool_calls` triggers the tool, threads the result
  back, and lands the final assistant text in `state.messages`.
- Depth cap hits cleanly on a mocked infinite-tool-call model.
- No change to `/save` / `/load` round-trip for existing files.

## Testing

- `python -m pytest tests/ -x -q`.
- Manual smoke (Phase 1):
  - Long prose-heavy reply. Visual diff against pre-change — look
    for any change in prose rendering, code block timing, thinking
    output, status line.
  - Reply with multiple code blocks. Fence-boundary behavior
    unchanged (this is the streamer, not the transport, but verify).
  - Ctrl+C mid-reply. Partial content in scrollback +
    `[interrupted]` + status line. Next prompt accepts input cleanly.
  - Kill `ollama serve` mid-reply. Error line, partial kept,
    recover with `ollama serve` + next prompt.
  - `/model`, `/models`, `/save`, `/load`, `/copy`, `/clear`,
    `/info`, `/help` all functional.
  - `render_markdown: false` path — no regression.
- Manual smoke (Phase 2):
  - `/tools` on empty registry — prints "no tools registered".
  - Register a trivial in-process tool in a scratch branch (e.g.,
    `get_current_time`), ask the model to use it, verify the tool
    runs and the answer incorporates the result. Not shipped;
    verification only.

## Rollback

Two commits, each independently revertable.

- **Phase 2 revert:** removes tool loop and `/tools`. Phase 1
  behavior intact; save files unchanged.
- **Phase 1 revert:** restores `urllib` transport and sync REPL.
  `ollama` stays in `requirements.txt` only if Phase 2 still
  depends on it — since Phase 2 reverts first, a full rollback
  removes the dep too. No save-file impact.

Worst-case full-rollback cost: two `git revert`s and one
`pip uninstall ollama`. No migrations.

## Alternatives considered (rejected)

- **Hybrid sync/async.** Keep `repl` sync, run `stream_chat` via
  `asyncio.run` per turn. Tempting — smaller diff — but you lose
  the cancellation story (new event loop per turn = no persistent
  task to cancel from a signal handler) and can't later layer
  keystroke-level cancel or concurrent requests without redoing it.
  Go full async once.
- **`ollama.Client` (sync) for everything.** SDK offers a sync
  client too. Gets us off `urllib` but keeps the blocking-read
  problem — the spinner thread, Ctrl+C-in-`try/finally`, and
  `http.client.IncompleteRead` surface all remain. Sync client buys
  less than half the win for the same code-touch cost.
- **Ship transport + tools in one commit.** Smaller total churn
  but mixes two concerns in the revert story. Phase split keeps
  each commit's blast radius legible.
- **Persist tool interactions in history.** Matches a strict
  "record everything the model saw" model, but breaks save-file
  compatibility and bloats `state.context_tokens` with tool
  scratch. oterm's approach (drop tool messages, keep only final
  assistant text) is the right trade for a REPL where the user
  cares about the conversation, not the trace.
- **MCP support now.** Out of scope. MCP is the main reason *to
  want* a tool loop, but each MCP server is a trust decision; the
  loop itself is strictly local. Land the loop first; ship MCP in
  a gated plan with explicit server-whitelist UX.
- **Textual migration.** Would unlock a persistent chat UI and
  slot oterm's widget model in wholesale, but that's a different
  product — loses REPL-native properties (shell piping, native
  scrollback, raw-text copy, single-file simplicity). Explicitly
  off the table for this plan.

## Files that may need edits

- `headroom.py` — imports, `_client`, `check_ollama_alive`,
  `get_model_context_window`, `list_local_models`, `do_model`,
  `stream_chat` (extracted into `_stream_turn` in Phase 2), `repl`,
  `main`, new `TOOL_DEFS` + `/tools` handler, plus a comment /
  docstring sweep (see Phase 1 step 9).
- `requirements.txt` — add `ollama>=0.4`; recheck transitive deps
  and any `prompt_toolkit` / `rich` pins at implementation time.
- `README.md` — Ollama-transport prose, Ctrl+C semantics, install
  section, and a new `/tools` section in Phase 2 (see
  `README.md` subsection above).
- `tests/test_streaming.py` — rewrite against async SDK.
- `tests/test_tool_loop.py` — new (Phase 2).

## Branch workflow

Single branch `async-ollama`. Two commits:
`phase-1-async-sdk`, `phase-2-tool-loop`. Ship Phase 1 to `main`
first, soak for a day on real use, then ship Phase 2. No shared
branch off Phase 1 needed — Phase 2 rebases on `main` once Phase 1
lands.
