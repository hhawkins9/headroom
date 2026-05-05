# Security fixes: host scheme + terminal escape sanitization

> **Status: planned.** Drafted 2026-04-19 after a security audit pass
> over `headroom.py`. Covers the two findings worth acting on; the
> rest (filename edge cases on Windows, JSON size caps) were noted
> and deferred as not load-bearing for a local single-user CLI.

## Problem

Two issues surfaced in the audit that affect real threat models users
can plausibly walk into:

1. **Config-supplied `host` accepts arbitrary URL schemes.**
   `resolve_host` at `headroom.py:795` only prepends `http://` when
   the value comes from `OLLAMA_HOST`. A `config.json` with
   `"host": "file:///etc/hosts"` flows straight into
   `urllib.request.urlopen`, which happily dispatches `file://`,
   `ftp://`, etc. Requires a hostile config file, but the env-var
   path already proves we meant to normalize — the config path just
   missed it.

2. **Untrusted content is written to the terminal with ANSI escapes
   intact.** Two sources:
   - Streamed assistant output at `headroom.py:490` (thinking) and via
     `streamer.feed(piece)` at `headroom.py:503`. A non-local or
     shared Ollama endpoint can return bytes containing C0/C1 control
     sequences that move the cursor, rewrite prior lines, or inject
     OSC 8 hyperlinks.
   - Loaded conversation messages at `headroom.py:707`. A `/load` of
     a file from another party lets the same escapes land in the
     terminal on the next render — and on every subsequent turn,
     since the messages stay in `state.messages` and are re-sent to
     Ollama (not re-printed, but content is trusted-as-prose
     thereafter).

   Rich's `Markdown`/`Syntax` renderers defend themselves; the raw
   `print(thought, ...)` and `sys.stdout.write(line)` branches in
   `CodeBlockStreamer` do not.

Both are low-to-medium severity in isolation. The fixes are small
and don't interact, so one plan covers both.

## Approach

### Fix 1: normalize and whitelist the `host` scheme in one place

Pull the scheme-normalization logic out of `resolve_host`'s env-var
branch and apply it to every source (CLI, env, config). Reject
anything that isn't `http://` or `https://` after normalization with
a clear error and exit — headroom only talks to Ollama, and Ollama
only speaks HTTP(S). No legitimate user has a reason to configure a
`file://` or `gopher://` host.

Sketch:

```python
def _normalize_host(raw: str) -> str:
    h = raw.strip()
    if not h:
        raise ValueError("host is empty")
    if "://" not in h:
        h = f"http://{h}"
    scheme = h.split("://", 1)[0].lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"unsupported host scheme {scheme!r} (use http or https)")
    return h
```

`resolve_host` becomes a three-line precedence check that calls
`_normalize_host` on whichever value wins. Failures exit with a
stderr message in the same shape as `check_ollama_alive`.

### Fix 2: strip terminal control sequences from untrusted text

Add a small sanitizer that removes C0 control bytes (except `\n` and
`\t`), the `\x1b` escape introducer and everything that follows it up
to a terminator, and C1 controls in the `\x80–\x9f` range. Apply it
at the two ingress points:

- In `stream_chat`, sanitize `thought` and `piece` before they are
  written to stdout or fed to `streamer.feed`. `assistant_content`
  (which gets stored in `state.messages` and re-sent to the model)
  should use the *sanitized* version — keeping history consistent
  with what the user saw, and preventing re-injection on later
  renders if we ever add a replay/print-history command.
- In `do_load`, sanitize each `message["content"]` after the schema
  check, before assigning to `state.messages`.

Rationale for scrubbing rather than escaping: this is prose headed
for a human-readable terminal, and the model has no legitimate need
to emit raw ANSI. Stripping is simpler than quoting and removes the
vector entirely. Markdown/code-fence content is preserved byte-for-
byte aside from the control chars.

Sketch:

```python
_CONTROL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"   # CSI (most ANSI)
    r"|\x1b\][^\x07]*(?:\x07|\x1b\\)"  # OSC (hyperlinks, titles)
    r"|\x1b[@-Z\\-_]"             # other ESC sequences
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"  # C0 minus \t \n \r
    r"|[\x80-\x9f]"               # C1
)

def _strip_controls(s: str) -> str:
    return _CONTROL_RE.sub("", s)
```

The three-alternative ESC handling matters: stripping a bare `\x1b`
while leaving the bracket-and-parameters behind would leak visible
garbage and could still be reassembled into an escape by an adjacent
chunk. Match the whole sequence or nothing.

## Changes

### `headroom.py`

1. **Add `_normalize_host`** near the other helpers in the config
   section (around `headroom.py:780`). Raises `ValueError` on empty
   input or non-http(s) scheme.

2. **Rewrite `resolve_host`** (`headroom.py:795-807`) to pick the
   winning source with existing precedence, then run the result
   through `_normalize_host`. Catch `ValueError` at the call site in
   `main` and exit with a stderr message. Drop the inline
   `http://`-prepending that currently lives only in the env branch.

3. **Add `_strip_controls` + `_CONTROL_RE`** near the top of the file
   alongside the other module-level regexes (there aren't many;
   placing it above `ChatState` is fine).

4. **`stream_chat`** (`headroom.py:417-539`):
   - After `thought = msg.get("thinking", "")`, replace with
     sanitized value before the `print(thought, ...)` at
     `headroom.py:490`.
   - After `piece = msg.get("content", "")`, sanitize before the
     `assistant_content += piece` and `streamer.feed(piece)` calls
     at `headroom.py:502-503`. Using the sanitized `piece` for
     accumulation keeps `state.messages` consistent with what was
     rendered.

5. **`do_load`** (`headroom.py:691-698`): after the role/content
   validation loop, rebuild the list with sanitized content:

   ```python
   messages = [
       {"role": m["role"], "content": _strip_controls(m["content"])}
       for m in messages
   ]
   ```

### No changes needed

- `ChatState`, slash commands other than `/load`, save-file schema —
  untouched. Save files written by headroom itself won't contain
  control chars (we sanitize on ingress from Ollama), so round-
  tripping a conversation created in this version is a no-op.
- `config.example.json`, `README.md` — the host change is a
  tightening of an undocumented accept-anything behavior, not a
  user-facing feature.
- `requirements.txt` — stdlib only.

## Done when

- A `config.json` with `"host": "file:///etc/hosts"` (or any
  non-http(s) scheme) causes headroom to exit at startup with a
  message naming the offending scheme, before any request is issued.
- A bare `"host": "localhost:11434"` in config still works (gets
  `http://` prepended, same as the env-var path does today).
- An Ollama response containing `\x1b[2J\x1b[H` (clear screen + home)
  or an OSC 8 hyperlink renders as plain text with the escape
  sequences gone — no cursor movement, no clickable link injection.
- A `/load` of a saved conversation whose `content` contains `\x1b[...`
  escapes loads cleanly and those escapes are not present in
  `state.messages` afterward.
- `NO_COLOR=1` path unchanged (we strip foreign escapes; our own
  color codes are emitted downstream of the sanitizer).
- Rich Markdown/Syntax rendering of legitimate content is unchanged
  — the regex only touches control bytes, not printable chars.

## Testing

- `python -m pytest tests/ -x -q` — should stay green. Add unit
  coverage for `_normalize_host` (http, https, bare host, file://,
  empty, uppercase scheme) and `_strip_controls` (CSI, OSC,
  bare ESC, C1, preserved `\n`/`\t`, mixed prose).
- Manual smoke:
  - Start with default config — still connects to
    `http://localhost:11434`.
  - Set `"host": "file:///etc/hosts"` in config — headroom exits at
    startup with the scheme-rejection message.
  - Set `OLLAMA_HOST=localhost:11434` (no scheme) — still works.
  - Run `printf '\x1b[2J\x1b[Hhello' | nc -l 11434` style mock (or
    just unit-test the sanitizer path) — rendered output is literal
    `hello`, no screen clear.
  - `/save` a conversation, hand-edit the JSON to inject
    `\u001b[31mRED` into a `content` field, `/load` it — loads with
    the escape gone.

## Rollback

Two independent changes, each a single commit. Revert either in
isolation if it regresses:

- Host normalization — revert restores the env-only prepend and
  accepts any scheme again.
- Control-char stripping — revert restores raw stdout/streamer
  writes. Save files written under the sanitized build remain
  compatible (they contain a strict subset of what the old code
  would write).

## Alternatives considered (rejected)

- **Escape rather than strip control chars.** Replacing `\x1b` with
  `^[` preserves the bytes for debugging but clutters legitimate
  output and doesn't actually help the user — nobody wants to read
  raw escape sequences. Strip is simpler and safer.
- **Only sanitize the non-Rich branches.** Rich does defend itself,
  but `render_markdown=False` is a supported mode and the thinking
  stream at `headroom.py:490` is always raw `print`. Partial coverage
  invites re-introduction on the next refactor. Sanitize at ingress,
  once.
- **Validate host with `urllib.parse.urlsplit` and inspect `.scheme`.**
  Works, but the split-and-lowercase version is three lines and
  avoids edge cases around `urlsplit` accepting things like
  `"localhost:11434"` as `scheme="localhost"`. The explicit form is
  clearer.
- **Address filename-validation and JSON size findings here too.**
  Deferred. The filename check is POSIX-correct today and the
  project has no Windows story; the JSON size cap is a
  denial-of-self, not a security boundary. Revisit if either
  becomes relevant.

## Files that may need edits

- `headroom.py` — the two helpers, `resolve_host`, `stream_chat`,
  `do_load`.
- `tests/` — new cases for `_normalize_host` and `_strip_controls`.
