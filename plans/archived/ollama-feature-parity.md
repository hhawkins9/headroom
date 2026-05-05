# Ollama feature parity

> **Status: planned.** Captures capabilities from native `ollama run` /
> `/api/chat` that headroom doesn't currently expose. Audited
> 2026-04-19. Ordered by impact, not by build order — ship in whatever
> sequence makes sense when we come back to this.

## Context

During a session about image-path handling (see
`plans/media-attachments.md` once written), we diagnosed why
`/Users/.../wrapper.png` was rejected. That led to a broader audit of
what else the wrapper drops on the floor relative to Ollama's native
REPL and HTTP API. This doc is that list, so nothing gets lost.

The `/media` work is the immediate priority. This plan is the
follow-up backlog.

## High-impact gaps (real capability lost)

### 1. System prompt

No way to set one. Native Ollama has `/set system "..."` in the REPL,
and `/api/chat` accepts a `system` field (or a leading `{"role":
"system", ...}` message). Without this, personas, tool-style prompting,
and output-shape instructions all require stuffing the first user
message — awkward and lossy on `/clear`.

**Sketch:** `/system <text>` to set (persists across `/clear` unless
also cleared), `/system` bare to show, `/system clear` to remove.
Store on `ChatState.system`, inject as first message in
`stream_chat`. Also accept a `--system` CLI flag and a `system` key in
`config.json`.

### 2. Sampling options

`stream_chat` only sets `num_ctx`. The `options` dict on `/api/chat`
also accepts `temperature`, `top_p`, `top_k`, `seed`,
`repeat_penalty`, `num_predict`, `stop`, and more. No way to get
determinism (`seed` + `temperature=0`) or cap output length
(`num_predict`).

**Sketch:** `/set <key> <value>` REPL command that writes into a
`ChatState.options` dict, merged into the payload. Validate known
keys; warn on unknown. `/set` bare prints current overrides. `/unset
<key>` removes one.

### 3. Structured output (`format`)

Ollama supports `"format": "json"` or a full JSON schema for
constrained decoding. Not plumbed. Useful for any workflow that wants
machine-readable output.

**Sketch:** `/format json` / `/format off` / `/format <path-to-schema.json>`.
Stored on state, added to payload when set. Probably worth a one-shot
variant too (`/format json !` applies to just the next turn).

### 4. Tool calling

`/api/chat` accepts a `tools` array and streams back `tool_calls` on
messages. Gemma/Qwen/Llama-tool-capable models can emit structured
function invocations. The wrapper ignores both the input field and
the output field.

**Sketch:** out of scope for a pure chat wrapper unless we want to go
there. If we do, the minimum would be: load a tools JSON from a file
(`/tools load <path>`), surface `tool_calls` in the streamer, and let
the user paste back tool results as a `{"role": "tool", ...}`
message. This is a large feature — flag as its own plan if pursued.

### 5. `keep_alive`

Controls how long Ollama keeps the model loaded after a request. Not
exposed. For a 26B model on a laptop, `keep_alive: "5m"` vs the
default matters for responsiveness.

**Sketch:** CLI flag `--keep-alive`, config key, and maybe a `/set
keep_alive <duration>` rolled into the sampling-options work above.

## Name collisions with native Ollama REPL

Not broken — just surprising for anyone muscle-memoried on `ollama
run`. Worth deciding whether to rename or to accept the divergence as
headroom's identity.

- **`/load` and `/save`**: native loads/saves a *model*; headroom
  loads/saves a *conversation*. Most confusing collision. Options:
  rename ours (`/conv save`, `/conv load`) or document clearly.
- **`/show`**: native has `/show info|parameters|system|template|
  modelfile|license` for *model* metadata. Headroom has `/info` which
  shows *wrapper state*. Consider adding `/show` as a thin wrapper
  over `POST /api/show` to expose model-side info.
- **`/set`**: native's umbrella for runtime parameter changes.
  Headroom has no equivalent — see the sampling-options sketch above,
  which should probably adopt this name for parity.

## Behavioral nits

- **Image paths as input** — addressed by the `/media` plan.
- **No cross-session prompt history** — intentional per commit
  `b53adea`. Not a gap, listed here only so we remember we chose this.
- **Ctrl+C at prompt exits the REPL**; native requires `/bye` or
  Ctrl+D. Low-priority ergonomic divergence.
- **`/clear` is all-or-nothing**: no way to drop just the last turn
  (`/undo` or `/pop`) or reset just the system prompt. Common need
  when iterating on prompting.

## Suggested build order (when we pick this up)

1. **System prompt** — smallest, highest daily value, unblocks
   prompt-engineering workflows.
2. **`/set` + sampling options + `keep_alive`** — one coherent
   feature, matches native's mental model.
3. **`/show`** — tiny, lands nicely on top of `/set`.
4. **`/format`** — independent, ship when a use case shows up.
5. **`/undo` / `/pop`** — ergonomic polish.
6. **Tool calling** — only if there's a concrete driving use case;
   otherwise skip.
7. **Rename `/load` `/save` to `/conv load|save`** — do this *with* a
   deprecation-alias period, since existing saved files should still
   be reachable.

## Out of scope

- Multi-model routing / agent orchestration.
- Streaming tool-use loop (tool_call → tool_result → continue).
- Anything that requires leaving the single-file architecture.
