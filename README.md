# headroom

A minimal Python wrapper around Ollama's `/api/chat` endpoint. Adds cumulative
context telemetry and a few quality-of-life commands, while keeping the
native-CLI feel.

Single file, with `rich` and `prompt_toolkit` for terminal UI.

> **Why `headroom` and not `chat`?** macOS ships a `/usr/sbin/chat` binary (a
> legacy PPP dial-up utility). Naming the command `chat` would shadow it.
> `headroom` is the project name and the binary name.

## File locations

This is worth reading once so you don't forget where things live.

**Code (this repo)**: wherever you cloned it (the examples below use
`~/projects/headroom/` — pick anything)
- `headroom.py` — the script
- `config.example.json` — template to copy
- `requirements.txt` — `rich` and `prompt_toolkit`
- `README.md` — this file

**User data (never in git)**: `~/.config/headroom/`
- `config.json` — your actual config (optional; defaults work fine without it)
- `conversations/` — `/save` output lands here as JSON files
- `history` — prompt history for cross-session up-arrow recall (written automatically)

The code and user data are kept separate on purpose. You can blow away
`~/projects/headroom/` and re-clone without losing any saved conversations.

## Install

Requires Python 3.10+ and Ollama 0.21+.

```bash
git clone <this repo> ~/projects/headroom
cd ~/projects/headroom
pip install -r requirements.txt
chmod +x headroom.py

# Put it on your PATH (adjust target dir to taste):
ln -s "$PWD/headroom.py" ~/bin/headroom   # or /usr/local/bin, ~/.local/bin, etc.

# Optional: create a config
mkdir -p ~/.config/headroom
cp config.example.json ~/.config/headroom/config.json
```

Ollama must be running (`ollama serve`, or via the desktop app).

### Running tests

```bash
python -m pytest tests/ -x -q
```

## Usage

```bash
headroom                       # launch with the configured default model
headroom llama3.2:3b            # launch with a specific model
headroom --host http://box:11434   # point at a different Ollama host
headroom --think true          # force thinking on (or false to disable)
headroom --help
```

### REPL commands

| Command                   | What it does                                               |
|---------------------------|------------------------------------------------------------|
| `/save <filename>`, `/sv` | Save conversation to `~/.config/headroom/conversations/`   |
| `/load [filename]`, `/ld` | Load a saved conversation (no arg lists available files)   |
| `/copy <n>`, `/cp`        | Copy code block N from the most recent reply to clipboard  |
| `/clear`                  | Wipe conversation history and token counter                |
| `/clear-screen`, `/cls`   | Clear the terminal screen                                  |
| `/think [on\|off\|auto]`  | Toggle model thinking mid-session                          |
| `/model [name]`, `/m`     | Show current model, or switch to `name` mid-conversation   |
| `/models`                 | List locally available Ollama models                       |
| `/info`                   | Show model, host, context window, current usage, think state |
| `/help`, `/h`             | Show command list                                          |
| `/exit`, `/bye`           | Exit                                                       |
| `Ctrl+C`                  | Cancel in-flight response (at prompt: exit)                |
| `Ctrl+D`                  | Exit                                                       |

### Markdown rendering

Assistant prose is rendered as Markdown while streaming — bold, italic,
headings, bullet lists, inline code — using Rich's `Live` display. Text
appears in formatted chunks at ~12 Hz rather than token-by-token.

Code blocks are unaffected: they still render as syntax-highlighted panels
with `/copy N` titles. Thinking output is also unaffected.

Set `"render_markdown": false` in `config.json` to revert to plain
token-by-token streaming.

### Code blocks

Each code block is rendered in a syntax-highlighted panel. The panel title
shows the block number and language (e.g. `[1] python · /copy 1`), so the
copy command is visible right where you need it.

### Prompt indicator

A dim line below the `> ` input shows the active model and current
context usage (e.g. `llama3.2:3b · 31%`). Updates live as you switch
models with `/model` or fill the context window.

### Command history and slash completion

Up-arrow recalls entries from previous sessions. History is persisted to
`~/.config/headroom/history` automatically — no configuration needed.

Slash commands have Tab completion. Type `/` and press Tab to see all
commands; type a prefix (e.g. `/co`) and Tab to complete it. Tab has no
effect on ordinary prose input.

> **Note:** every submitted line is written to the history file, including
> message content. This is fine for a local Ollama setup but worth knowing
> if you ever point headroom at a remote host.

### Multiline input

Input uses `prompt_toolkit`, so paste-in multi-line blocks work naturally.
To compose a multi-line message by hand, start and end it with a triple-quote
(`"""`) — everything between is sent as one message.

### Status line

After every response you get a context usage indicator with a progress bar
and generation speed:

```
████░░░░ 31%  ·  12,345 / 40,000 tokens  ·  42 tok/s
```

Dim until 70%, yellow at 70–90%, red above 90%. The `tok/s` segment is
omitted on the first turn after `/clear` or `/load`, when no measurement
exists yet.

Each assistant turn is prefixed with a dim model-name gutter (e.g.
`llama3.2:3b ▍`) so it's obvious which model produced which reply.
Color output honors `NO_COLOR=1` — set it in the environment for plain
output in pipes or minimal terminals.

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
  "model": "llama3.2:3b",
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
  "default_model": "llama3.2:3b",
  "host": "http://localhost:11434",
  "render_markdown": true
}
```

**Precedence** (highest wins):
1. CLI arg (`headroom <model>`, `--host`, `--think`)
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

Local files headroom writes: `/save` output in `~/.config/headroom/conversations/`,
and every submitted prompt line in `~/.config/headroom/history` (for cross-session
up-arrow recall). No other data is persisted.

## Token counting

Ollama's upstream API doesn't expose a tokenizer endpoint ([ollama/ollama#12030](https://github.com/ollama/ollama/pull/12030)
is still open as of this writing). So context usage is read directly from each turn's
final chunk: `context_tokens = prompt_eval_count + eval_count`. That's the
server's own count of the prompt it just processed plus the response it
generated — authoritative, and correct even after `/load` or cache misses
(it's a *reading* each turn, not a running sum).

If you `Ctrl+C` mid-stream, no authoritative count arrives, so the counter
holds its prior value and self-corrects on the next completed turn.

## Design non-goals (for v1)

- Auto-summarization / context compaction
- System prompt management
- Multi-conversation / branching
- Any UI beyond plain terminal output

All deferred on purpose. Ship small, use it for a week, then decide what's
actually worth adding.

## License

MIT — see [LICENSE](LICENSE).
