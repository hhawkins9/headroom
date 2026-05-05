# Inline bold + headers

> **Status: planned on `bold-headers`.** Drafted 2026-04-21 after
> the `markdown-rip` evaluation window. Adds the two markdown
> constructs that stood out as visually noisy in lived use —
> `**bold**` and `# Header` lines — without reintroducing the
> Live/alt-screen machinery the rip removed. Scoped to two
> constructs only; lists, code spans, blockquotes, HRs are
> explicitly out.

## Why

`markdown-rip` accepted the tradeoff that markdown syntax would
appear literally in scrollback. After living with it, one specific
shape stands out: inline `**bold**` reads as visual noise inside
otherwise-clean prose. Headers (`# `, `## `) are a quieter version
of the same complaint — the `#` prefix is noise, not signal.

The other constructs the rip left literal (`- list`, `> quote`,
inline `` `code` ``, `---` rules) haven't been the lived complaint,
so they stay literal. Anything we don't add stays as plain text —
the floor doesn't drop.

This is deliberately the minimum-viable add: two constructs, both
with simple ANSI styling, no parser, no buffering. If a third
construct turns out to bother us later, that's a separate plan.

## Approach

Two commits on `bold-headers`, each independently revertable.

**Commit 1 — escape-aware `_display_width`.** One-line fix to
[headroom.py:226](headroom.py:226): strip ANSI control sequences
before measuring column width. Today `_display_width("\x1b[1mhi\x1b[0m")`
returns 9 because the `isascii()` short-circuit hits `len(s)`. After
the fix it returns 2. No prose today contains escapes, so behavior
is byte-identical until commit 2 lands — but the fix is a
prerequisite that's easier to reason about as its own commit. Add a
unit test that pins the new behavior.

**Commit 2 — bold + headers.** Two narrow additions to
`_handle_line` on the prose path:

- **Headers** (`^#{1,6}\s` at line start): bypass the wrap layer
  entirely. Strip the `#` prefix, emit the styled line with `BOLD`,
  emit a `\n`, set `_col = 0`. Headers are short (one line by
  definition in markdown), so no wrap math needed. Bypassing
  `_wrap_write` for headers means the escape-width concern doesn't
  apply on this path even if the fix from commit 1 ever regressed.
- **Bold** (`\*\*([^*\n]+)\*\*` on the completed line): regex-replace
  matched pairs with `BOLD…RESET`. Process the line, then hand the
  result to `_wrap_write` as today. Cross-line `**` is not handled —
  a `**` with no closing `**` on the same line emits literally.

Both styles use the existing `BOLD`/`RESET` constants from
[headroom.py:76](headroom.py:76), so `NO_COLOR` is honored
automatically (constants are empty strings under `NO_COLOR`, which
makes the regex injection a no-op replacement and the header
bypass emit plain text).

### What's deliberately not in scope

- Italic (`*text*`). Adds the bullet-vs-italic ambiguity (`* item`)
  which forces ordering rules. The lived complaint was `**bold**`,
  not `*italic*`.
- Inline code (`` `code` ``). Backticks already read fine literally;
  also requires placeholder dance to keep bold from eating them.
- Bullets, ordered lists, blockquotes, horizontal rules, links,
  images, tables. None were the lived complaint.
- Cross-line bold spans. LLMs almost never split `**` across a
  newline; not worth tracking state for.
- Bold inside code blocks. Code blocks are captured before
  `_handle_line` reaches the prose path, so this is already safe.

## Impact surface

Scope is small — both commits land in `headroom.py` and its test
file. No config, no README, no plan-doc fanout.

- **`_display_width`** ([headroom.py:223](headroom.py:223)) — commit
  1 changes the measurement function used by `_wrap_write`. Callers
  of `_wrap_write` are unchanged; the threading of `(col, word_buf)`
  is unchanged. Risk: any path that relied on ANSI being counted as
  visible (none today). Mitigation: the prose stream contains no
  escapes pre-commit-2, so commit 1 in isolation is observably
  byte-identical. Verified by running existing tests after commit 1
  alone — they should all stay green with no edits.
- **`CodeBlockStreamer._handle_line`** ([headroom.py:375](headroom.py:375)) —
  commit 2 adds two checks before the existing prose write at
  [headroom.py:388](headroom.py:388):
  1. Header check (only on `terminated=True` lines — partial trailing
     prose with no newline can't be a header line yet).
  2. Inline bold regex on the completed line text.
  The existing fence detection ahead of these (line 378) keeps
  priority, so code-block behavior is untouched.
- **`_could_be_fence`** ([headroom.py:344](headroom.py:344)) — no
  change. A line starting with `#` is unambiguous against ` ``` ` /
  `~~~`, so partial-line emission still works for heading-prefixed
  lines (though headers are only finalized on `terminated=True`).
- **Word-wrap math** — depends entirely on commit 1. Bold injects
  `\x1b[1m` (4 bytes) and `\x1b[0m` (4 bytes) into `word_buf` for
  bolded words; without the fix, every bold span past column 0
  would push subsequent wraps 8 cells too early. Commit 2 must not
  land without commit 1.
- **`/copy` and code blocks** — entirely orthogonal. Code blocks
  are captured before reaching the prose styling path; `assistant_content`
  (saved to disk via `/save`) is the raw model output, not the styled
  stream.
- **Save/load schema** — untouched. No new fields, no new keys.
- **Non-TTY / piped output** — `_wrap_enabled` is false on pipes,
  so `_wrap_write` is a pass-through. Bold replacements still fire
  (the regex runs in `_handle_line` regardless), so a pipe receives
  styled text with ANSI escapes. **Decision needed:** do we want
  pipes to receive plain text? Two options:
  - **A:** Skip styling on non-TTY entirely. Mirrors `_wrap_write`'s
    behavior; pipes get clean plain text. Requires guarding both the
    header bypass and the bold regex on `self._wrap_enabled`.
  - **B:** Always style. Pipes get escapes; if the user pipes to
    `less -R` it renders, otherwise they see literal `\x1b[1m`.
  Recommendation: **A**. Aligns with the existing non-TTY contract
  the wrap layer set; users can always opt back in by setting
  `FORCE_COLOR` (not currently honored — would need a separate
  knob if anyone asks). Default to clean pipes.
- **Existing tests** ([tests/test_code_block_streamer.py](tests/test_code_block_streamer.py))
  run with `_wrap_enabled = False` (StringIO `isatty()` returns
  False), so under decision A above they'll see no styling and
  remain byte-identical. Under decision B they'd need updates.
  Decision A keeps the test surface small.

## Changes

### Commit 1 — escape-aware `_display_width`

1. **Edit `_display_width`** at [headroom.py:223](headroom.py:223).
   Add a one-liner before the `isascii()` short-circuit:

   ```python
   def _display_width(s: str) -> int:
       if "\x1b" in s:
           s = _CONTROL_RE.sub("", s)
       if s.isascii():
           return len(s)
       ...
   ```

   Fast path (no escapes) keeps the `isascii()` short-circuit. Slow
   path (escapes present) strips via the existing `_CONTROL_RE`
   from [headroom.py:83](headroom.py:83) before measuring.

2. **Add unit test** to `tests/test_code_block_streamer.py` (new
   test function, no existing case to modify):
   - `_display_width("\x1b[1mhi\x1b[0m") == 2`
   - `_display_width("plain") == 5`
   - `_display_width("\x1b[1m\x1b[0m") == 0`
   - `_display_width("a\x1b[31mb\x1b[0mc") == 3`

   Import `_display_width` from `headroom` (already a module-level
   function).

### Commit 2 — bold + headers in `_handle_line`

3. **Add header detection** at the top of `_handle_line`'s prose
   branch (after the fence check at [headroom.py:378](headroom.py:378),
   before the wrap-write at line 388). Pseudocode:

   ```python
   # Header: ^#{1,6}\s, terminated lines only, TTY only.
   if terminated and self._wrap_enabled:
       m = _HEADER_RE.match(line)
       if m:
           self._flush_word_buf()
           if self._col > 0:
               sys.stdout.write("\n")
               self._col = 0
           text = m.group(2)
           sys.stdout.write(f"{BOLD}{text}{RESET}\n")
           sys.stdout.flush()
           return
   ```

   `_HEADER_RE = re.compile(r"^(#{1,6})\s+(.*)")` defined at module
   scope alongside other regexes.

   Header rendering bypasses `_wrap_write` deliberately (see Approach).
   `_flush_word_buf` ensures any pending word from prior `feed()` calls
   on the same line lands first — though in practice headers arrive on
   their own line, so the buffer should be empty.

4. **Add inline bold processing** for prose lines that aren't
   headers/fences. After the header check, before the existing
   `_wrap_write` call:

   ```python
   if self._wrap_enabled:
       text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", line) + ("\n" if terminated else "")
   else:
       text = line + ("\n" if terminated else "")
   ```

   `_BOLD_RE = re.compile(r"\*\*([^*\n]+?)\*\*")` defined at module
   scope. Non-greedy match, no `*` allowed in the body (rules out
   `***italic-bold***` collisions and dodges runaway matches).
   Cross-line is excluded by `[^*\n]`.

5. **No changes** to `feed()`, `finish()`, fence detection, code
   block rendering, status line, `/copy`, save/load. The bold regex
   only runs on completed lines inside `_handle_line`, so partial
   trailing prose emitted by `feed()` ([headroom.py:339](headroom.py:339))
   is unstyled — which is fine because partial trailing prose has
   no terminating `**` yet by definition.

### Commit 2 — tests

6. Add cases to `tests/test_code_block_streamer.py`:
   - `# Heading` line renders as bold + newline (use TTY-mode
     streamer; existing fixtures are non-TTY).
   - `## Heading` and `###### Heading` both render bold.
   - `#nospace` (no trailing space) is **not** a header — passes
     through literally.
   - `**bold**` mid-prose injects `BOLD`/`RESET`; surrounding text
     intact.
   - `**unclosed bold` on a line emits literally (no match).
   - `**bold with\nnewline**` (split across two `feed` calls with
     `\n` between) emits literally on both lines (regex excludes
     `\n`).
   - Bold inside a code block does **not** style (code path
     untouched).
   - Non-TTY streamer (the existing fixture) receives plain text:
     `# Heading` and `**bold**` both pass through literally.
   - Wrap math correctness with bold: a long line with a bolded
     word in the middle wraps at the same column it would without
     the bold (proves commit 1's fix is in effect).
   - `NO_COLOR=1` env var: bold/header processing emits no escapes
     (constants are empty, regex substitution becomes a no-op
     wrapper, header bypass writes plain text). Use
     `monkeypatch.setenv` and re-import or re-evaluate the
     constants — check how existing tests handle this if any do.

   Run `python -m pytest tests/ -x -q` between commits.

## Done when

### After commit 1

- `_display_width` returns visible-cell count for strings
  containing ANSI escapes; new unit tests pass.
- All existing tests pass with no edits.
- Manual smoke: streaming behavior is byte-identical to current
  `main` (no prose contains escapes yet).

### After commit 2

- `# Header` and `## Header` lines from the model render bold,
  with the `#` prefix stripped, on their own line.
- `**bold**` spans inside prose render bold inline; the `**`
  delimiters disappear.
- Long prose with bolded spans wraps on the same column it would
  without the bold — no premature wraps from escape-width
  miscount.
- Unclosed `**` and cross-line `**` emit literally.
- `# foo` inside a fenced code block stays literal (rendered by
  the syntax highlighter, not the prose path).
- `/copy` returns code blocks unchanged.
- `headroom > out.txt` produces plain text — no ANSI escapes in
  the file (decision A: non-TTY skips styling).
- `NO_COLOR=1` produces plain text on the TTY too.
- `python -m pytest tests/ -x -q` green.

## Testing

- `python -m pytest tests/ -x -q` between each commit.
- Manual smoke after commit 1:
  - Any normal reply: streams identically to `main`.
- Manual smoke after commit 2:
  - Ask the model for a tutorial with `# headers`, `## subheaders`,
    and `**bold**` words → headers and bold render styled, all other
    markdown (lists, backticks, blockquotes, HRs) stays literal.
  - Long bold word near the wrap column → wrap lands on the same
    visible column as the unbolded version.
  - `headroom ... > out.txt` then `cat -v out.txt` → no `^[`
    sequences in the file.
  - `NO_COLOR=1 headroom ...` → headers and bold render plain.
  - Reply with mid-prose `**unclosed bold` → literal `**unclosed bold`
    in scrollback.
  - Reply with a code block containing `# comment` and `**stars**` →
    rendered by the syntax highlighter inside the Panel, prose
    styling rules don't apply.
  - `/copy` after a styled reply → code block contents intact.
  - `/save` then `/load` on a styled reply → schema unchanged,
    `assistant_content` is raw markdown (no escapes).
  - Ctrl+C mid-reply during prose → partial stream stays styled
    where styling already emitted; `[interrupted]` follows.

## Branch workflow

Single branch `bold-headers`, two commits stacked.

```
git checkout main
git checkout -b bold-headers
# commit 1: _display_width fix + unit test
# commit 2: bold + headers in _handle_line + tests
```

Rollback:
- **Commit 2 misbehaves:** `git reset --hard HEAD~1` keeps commit 1.
  Commit 1 in isolation is a no-op for current behavior.
- **Both misbehave:** `git checkout main`. Branch stays for
  inspection.
- **Landed on `main` and regret it:** revert each commit
  separately; no schema or config changes to undo.

Don't merge to `main` until commit 2 has been lived with through a
real conversation that emits headers and bold.

## Rollback

Detailed under branch workflow. Key invariants:

- No save-file schema change.
- No config change.
- No dependency change.
- No HTTP/API change.
- Commit 1 is observably a no-op until commit 2; reverting commit 2
  alone is sufficient to undo the user-visible change.

## Alternatives considered (rejected)

- **Add italic too (`*text*`).** Brings the bullet-vs-italic
  ambiguity (`* item` at line start) which forces a bullet check
  before italic, which forces deciding whether to style the bullet
  marker, which expands scope. The lived complaint was `**bold**`,
  not `*italic*`. Skip until italic is itself the complaint.
- **Render the full set from the original prompt** (HRs, lists,
  blockquotes, inline code, italic). Six constructs widens the
  attack surface six-fold. Each unstyled construct in scrollback is
  a fact, not a problem — the rip explicitly accepted them. Add only
  what bothers us.
- **Style headers via `_wrap_write` instead of bypassing.** Would
  go through the wrap math, but headers are short single lines that
  don't benefit from wrapping anyway, and bypassing means the
  escape-width concern doesn't apply on this path. Simpler.
- **Buffer multiple lines to handle cross-line bold.** LLMs almost
  never split `**` across a newline. Buffering reintroduces the
  exact "state spread across the streamer" complexity the rip
  removed. Same line, or literal.
- **Always emit styling on pipes (decision B in Impact surface).**
  Pipes-as-text is a stronger default than pipes-as-rendered, and
  matches the wrap layer's own non-TTY contract. Users wanting
  styling can pipe to `less -R` and rely on the model's literal
  markdown if needed.
- **Strip `**` and `#` instead of styling them.** Would also remove
  the noise but loses the actual emphasis cue. If the goal is "no
  noise, no formatting either," that's a different plan; this plan
  is about turning the noise *into* the formatting cue.

## Files that may need edits

- `headroom.py` — `_display_width` (commit 1), `_handle_line` and
  two new module-level regexes (commit 2).
- `tests/test_code_block_streamer.py` — new cases for
  `_display_width` (commit 1), header/bold cases (commit 2).
- `plans/roadmap.md` — note `bold-headers` as in-flight, update on
  ship.

No changes to `config.example.json`, `README.md`, save schema, or
any other plan doc.
