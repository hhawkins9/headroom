# headroom

A terminal chat front-end for **Gemma 4 on Ollama**. Built around a single
local model family — the default is `gemma4:26b`, and custom variants built
from a Gemma 4 Modelfile (different system prompts, `num_ctx`, sampling
defaults, etc.) are first-class. Adds cumulative context telemetry and a few
quality-of-life commands on top of Ollama's `/api/chat`.

Single Python file, with `rich` and `prompt_toolkit` for terminal UI.

Other Ollama models will still run — nothing in the code is Gemma-specific —
but the defaults, examples, and the workflow this README describes all assume
Gemma 4 and Gemma 4 Modelfile variants.

> **Why `headroom` and not `chat`?** macOS ships a `/usr/sbin/chat` binary (a
> legacy PPP dial-up utility). Naming the command `chat` would shadow it.
> `headroom` is the project name and the binary name. The *headroom* itself
> is the unused portion of Gemma 4's context window — the status line tells
> you how much you have left before the next turn pushes you over.

## File locations

Worth reading once — headroom splits code and user data across two locations.

**Code (this repo)**: wherever you cloned it
- `headroom.py` — the script
- `config.example.json` — template to copy
- `requirements.txt` — `rich` and `prompt_toolkit`
- `README.md` — this file

**User data (never in git)**: `~/.config/headroom/`
- `config.json` — your actual config (optional; defaults work fine without it)
- `conversations/` — `/save` output lands here as JSON files

The code and user data are kept separate on purpose. You can blow away
the cloned repo and re-clone without losing any saved conversations.

## Install

Requires Python 3.10+, Ollama 0.21+, and a local Gemma 4 model.

```bash
git clone <this repo> headroom
cd headroom
pip install -r requirements.txt
chmod +x headroom.py

# Put it on your PATH (adjust target dir to taste):
ln -s "$PWD/headroom.py" ~/bin/headroom   # or /usr/local/bin, ~/.local/bin, etc.

# Pull the default Gemma 4 model (or any size that fits your machine):
ollama pull gemma4:26b

# Optional: create a config
mkdir -p ~/.config/headroom
cp config.example.json ~/.config/headroom/config.json
```

Ollama must be running (`ollama serve`, or via the desktop app).

### Gemma 4 Modelfile variants

The point of this tool is to live with a small collection of Gemma 4 variants
tuned for different jobs — a terse one, a long-context one, one with a
domain-specific system prompt, etc. Build them with a Modelfile:

```
# Modelfile.terse
FROM gemma4:26b
SYSTEM "Answer in as few words as possible. No preamble, no caveats."
PARAMETER num_ctx 16384
PARAMETER temperature 0.3
```

```bash
ollama create gemma4-terse -f Modelfile.terse
headroom gemma4-terse
```

Switch between variants mid-session with `/model <name>`; `/models` lists
everything Ollama has locally. headroom queries `/api/show` on each switch
to pick up the variant's declared `num_ctx`, so the status line and
headroom meter track the right window automatically. Conversation history
carries over across the switch — useful for handoff workflows (draft on a
small model, polish on a larger one). The switch notice reports how many
messages and tokens are being carried; run `/clear` first if you want a
fresh start on the new model.

### Running tests

```bash
python -m pytest tests/ -x -q
```

## Usage

```bash
headroom                           # launch with the configured default (gemma4:26b)
headroom gemma4-terse              # launch with a specific Gemma 4 variant
headroom --host http://remote-host:11434   # point at a different Ollama host
headroom --think true              # force thinking on (or false to disable)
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
| `/model [name]`, `/m`     | Show current variant, or switch to `name` mid-conversation |
| `/models`                 | List locally available Ollama models (Gemma 4 and others)  |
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

A dim line below the `> ` input shows the active variant and current
context usage (e.g. `gemma4-terse · 31%`). Updates live as you switch
variants with `/model` or fill the context window.

### Command history and slash completion

Up-arrow recalls previous inputs within the current session. History is
in-memory only — nothing is written to disk.

Slash commands have Tab completion. Type `/` and press Tab to see all
commands; type a prefix (e.g. `/co`) and Tab to complete it. Tab has no
effect on ordinary prose input.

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
`gemma4:26b ────────────────`) so it's obvious which Gemma 4 variant
produced which reply — useful when you `/model`-swap mid-conversation.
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
and warns if the file was saved with a different variant than the current
session (tokenization and context sizes may differ between Gemma 4 Modelfile
variants, so the warning is worth heeding). The token counter resets to 0 and
self-corrects on the next live response (Ollama's `prompt_eval_count` reports
the true context size).

Bare `/load` lists the files in `~/.config/headroom/conversations/`.

## Configuration

`~/.config/headroom/config.json` is optional. Recognized keys:

```json
{
  "default_model": "gemma4:26b",
  "host": "http://localhost:11434",
  "render_markdown": true
}
```

Set `default_model` to whichever Gemma 4 variant you reach for most — the
base `gemma4:26b`, or a custom Modelfile build like `gemma4-terse`.

**Precedence** (highest wins):
1. CLI arg (`headroom <model>`, `--host`, `--think`)
2. Environment variable (`OLLAMA_HOST`)
3. Config file
4. Built-in defaults

### Per-model config

headroom ships with per-model request defaults for `options` and `think`.
These live in `MODEL_CONFIG` near the top of `headroom.py` and are applied
automatically whenever a model is active — including custom Modelfile
variants built `FROM` a known base.

**Resolution order** for each `/model` switch (and at startup):

1. Exact match on the model name in `MODEL_CONFIG`.
2. Parent model from `/api/show` (`details.parent_model`, i.e. the `FROM`
   line in the Modelfile) — so `gemma4-terse` built `FROM gemma4:26b`
   inherits `gemma4:26b`'s config automatically.
3. `DEFAULT_MODEL_CONFIG` — empty options, `think` deferred to Ollama.

Explicit caller overrides always win: `--think` / `/think on|off` take
precedence over whatever the model config says.

**Current entries:**

| Model | `flash_attention` | `think` | Why |
|-------|------------------|---------|-----|
| `gemma4:26b` | `true` | `true` | MoE; FA + thinking works well |
| `gemma4:31b` | `false` | `false` | FA hangs at agentic prompt sizes ([ollama#15350](https://github.com/ollama/ollama/issues/15350), [#15368](https://github.com/ollama/ollama/issues/15368)); `think` off because ~15 tok/s without FA makes the thinking-token tax unacceptable |

The Ollama server runs with `OLLAMA_FLASH_ATTENTION=1` globally.
`flash_attention: false` in the per-request `options` overrides the
server default — this is entirely client-side and doesn't require
restarting `ollama serve`.

**To add a model:** add an entry to `MODEL_CONFIG` in `headroom.py`:

```python
"my-model:latest": {
    "options": {"flash_attention": False},
    "think": False,
},
```

Both keys are optional — omit `options` to inherit server defaults, or
omit `think` (or set it to `None`) to let Ollama decide. Restart headroom
after editing; there is no runtime `/config` command.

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

Local files headroom writes: `/save` output in `~/.config/headroom/conversations/`.
Nothing else is persisted — prompt history is in-memory only and dies with the
session.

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
- In-app system prompt management (use a Gemma 4 Modelfile + `SYSTEM` line)
- Multi-conversation / branching
- Any UI beyond plain terminal output
- Multi-provider support (OpenAI, Anthropic, etc.) — this is an Ollama /
  Gemma 4 tool on purpose

All deferred on purpose — the goal is a small, focused tool.

## License

MIT — see [LICENSE](LICENSE).
