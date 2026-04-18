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

No `/load` command in v1. Saved files are archives — readable with `jq`,
editable in any text editor, future-proofed with a `version` field.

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

## Token counting

Ollama's upstream API doesn't expose a tokenizer endpoint (PR #12030 is still
open as of this writing). So context usage is tracked by accumulating
`prompt_eval_count + eval_count` from each turn's final response chunk. This
is authoritative — it's what the server actually tokenized — but it only
updates after a completed response. If you `Ctrl+C` mid-stream, the counter
skips that turn and self-corrects on the next one.

## Design non-goals (for v1)

- Mid-conversation model switching
- `/load` / conversation resumption
- Auto-summarization / context compaction
- System prompt management
- readline history (up-arrow recall)
- Multi-conversation / branching
- Any UI beyond plain terminal output

All deferred on purpose. Ship small, use it for a week, then decide what's
actually worth adding.
