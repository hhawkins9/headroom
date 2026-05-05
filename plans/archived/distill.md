# Distill: cross-session memory via /distill + memory.md

> **Status: possible, not committed.** Drafted 2026-04-19 after a
> planning conversation. Recorded so the argument isn't lost, not
> because we've decided to build it. The accuracy/attention-dilution
> concerns in *Why we might not ship this* are real and unresolved;
> reread that section before promoting this plan. If promoted, this
> lands after the roadmap's step 5 (module split), not before.

## What this is (and isn't)

A manual, human-in-the-loop cross-session memory feature. The user
runs `/distill`, the model drafts a short note about what mattered
from the current session, the user edits the draft in their editor,
and the edited text gets appended to a single `memory.md` file that's
prepended to the system prompt of future sessions.

It is deliberately not:

- Automatic. No token-threshold trigger, no background synthesis.
- Structured. No JSON schema, no domain categories, no tags.
- Recursive. `memory.md` does not get re-distilled into itself.
- A knowledge base. No retrieval, no search, no indexing.

The whole feature is: one slash command, one editor handoff, one
plain-text file, one prepend at startup.

## Why this exists

Gemma 4 Modelfile `SYSTEM` lines handle *stable* identity (tone,
defaults, domain). They don't handle *evolving* facts the user has
told the model across sessions — ongoing projects, decisions already
made, preferences expressed last Tuesday. Today the only option is
to rebuild a Modelfile or re-explain context at the start of every
session. `/distill` gives the user a lightweight way to carry
session-specific memory forward without rebuilding anything.

The premise is that the user, not the model, curates what's worth
remembering. The model drafts, the user edits, the user prunes. If
the user stops editing and rubber-stamps drafts, the feature is
working against them and the right answer is `rm memory.md`.

## UX

### The `/distill` command

Runs at any point in a session. Sends the current conversation back
to the model with a fixed synthesis prompt (draft below), streams the
model's draft to the terminal like a normal reply so the user can
`Ctrl+C` if it's going off.

After the stream completes, the draft is written to a tempfile
(`mkstemp`, `.md` suffix), the REPL suspends, and the user's editor
launches on that tempfile. On editor exit:

- File empty → cancel, print `distill: discarded`.
- Editor exited non-zero → same as empty.
- File non-empty → append to `~/.config/headroom/memory.md` under a
  dated H2 header (`## 2026-04-19`), delete tempfile, print
  `distill: appended to memory.md (+N tokens)`.

Two `/distill` calls on the same day produce two sibling sections
under the same date. Don't merge — let the file grow, trust the
user to prune.

### The synthesis prompt

Fixed string, no configuration:

> Write a short note to your future self about what matters from
> this conversation: facts about the user, ongoing projects,
> decisions made, preferences expressed. Skip summary of what we
> talked about. One screen max. Plain Markdown.

The "one screen max" anchor matters. Without it Gemma defaults to
exhaustive recap, which is the opposite of distillation. Keep the
prompt literal and short; don't let it grow into a framework.

### Editor resolution

Precedence (highest wins):

1. `$VISUAL`
2. `$EDITOR`
3. `editor` key in `~/.config/headroom/config.json`
4. Nothing → first-use prompt

First-use prompt (only fires if nothing in the chain above is set,
and only once — the answer gets written to `config.json`):

```
/distill needs an editor. What do you use?
Examples: "code --wait", "subl -w", "nano", "hx"
editor>
```

If the user types a known GUI editor name without `--wait`/`-w`
(detect `code`, `cursor`, `subl`, `mate`, `atom`), print a one-line
warning:

> "code" without --wait will return immediately. Try "code --wait".

Don't auto-inject the flag — detecting editors by name is a whack-a-
mole we don't want to own. Advise, then respect the user's choice.

No `vi` fallback. If the chain resolves to nothing and the user
dismisses the prompt, `/distill` aborts with a message pointing at
`/editor` to set one.

### The `/editor` command

- `/editor` → prints current value and source (e.g.
  `"code --wait" (from config.json)` or `"vim" (from $EDITOR)`).
- `/editor <cmd>` → writes to `config.json`.
- `/editor clear` → removes the config key; env vars take over.

Low priority relative to `/distill` itself. Ship `/distill` with the
first-use prompt; `/editor` is the follow-up for "I switched from
Sublime to Cursor."

### The `/memory` command

- `/memory` → cats `memory.md` to the console (Rich-rendered if
  markdown rendering is on).
- `/memory clear` → prompts for confirmation, then deletes the file.

Not `/edit` — we're not shelling out to the user's editor for
arbitrary viewing. If they want to hand-edit, they open the file
directly. `/memory` is the in-REPL surface for the two common cases:
*what's in there?* and *burn it down.*

## System prompt integration

### Where it goes

`memory.md` contents are **prepended** to whatever system content
the Modelfile variant declared. Order in the final prompt:

1. `memory.md` contents, under a header line like
   `# Prior sessions (user-curated notes)`.
2. Modelfile `SYSTEM` text (if any — headroom doesn't control this,
   Ollama reads it from the variant).
3. Conversation messages.

Rationale: the Modelfile `SYSTEM` is the *tuned* instruction set for
the variant. It should win on recency — i.e. sit closest to the
conversation. `memory.md` is supplementary context, not instruction.
Prepending also means a `gemma4-terse` variant's "answer tersely"
directive isn't pushed away from the query by a verbose memory file.

### How it gets there

headroom already assembles the `messages[]` array for `/api/chat`.
The prepend happens at that assembly point: if `memory.md` exists
and is non-empty, inject a leading `system` message with its
contents *before* any Modelfile SYSTEM (which Ollama applies
automatically from the variant definition).

One subtlety: Ollama's `/api/chat` accepts multiple `system`
messages and the variant's own SYSTEM comes from the model
definition. Behaviour when a client-supplied `system` message
coexists with a Modelfile `SYSTEM` should be verified against
current Ollama behavior before building — the expected result is
concatenation with the Modelfile text later, but that's an
assumption worth confirming.

### Showing the cost

The prepend has a real context cost. Two surfacing points:

- At startup, if `memory.md` exists: one dim line under the banner
  showing `memory.md: N tokens (X% of context)`. Silent if the file
  doesn't exist.
- `/info` grows a line: `memory.md: N tokens` when the file exists.

Token estimation can be cheap (chars/4) for the startup line; the
authoritative count comes from `prompt_eval_count` on the first
turn, same as the existing headroom meter.

### Soft size guard

If `memory.md` exceeds 10% of the current variant's `num_ctx` at
startup, bump the banner line to yellow and add a nudge:

> memory.md is 4,200 tokens (10% of context). Consider pruning.

No hard cap. The user owns the file.

## Why we might not ship this

This is the section to reread before promoting the plan. These
concerns didn't go away, they were just deemed manageable enough to
write down.

**Attention dilution is real.** Prepending a few thousand tokens to
the system prompt means the Modelfile's carefully-tuned instructions
carry less weight in the attention mix. A `gemma4-terse` variant
with a 200-token SYSTEM becomes 200 / (200 + 4000) = ~5% of the
prefix instead of 100%. Behavior drift is subtle and hard to
attribute.

**Lost-in-the-middle.** Transformer attention is empirically weakest
in the middle of long contexts. Older entries in `memory.md` — the
ones furthest from the current query — are attended to worst. The
file decays by *position*, not by time, which inverts user
expectations about what "recent" notes mean.

**Recursive drift, even with edits.** If the user rubber-stamps
drafts, the model ends up conditioned on its own prior
characterizations of the user. Edit-in-the-loop is a mitigation, not
a fix. A month of lazy `:wq` and the feature is working against the
user, silently.

**Scope creep against a v1 non-goal.** `README.md:277` lists "auto-
summarization / context compaction" as a deliberate non-goal. This
is compaction with a personality. Shipping it reverses a stated
design decision; the reversal should be explicit, not hidden inside
a feature.

**Cost-benefit is unclear for a single-user REPL.** Modelfile
`SYSTEM` lines + `/save`/`/load` cover most "persistent context"
needs for this tool's actual use. The cases where they don't —
ongoing project state that evolves faster than Modelfile rebuilds —
are real but narrow. Hard to tell from here whether the feature
earns its complexity until we live without it for longer.

If any of these tip from "manageable" to "dealbreaker" in use, the
plan should be shelved rather than trimmed.

## Changes (sketch)

Line numbers are approximate and must be verified at implementation
time; this plan was drafted at a high level without a line-by-line
read of the current `headroom.py`.

### `headroom.py`

1. **Slash command dispatch** — add `/distill`, `/memory`,
   `/editor` entries. Dispatch matches the existing pattern.
2. **`do_distill`** — new function. Constructs the synthesis
   request, streams the draft (reusing `stream_chat` or a variant),
   writes tempfile, suspends prompt_toolkit, runs editor subprocess,
   reads back, appends to `memory.md` with dated header.
3. **`do_memory`** / **`do_memory_clear`** — new. Simple cat + rm.
4. **`do_editor`** — new. Reads/writes the `editor` key in
   `config.json`. Shares config I/O with existing config handling.
5. **`_resolve_editor`** — new helper implementing the precedence
   chain, the GUI-editor warning, and the first-use prompt.
6. **`_load_memory`** — new helper, called during session setup.
   Returns the file contents or `None`. Used to inject the leading
   system message and to render the startup banner line.
7. **Message assembly for `/api/chat`** — prepend the memory system
   message when `_load_memory` returns non-None. This is the
   touchpoint that must be verified against Ollama's behavior for
   client-supplied `system` messages alongside Modelfile `SYSTEM`.
8. **`/info`** — add the `memory.md: N tokens` line.
9. **Startup banner** — add the memory line when the file exists,
   yellow past the 10% threshold.

### `~/.config/headroom/`

- New file: `memory.md` — created on first successful `/distill`.
  Not created empty at install time.
- `config.json` — new optional `editor` key.

### `README.md`

Short section (not a full page) covering:

- What `/distill` does and how the edit loop works.
- That `memory.md` is plain Markdown at
  `~/.config/headroom/memory.md` and the user can edit or delete
  it by hand.
- That `memory.md` counts against the context window, and the
  startup line/yellow warning exists.
- That `$VISUAL`/`$EDITOR` are honored, and `/editor` sets a
  headroom-specific override.

Removal of the "auto-summarization / context compaction" non-goal
line, or explicit acknowledgment that `/distill` walks a narrow path
alongside it (manual, not automatic; human-curated, not model-owned).

### `requirements.txt`

No new deps. `tempfile`, `subprocess`, `os.environ` are stdlib.

### `tests/`

- `_resolve_editor` — precedence chain, first-use prompt path,
  GUI-editor warning trigger.
- `_load_memory` — file absent, file empty, file present.
- Dated-header append — two appends on the same day produce two
  sibling sections.
- Message assembly — memory prepend produces the expected
  `messages[]` shape when `memory.md` exists / doesn't.

## Done when

- `/distill` in a session with content produces a draft in the
  terminal, opens it in the user's editor, and on save appends to
  `memory.md` under a dated header.
- Cancellation paths (`Ctrl+C` during draft, empty file on save,
  editor non-zero exit) leave `memory.md` untouched and print a
  clear message.
- A second `headroom` launch after a successful `/distill` shows
  `memory.md: N tokens (X%)` under the banner and includes the
  memory contents in the system prompt of the first turn (verifiable
  by asking about something from the prior session).
- `/memory` renders the file; `/memory clear` deletes it after a
  confirmation prompt.
- `/editor` reports the current editor and source; `/editor <cmd>`
  persists to `config.json`; `/editor clear` removes the key.
- First-use prompt fires exactly once per user (once a value is
  persisted, it doesn't reappear).
- With no `memory.md` and no `editor` config, headroom behavior is
  byte-identical to the pre-feature build — no banner line, no
  prompt changes, no extra system message.

## Testing

- `python -m pytest tests/ -x -q` green, including the new cases
  above.
- Manual smoke:
  - Fresh install, no `memory.md`, no config — launches as before.
  - `/distill` with no editor configured — first-use prompt fires,
    accepts input, `/distill` proceeds.
  - `/distill`, edit draft, save — appends; relaunch shows banner
    with token count.
  - `/distill`, save empty — no append, `discarded` message.
  - `/distill`, `Ctrl+C` mid-draft — no tempfile, no append.
  - `/memory` → renders file. `/memory clear` → confirms, deletes.
  - `/editor code` on a machine with Sublime in `$EDITOR` — warning
    printed about `--wait`, value still accepted.
  - Start a conversation, reference something from the memory file
    obliquely ("the thing we decided about X") — model picks it up
    from the prepended system message.
  - Prune `memory.md` by hand to 0 bytes — behavior reverts to
    pre-feature.
  - Terminal state after editor exit — prompt_toolkit session
    resumes cleanly, arrow keys still work, no stray escape output.

## Rollback

Single feature flag or full revert. No schema migrations — if the
feature is ripped out, existing `memory.md` files become inert text
files in `~/.config/headroom/` with no code reading them. The
`editor` key in `config.json` is ignored by any pre-feature build
(existing config load tolerates unknown keys today — verify at
revert time).

Two reversible seams worth noting:

- The system-message prepend. If it turns out to degrade model
  output in ways hard to diagnose, disabling the prepend alone
  (while leaving `/distill` as a no-op that still writes the file)
  preserves the user's notes without shipping them into the prompt.
- The dated-header append format. Locking it in means future
  changes have to either re-parse it or accept heterogeneity. The
  format is minimal enough that we can live with that — don't
  over-engineer the write path trying to future-proof it.

## Alternatives considered (rejected)

- **Automatic trigger (token threshold, turn count).** Distillation
  quality collapses without a human in the loop. Every session
  generating a memory entry also means every session's model-eye
  view of the user getting canonicalized. Explicit user action is
  the feature, not a limitation.
- **Structured Core State (JSON schema, domains like
  Intellectual/Project/etc).** Premature structure without knowing
  what's worth remembering. Plain Markdown lets the shape emerge
  from use. Structure can be added later by editing the file; it
  cannot be removed from a deployed schema without migration.
- **Re-distill `memory.md` into itself when it grows too large.**
  This is the recursive-telephone failure mode. User prunes, not
  the model.
- **RAG / vector search over past conversations.** Different
  feature, different problem. Not rejected on principle, just
  out of scope for this plan. Could coexist if anyone ever wanted
  both.
- **Replace the Modelfile SYSTEM with `memory.md`.** Kills the
  variant story the tool is built around. The Modelfile is
  variant-specific identity; `memory.md` is cross-variant session
  history. Different layers, keep them layered.
- **Append memory *after* Modelfile SYSTEM instead of prepending.**
  Memory wins on recency but undercuts tuned Modelfile
  instructions. Prepend.
- **`vi` as a fallback editor.** User vetoed. Missing editor →
  helpful error + first-use prompt, not a silent drop into modal
  editing.

## Open questions

- Does Ollama's `/api/chat` concatenate a client-supplied `system`
  message with a Modelfile `SYSTEM`, or does one override the
  other? Plan assumes concatenation with Modelfile-last. Verify
  before implementing the prepend.
- Does prompt_toolkit's `app.run_in_terminal()` cleanly handle
  launching interactive editors, or do we need to fully suspend
  the session? Worth a quick spike before committing to the
  editor-handoff design.
- What happens on `Ctrl+C` *during* the editor subprocess? The
  signal should go to the editor, not headroom. Likely fine with
  default subprocess behavior; confirm in the smoke pass.

## Files that may need edits

- `headroom.py` — dispatch, `do_distill`, `do_memory`, `do_editor`,
  `_resolve_editor`, `_load_memory`, message assembly, `/info`,
  banner.
- `README.md` — new section, possible amendment to the v1 non-goals
  list.
- `tests/` — new cases as listed above.
- `config.example.json` — add `editor` key example (commented or
  null) if we document it there.
