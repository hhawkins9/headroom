# headroom

A minimal Python wrapper around Ollama's `/api/chat` endpoint. Adds cumulative
context telemetry and a few quality-of-life commands, while keeping the
native-CLI feel.

Single file, stdlib only, no dependencies.

> **Why `headroom` and not `chat`?** macOS ships a `/usr/sbin/chat` binary (a
> legacy PPP dial-up utility). Naming the command `chat` would shadow it.
> `headroom` is the project name and the binary name.

## File locations

This is worth reading once so you don't forget where things live.

**Code (this repo)**: `~/projects/headroom/`
- `headroom.py` — the script
- `config.example.json` — template to copy
- `README.md` — this file

**User data (never in git)**: `~/.config/headroom/`
- `config.json` — your actual config (optional; defaults work fine without it)
- `conversations/` — `/save` output lands here as JSON files

The code and user data are kept separate on purpose. You can blow away
`~/projects/headroom/` and re-clone without losing any saved conversations.

## Install

```bash
git clone <this repo> ~/projects/headroom
chmod +x ~/projects/headroom/headroom.py
ln -s ~/projects/headroom/headroom.py ~/bin/headroom

# Optional: create a config
mkdir -p ~/.config/headroom
cp ~/projects/headroom/config.example.json ~/.config/headroom/config.json
```

Ollama must be running (`ollama serve`, or via the desktop app).

## Usage

```bash
headroom                       # launch with the configured default model
headroom gemma4:26b            # launch with a specific model
headroom --host http://box:11434   # point at a different Ollama host
headroom --help
```

### REPL commands

| Command            | What it does                                          |
|--------------------|-------------------------------------------------------|
| `/save <filename>` | Save conversation to `~/.config/headroom/conversations/`  |
| `/load [filename]` | Load a saved conversation (no arg lists available files) |
| `/clear`           | Wipe conversation history and token counter          |
| `/info`            | Show model, host, context window, current usage       |
| `/help`            | Show command list                                     |
| `Ctrl+L`           | Clear screen (shell builtin, not a `/command`)        |
| `Ctrl+C`           | Cancel in-flight response (at prompt: exit)           |
| `Ctrl+D`           | Exit                                                  |

### Status line

After every response you get a context usage indicator:

```
[ctx 4,218/32,768 · 13%]
```

Dim until 70%, yellow at 70–90%, red above 90%.

### Save filenames

`/save` takes the filename literally. No normalization, no cleverness.

```
/save tuesday-debug
```

...saves to `~/.config/headroom/conversations/tuesday-debug.json`. The `.json`
extension is appended if you forget it. Path separators (`/`, `\`) and leading
dots are rejected.

### Save file format

```json
{
  "version": 1,
  "model": "gemma4:26b",
  "created_at": "2026-04-18T14:32:00Z",
  "title": "tuesday-debug",
  "messages": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ]
}
```

Saved files are also readable with `jq` and editable in any text editor —
the `version` field guards against schema drift.

### Loading a saved conversation

```
/load tuesday-debug
```

`/load` refuses to run if the current conversation is non-empty — run `/clear`
first. It validates the schema version and message shape before touching state,
and warns if the file was saved with a different model than the current session.
The token counter resets to 0 and self-corrects on the next live response
(Ollama's `prompt_eval_count` reports the true context size).

Bare `/load` lists the files in `~/.config/headroom/conversations/`.

## Configuration

`~/.config/headroom/config.json` is optional. Recognized keys:

```json
{
  "default_model": "gemma4:26b",
  "host": "http://localhost:11434"
}
```

**Precedence** (highest wins):
1. CLI arg (`chat <model>`, `--host`)
2. Environment variable (`OLLAMA_HOST`)
3. Config file
4. Built-in defaults

## Privacy

headroom makes network requests to exactly one destination: the Ollama host
configured above. Three endpoints are called — `/api/version` (liveness
check), `/api/show` (model metadata), and `/api/chat` (your messages). No
telemetry, analytics, error reporting, or update checks are transmitted.

With default settings (`http://localhost:11434`), chat content never leaves
your machine. It travels over loopback to the local Ollama process and back.

**If you override the host** — via `--host`, `OLLAMA_HOST`, or the `host` key
in `config.json` — your messages are sent to whatever machine that URL points
at. Double-check before pointing at a remote or cloud Ollama instance.

The only local file headroom writes is `/save` output, which lands in
`~/.config/headroom/conversations/`. Nothing else is persisted.

## Token counting

Ollama's upstream API doesn't expose a tokenizer endpoint (PR #12030 is still
open as of this writing). So context usage is read directly from each turn's
final chunk: `context_tokens = prompt_eval_count + eval_count`. That's the
server's own count of the prompt it just processed plus the response it
generated — authoritative, and correct even after `/load` or cache misses
(it's a *reading* each turn, not a running sum).

If you `Ctrl+C` mid-stream, no authoritative count arrives, so the counter
holds its prior value and self-corrects on the next completed turn.

## Design non-goals (for v1)

- Mid-conversation model switching
- Auto-summarization / context compaction
- System prompt management
- readline history (up-arrow recall)
- Multi-conversation / branching
- Any UI beyond plain terminal output

All deferred on purpose. Ship small, use it for a week, then decide what's
actually worth adding.
