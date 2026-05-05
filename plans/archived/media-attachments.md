# `/media` — file attachments (images + text)

> **Status: planned.** Adds a `/media <path>` command that stages
> files to send with the next message. Handles images (base64 into
> Ollama's `images` field) and text files (inlined as fenced blocks).
> Drafted 2026-04-19.

## Why

Native `ollama run` lets the user type a file path inline and it gets
attached to the message. Headroom currently breaks this twice over:

1. Any line starting with `/` is treated as a slash command
   (`headroom.py:865`), so an absolute path like
   `/Users/hhawk/Documents/wrapper.png` is parsed as an unknown
   command and rejected before reaching `stream_chat`.
2. Even if the path got through, `stream_chat` streams the raw text
   to `/api/chat` with no file-handling path — no base64 encoding,
   no `images` field, no file-contents inlining.

We considered (and rejected) adding a bare-path auto-detection
fallback. An explicit command is more discoverable, unambiguous, and
avoids path-detection heuristics. If the ergonomics ever feel clunky,
adding an auto-detect shortcut on top is a small additive change;
going the other direction would be harder.

## User-facing behavior

### Staging model

`/media <path>` adds the file to a staged list. The file is not sent
until the user's next non-slash message, at which point all staged
attachments are merged into that message and the staging list clears.

This means the prompt and attachment naturally land in the same turn:

```
> /media ~/Documents/wrapper.png
📎 staged wrapper.png (image, 1 of 1)
📎 1 > what's in this screenshot?
```

### Prompt indicator

**The prompt itself is the UI for staging state.** When nothing is
staged, the prompt is `> ` as today. When attachments are pending, it
becomes:

```
📎 N > 
```

(or `[N staged] > ` under `NO_COLOR` / if emoji feels wrong). The
user can never forget they have something queued — the indicator is
always in their face.

### File-type detection

Try to decode the file as UTF-8.

- **Decodes** → it's a **text file**. Inline its contents in the
  outgoing message as a fenced block with the filename as a header.
- **Doesn't decode** and extension matches
  `.png|.jpg|.jpeg|.webp|.gif` → it's an **image**. Base64-encode and
  attach to the message's `images` field.
- **Neither** → reject with a clear error, don't stage.

This rule means `.md`, `.py`, `.json`, `.yaml`, `.toml`, extensionless
configs, etc. all Just Work as text without maintaining a whitelist.

### Non-vision models

Don't check. Just send. If the model can't see images, Ollama or the
model will say so in its response. Keeps the code simpler and
avoids an extra `/api/show` round-trip.

### Subcommands

- `/media <path>` — stage a file. Prints a confirmation line with
  kind, filename, and size.
- `/media` (bare) — list staged attachments with indices.
- `/media clear` — drop all staged attachments.
- `/media drop <n>` — drop one by index.

### Interactions with other commands

- `/clear` (reset conversation) **also clears** staged attachments.
  Consistent with "reset everything."
- Sending a message (any non-slash, non-empty line) sends staged
  attachments with it, then clears the list.
- Hitting Ctrl+C at the prompt with things staged: treat like Ctrl+C
  always does (exit REPL). Staging is in-memory; exiting drops it.
- `/save` does **not** persist staged attachments — they're transient
  by design. If the user wants them in the conversation, they should
  send the message first.

### Size guard

Warn if a single file is >10MB, confirm to proceed. Hard-reject at
50MB. Mostly a footgun guard for accidentally attaching a video or a
huge log file.

### Path handling

- Expand `~` and env vars.
- Accept relative paths (resolved against CWD).
- If the path doesn't exist, print an error and don't stage.
- Tab-completion on paths is **nice-to-have, not required** for v1.
  Would require extending `_SlashCompleter` to delegate to
  `PathCompleter` when the buffer is `/media ...`. Defer.

## Implementation sketch

### Data model

Add to `ChatState`:

```python
pending_attachments: list[dict] = field(default_factory=list)
# Each entry: {"kind": "image"|"text", "path": str, "filename": str,
#              "data": str}  # base64 for image, utf-8 content for text
```

Reset in `ChatState.reset()` alongside messages.

### Slash dispatch

In `repl()`, before the current slash branch handles `/media`, two
tweaks are needed:

1. Add `/media` to `SLASH_COMMANDS` so completion surfaces it.
2. Add a branch: `elif cmd == "/media": do_media(state, arg)`.

No changes needed to the "line starts with `/`" gate — `/media ...`
legitimately *is* a slash command. The existing bug (absolute paths
being parsed as commands) is then a non-issue in the workflow we're
designing, because the user's mental model shifts to "use `/media`."

### `do_media`

```
def do_media(state, raw_arg):
    arg = raw_arg.strip()
    if not arg:          # list
    elif arg == "clear": # drop all
    elif arg.startswith("drop "): # drop by index
    else:                # stage the file at `arg`
```

Staging logic:

1. Expand `~`/env vars, resolve absolute path.
2. Stat the file. Reject if missing. Warn/reject on size.
3. Try `open(path, "rb").read().decode("utf-8")`:
   - success → `kind="text"`, `data=decoded`
   - `UnicodeDecodeError` → check extension:
     - image extension → `kind="image"`,
       `data=base64.b64encode(raw).decode("ascii")`
     - else → reject
4. Append to `state.pending_attachments`, print confirmation.

### Dynamic prompt

`PromptSession` accepts a callable for the message. Change
`session.prompt(ANSI(f"{BOLD}>{RESET} "))` to a lambda that checks
`state.pending_attachments` and returns either the plain prompt or
the staged-count variant. Since `repl` already has `state` in scope,
this is a one-line change.

### Sending: `stream_chat` changes

Before building the payload, materialize the staged attachments into
the user message:

- Split attachments into `images` (base64 strings) and `texts`.
- Construct the final user-message `content`:
  - If `texts`: prepend each as a fenced block headed by its
    filename, then the user's typed text. Example:
    ````
    attached: notes.md
    ```markdown
    <file contents>
    ```

    attached: config.yaml
    ```yaml
    <file contents>
    ```

    <user's actual prompt>
    ````
  - If empty prompt, still send with just the attachment blocks.
- Construct the message dict:
  ```python
  msg = {"role": "user", "content": content}
  if images:
      msg["images"] = images
  state.messages.append(msg)
  ```
- Clear `state.pending_attachments` immediately after the user
  message is appended (before the HTTP call), so a failed request
  doesn't leave orphaned staging state.

### Help text

Add to `print_help()`:

```
/media <path>         stage a file (image or text) for the next message
/media                list staged attachments
/media clear          drop all staged attachments
/media drop <n>       drop a single staged attachment
```

## Testing

Manual tests for v1:

- Stage an image, send with a prompt, confirm vision model sees it.
- Stage a `.md` file, send, confirm contents appear in the turn.
- Stage two files, confirm both land in one message, staging clears.
- `/media` bare with 0 / 1 / 3 staged.
- `/media drop 2` on a list of 3.
- `/media clear`.
- `/clear` with staged attachments — confirm staging also clears.
- Non-existent path — error, no staging.
- Oversized file — warning path.
- Binary non-image file (e.g. a `.zip`) — reject.
- NO_COLOR set — prompt indicator degrades to plain text.

Automated tests (in `tests/`): unit-test `do_media` staging
behavior with a `ChatState` fixture — path resolution, UTF-8
sniffing, list/drop/clear, size limits. No need to mock Ollama for
staging-layer tests.

## Out of scope

- Tab-completion on paths (nice, deferred).
- Bare-path auto-detection (explicitly rejected).
- URL fetching (`/media https://...`) — could be a later addition.
- PDF / docx / other doc conversion — separate feature if wanted.
- Per-attachment captions or alt text.
- Persisting staged state across `/save`/`/load`.

## Open questions

None blocking. Staging UX, filetype sniffing, and send-and-clear
semantics are all decided. Ship when ready.
