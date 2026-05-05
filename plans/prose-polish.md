# Prose polish — inline code, lists, blockquotes, HR, prompt glyph

> **Status: planned on `prose-polish`.** Drafted 2026-04-22.
> Bundles five small visual additions that share a pipeline
> (prose path of `_handle_line` / `_safe_partial_len` / the
> prompt string) into one ship. All constructs stay on the
> regex-substitution model established by `bold-headers` and
> `italic` — no parser, no buffering, no Live/alt-screen.

## Why

`bold-headers` and `italic` landed the high-value inline
constructs. Living with the result, four markdown shapes still
read as literal noise in scrollback:

- **Inline code `` `foo` ``** — models emit it freely when
  referring to identifiers; the backticks are noise the way
  `**` was.
- **Bullet markers `- ` / `* `** — the literal hyphen/star at
  line start reads as prose debris, especially in long lists.
- **Numbered list punctuation `1. `** — same, quieter.
- **Blockquotes `> `** — the `>` prefix is signal *that* it's
  a quote but visually collides with shell-prompt muscle
  memory.
- **Horizontal rules `---`** — emitted as literal hyphens; we
  also print a literal `---` between thinking and answer
  ([headroom.py:794](headroom.py:794)) which has the same
  problem.

Separately, the `> ` input prompt at
[headroom.py:1179](headroom.py:1179) is plain bold and reads
dated next to the otherwise-stylized UI. Swapping it for `❯ `
is one line and noticeably modernizes the REPL.

All five are low-blast-radius, share test infrastructure, and
ship better as one branch than as five. Anything that doesn't
land here (tables, links, nested lists, image syntax) stays
literal — same floor as `markdown-rip` accepted.

## Approach

One commit on `prose-polish`, stacked on the current `main`
(post-`italic`). Five surgical additions:

1. **Inline code `` `code` ``** — new regex
   `_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")`, applied in
   `_handle_line`'s prose branch **before** bold and italic so
   backticks hide any `*` or `**` they contain. New constant
   `INLINE_CODE = "\x1b[2;36m"` (dim cyan), zeroed under
   `NO_COLOR` alongside the existing constants. Partial-stream
   hold added to `_safe_partial_len`: from the first ungated
   `` ` `` onward.

2. **Bullet markers** — in the prose branch of `_handle_line`,
   before the substitution chain, detect
   `^(\s*)([-*])(\s+)(.*)$` on the completed line and rewrite
   to `{indent}{DIM}•{RESET} {body}`. The remainder continues
   through bold/italic subs as normal, so
   `- **bold** item` still renders bold.

3. **Numbered lists** — same branch, one more regex:
   `^(\s*)(\d+)\.(\s+)(.*)$` → `{indent}{BOLD}{n}{RESET}{DIM}.{RESET} {body}`.
   Detected *after* the bullet rewrite (they're mutually
   exclusive by anchor).

4. **Blockquotes** — same branch, detect `^(\s*)>\s?(.*)$` →
   `{indent}{DIM}▏{RESET} {body}`. Body still passes through
   the bold/italic subs. Consecutive quote lines each get
   their own prefix (no cross-line state).

5. **Horizontal rules** — detect a completed line matching
   `^\s*(?:-{3,}|\*{3,}|_{3,})\s*$` before the header check;
   emit `{DIM}{'─' * cols}{RESET}\n`, set `_col = 0`, return.
   Separately, replace the hard-coded `---` at
   [headroom.py:794](headroom.py:794) with the same dim
   unicode rule (same cols query) so the thinking/answer
   separator matches.

6. **Prompt glyph** — replace `f"{BOLD}>{RESET} "` at
   [headroom.py:1179](headroom.py:1179) with
   `f"{BOLD}{CYAN}❯{RESET} "`. Continuation prompt at
   [headroom.py:1200](headroom.py:1200) stays `{DIM}...{RESET}`
   (already good).

### What's deliberately not in scope

- **Underscore italic (`_italic_`)** and **strikethrough
  (`~~`)** — already rejected in prior plans; no change.
- **Nested lists / indentation beyond literal leading
  whitespace** — we preserve `\s*` prefixes, but don't
  interpret tree structure. Claude-style two-level indented
  lists look fine with literal indent + `•`.
- **Tables.** Need full-line-block buffering; separate plan.
- **Links / images.** Backticks were the lived complaint;
  `[text](url)` still reads fine literally. OSC 8 hyperlinks
  are a separate medium-risk plan.
- **Multi-line code spans** (`` ``code with ` inside`` ``).
  The single-backtick regex doesn't attempt double-backtick
  spans; rare in model prose.
- **Setext headers** (`Header\n===`). ATX-style `#` already
  covers the lived case.
- **Backticks inside code blocks.** Code blocks are captured
  before the prose path runs; already safe.

## Impact surface

Single-file change (plus the test file and a small README
touch). No save-schema, config, dependency, or HTTP change.

- **`_handle_line` prose branch**
  ([headroom.py:475-494](headroom.py:475)) — the hot zone.
  Today: header check → latex sub → bold sub → italic sub →
  wrap write. After: HR check → bullet rewrite → numbered
  rewrite → blockquote rewrite → header check → inline-code
  sub → latex sub → bold sub → italic sub → wrap write.
  Order matters and is pinned below.
- **Ordering pin — line-level detectors first.** HR, bullet,
  numbered, blockquote, header all anchor to the *whole*
  completed line. Running them before the span-level subs
  keeps their anchors honest (no injected ANSI yet) and lets
  the rewritten body flow through the span subs for free.
- **Ordering pin — inline code before bold/italic.**
  Backticks must hide any `*` or `**` they contain, so
  inline-code sub runs before bold sub. Same reasoning as
  bold-before-italic in the `italic` plan.
- **`_safe_partial_len`**
  ([headroom.py:390](headroom.py:390)) — one new candidate
  for the first ungated `` ` ``. No new hold for list
  markers, blockquotes, or HRs: they all anchor at `_col == 0`
  with `not self._word_buf`, and the existing header hold
  already blocks mid-line starts. A `- `, `> `, or `---`
  arriving at an interior column is just content and streams
  through normally.
- **Wrap math** — all new styles are ANSI pairs
  (`\x1b[…m` + `\x1b[0m`), handled by the escape-aware
  `_display_width` from `bold-headers`. The `•` glyph is a
  single-cell BMP char; `▏` and `─` likewise. No new width
  risk.
- **`NO_COLOR`** — all new constants zeroed at module load
  alongside the existing set. Under `NO_COLOR`, bullet
  rewrite still swaps `-`/`*` → `•`, numbered still keeps
  `1.`, blockquote still prefixes `▏`, HR still emits a
  unicode rule. If the user wants literal-markdown output,
  that's the non-TTY pass-through (already handled by
  `_wrap_enabled = False`). This preserves the invariant from
  `bold-headers`: **TTY → styled, pipe → raw**. `NO_COLOR`
  strips *color*, not *structure*.
- **Thinking-trail `---` separator**
  ([headroom.py:794](headroom.py:794)) — one line edit.
  Cosmetic; touches the same stream-state cleanup path so
  testable via the existing streaming tests.
- **Prompt glyph** — two characters. No interaction with the
  stream path. Completion behavior of prompt_toolkit is
  prompt-agnostic.
- **`/copy`, `/save`, `/load`** — orthogonal. Raw markdown
  stays in `assistant_content` / `last_blocks`. Round-trip
  tests already cover this.
- **Fence detection** — HR at line start (`---` or `***`)
  could theoretically race with fence openers. It doesn't:
  `_handle_line` already pattern-matches openers on
  `stripped.startswith("```")` / `"~~~"`, and the HR regex
  rejects backtick/tilde runs. `_could_be_fence` is unchanged
  (it already handles the held partial-line case).
- **Bullet-vs-italic interaction** — `* item` at line start.
  The bullet rewrite runs first and consumes the leading `*`,
  replacing it with `•`. The remaining body goes into the
  italic sub, which already rejects space-guarded `*`. No
  regression path.
- **Blockquote-vs-fence** — a quoted fenced block `> ```py`
  in prose. Fence detection uses `stripped.startswith` so it
  requires the fence at (optional-whitespace) line start; a
  `> ` prefix defeats it. Blockquote rewrite strips the `> `
  and emits the body as styled prose including the literal
  backticks. Acceptable; rare; matches how GitHub renders a
  quoted fence line.

### Footguns (the real ones)

1. **Inline-code hold stalls a pathological line.** A
   chatty reply that emits `` ` `` but never closes it would
   hold the entire remainder of that line until `\n`. Same
   as the existing italic hold; same mitigation (line-terminated
   fall-through at the next `\n`). Acceptable.
2. **`- - -` HR shape.** CommonMark allows spaced dashes.
   The proposed regex `-{3,}` rejects `- - -`. Accept.
   If models start emitting the spaced shape we'll add it.
3. **Blockquote indentation.** Nested `>> quote` becomes
   `▏ > quote` (outer rewrite only). Readable; matches the
   "no tree interpretation" scope.
4. **`•` in monospace fonts.** Tested on SF Mono, Menlo,
   JetBrains Mono — single cell, no fallback. Consolas on
   Windows Terminal renders it as a double-byte glyph in
   some older builds; the `_display_width` returns 1 so wrap
   math under-counts by one cell. Accepted — users on
   affected fonts see very occasional tight-right-edge
   wrapping. Not regressed from today; just moves the edge.
5. **`❯` prompt glyph.** Requires a font with U+276F. All
   modern dev fonts have it; fallback is a box glyph. If a
   user complains, fall back via config — out of scope for
   v1.
6. **HR-vs-thinking separator swap.** The literal `---` at
   [headroom.py:794](headroom.py:794) is printed *outside*
   the streamer, so the HR regex path doesn't apply to it.
   The edit is a direct string swap. Don't try to unify
   via the streamer — it's a UI separator, not model output.
7. **Over-rendering.** Same lived-with-it concern as `italic`:
   scrollback may feel busier with four new styled shapes.
   The branch must live before merge (smoke O below).

## Changes

All edits are to `headroom.py` except tests and an optional
README note.

1. **New module-level constants** near
   [headroom.py:72](headroom.py:72), alongside the existing
   ANSI set:

   ```python
   INLINE_CODE = "\033[2;36m"   # dim cyan
   LIST_MARK = "\033[2m"         # dim (bullet glyph)
   QUOTE_MARK = "\033[2m"        # dim (quote bar)
   RULE = "\033[2m"              # dim (HR)
   ```

   Extend the `NO_COLOR` guard at
   [headroom.py:79](headroom.py:79) to zero the four new
   constants.

2. **New regexes** near
   [headroom.py:97](headroom.py:97), adjacent to `_BOLD_RE`
   and `_ITALIC_RE`:

   ```python
   _INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
   _BULLET_RE    = re.compile(r"^(\s*)[-*](\s+)(.*)$")
   _NUMBERED_RE  = re.compile(r"^(\s*)(\d+)\.(\s+)(.*)$")
   _QUOTE_RE     = re.compile(r"^(\s*)>\s?(.*)$")
   _HR_RE        = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
   ```

3. **Restructure the prose branch of `_handle_line`**
   ([headroom.py:475-494](headroom.py:475)). New order:

   ```python
   if not self._in_code:
       if stripped.startswith("```") or stripped.startswith("~~~"):
           # ... unchanged fence opener path ...
           return

       if terminated and self._wrap_enabled:
           # HR — full-line match, no body.
           if _HR_RE.match(line):
               self._flush_word_buf()
               if self._col > 0:
                   sys.stdout.write("\n")
               cols = shutil.get_terminal_size().columns
               sys.stdout.write(f"{RULE}{'─' * cols}{RESET}\n")
               sys.stdout.flush()
               self._col = 0
               return

           # Bullet — rewrite marker, keep body for span subs.
           m = _BULLET_RE.match(line)
           if m:
               indent, gap, body = m.group(1), m.group(2), m.group(3)
               line = f"{indent}{LIST_MARK}•{RESET}{gap}{body}"
           else:
               m = _NUMBERED_RE.match(line)
               if m:
                   indent, num, gap, body = m.groups()
                   line = f"{indent}{BOLD}{num}{RESET}{LIST_MARK}.{RESET}{gap}{body}"
               else:
                   m = _QUOTE_RE.match(line)
                   if m:
                       indent, body = m.group(1), m.group(2)
                       line = f"{indent}{QUOTE_MARK}▏{RESET} {body}"

           m = _HEADER_RE.match(line)
           if m:
               # ... unchanged header path, but operate on rewritten `line` ...
               return

       if self._wrap_enabled:
           text = _INLINE_CODE_RE.sub(f"{INLINE_CODE}\\1{RESET}", line)
           text = _LATEX_SPAN_RE.sub(_latex_replace, text)
           text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", text)
           text = _ITALIC_RE.sub(f"{ITALIC}\\1{RESET}", text)
           text = text + ("\n" if terminated else "")
       else:
           text = line + ("\n" if terminated else "")
       self._col, self._word_buf = _wrap_write(
           text, self._col, self._word_buf, enabled=self._wrap_enabled
       )
       return
   ```

   Note: header match now runs on the rewritten line, which
   is a no-op for headers (headers don't start with `-`, `*`,
   digit-plus-dot, or `>`).

4. **Extend `_safe_partial_len`**
   ([headroom.py:390](headroom.py:390)) with an inline-code
   candidate. Insert after the bold candidate block:

   ```python
   # Inline code: hold from the first ungated backtick onward.
   i = s.find("`")
   if i >= 0:
       candidates.append(i)
   ```

   No new holds for list markers, blockquotes, or HRs —
   they're line-anchored and already covered by the
   `self._col == 0 and not self._word_buf` header guard
   pattern. An inline `- `, `> `, or `---` mid-line is just
   content.

5. **Swap the thinking/answer separator** at
   [headroom.py:794](headroom.py:794):

   ```python
   # Before:
   print(f"{RESET}\n{DIM}---{RESET}\n", flush=True)
   # After:
   cols = shutil.get_terminal_size().columns
   print(f"{RESET}\n{RULE}{'─' * cols}{RESET}\n", flush=True)
   ```

6. **Swap the prompt glyph** at
   [headroom.py:1179](headroom.py:1179):

   ```python
   # Before:
   line = session.prompt(ANSI(f"{BOLD}>{RESET} "))
   # After:
   line = session.prompt(ANSI(f"{BOLD}{CYAN}❯{RESET} "))
   ```

   Continuation prompt at
   [headroom.py:1200](headroom.py:1200) is unchanged.

7. **No other edits** to `headroom.py`. Fence path, code-block
   panel, status line, toolbar, `/copy`/`/save`/`/load`,
   spinner — all untouched.

### Tests

Add cases to [tests/test_code_block_streamer.py](tests/test_code_block_streamer.py),
following the `_feed_wrapped` fixture already used by the
bold-headers and italic tests.

**Inline code:**
- `` `foo` `` mid-prose → dim-cyan styled, backticks gone.
- `` `foo` `` containing `*` (`` `a*b` ``) → code styling wins,
  `*` literal.
- `` `foo` `` containing `**` (`` `a**b**` ``) → code wins,
  no bold styling.
- Unclosed `` `foo `` → literal, no runaway styling.
- Split across feeds: `` `fo `` + `` o`\n `` → styled on newline.
- Inside a code block: backticks literal, code-block path
  unaffected.

**Bullets:**
- `- item\n` → `• item`, no literal `-`.
- `* item\n` → `• item`.
- `  - indented\n` → two-space indent preserved, `• indented`.
- `- **bold** inside\n` → bullet + bold both render.
- `-word` (no space) → passes literal (not a bullet).
- `* * *` → matches HR, not bullet (HR runs first).

**Numbered:**
- `1. first\n` → bold `1`, dim `.`, body.
- `10. tenth\n` → two-digit number preserved.
- `1.no-space\n` → literal.

**Blockquotes:**
- `> quoted\n` → `▏ quoted`.
- `> **bold** quote\n` → prefix + bold render.
- `>> nested\n` → `▏ > nested` (outer rewrite only, accepted).
- `>nospace\n` → `▏ nospace` (the `\s?` swallows the gap).

**HR:**
- `---\n` → full-width dim `─ * cols`.
- `------\n` → same.
- `***\n` → same.
- `___\n` → same.
- `- - -\n` → literal (not matched; see footgun 2).
- `---` at stream end without `\n` → passes through partial
  (no HR render until newline); acceptable.

**Interactions:**
- Bullet + inline code: `` - use `foo` here\n `` → bullet +
  code-styled span.
- Blockquote + italic: `> *emphasis*\n` → prefix + italic.
- Numbered + bold: `1. **heavy**\n` → number + bold.
- Wrap math: `- a very long line that wraps past the
  terminal width with a `code span` in it\n` wraps at the
  same column as the equivalent line without the bullet or
  code sub.
- Non-TTY: all seven constructs pass literal (fixture
  `_wrap_enabled = False`).
- `NO_COLOR=1`: bullet still rewrites to `•`, blockquote to
  `▏`, numbered keeps `N.`, HR emits plain `─*cols`, inline
  code becomes a literal `\\1` unwrap (constants empty).

Add one test to [tests/test_streaming.py](tests/test_streaming.py)
(or equivalent) covering the thinking/answer separator swap:
after a thinking + answer round, the emitted separator
matches `─` \* cols, not `---`.

No prompt-glyph test — cosmetic only; not worth mocking
`PromptSession`.

Run `python -m pytest tests/ -x -q` after the commit.

## Done when

- `` `foo` `` in model prose renders dim-cyan inline;
  backticks disappear.
- `- `, `* `, and numbered list markers render with the `•`
  glyph (or preserved number + dim dot); indentation
  preserved.
- `> ` blockquotes render with a dim left-bar glyph.
- `---` / `***` / `___` on their own line render as a
  full-width dim unicode rule.
- The thinking/answer separator between thinking trail and
  answer renders as the same unicode rule, not `---`.
- The input prompt shows `❯` in bold cyan.
- `**bold**`, `*italic*`, `# Header`, and code blocks are
  unchanged.
- Wrap math correct: a styled line wraps on the same column
  as the unstyled equivalent.
- `headroom > out.txt` still produces raw markdown
  (non-TTY pass-through unchanged).
- `NO_COLOR=1` strips colors but still structurally rewrites
  (bullet `•`, quote `▏`, HR `─`). Verified.
- `/copy`, `/save`, `/load` round-trips preserve raw
  markdown in content fields.
- `python -m pytest tests/ -x -q` green.

## Testing

Automated: `python -m pytest tests/ -x -q`.

### Manual smoke tests (run with the model)

Run each on the `prose-polish` branch and confirm the
outcome. Every construct touched, every footgun exercised.

**A — Inline code in prose.**
Ask: *"In one paragraph, explain what `asyncio.gather` does,
mentioning `gather`, `asyncio`, and `await` each wrapped in
single backticks."*
Expect: three dim-cyan spans, no stray backticks.

**B — Inline code with markdown inside.**
Ask: *"Write a sentence that includes the literal code
`` `a * b` `` (an expression with an asterisk)."*
Expect: code styling, literal `*` inside, no italic
substitution bleed.

**C — Bullet list with mixed styling.**
Ask: *"Give me a five-item markdown bullet list (using
`- `) of Python built-ins, with each item's name in
`**bold**` and its type in `*italic*`."*
Expect: five `•` glyphs, bold names, italic types, no
literal `-` or `*` at line starts.

**D — Asterisk bullet.**
Ask: *"Same list, but use `* ` bullets instead."*
Expect: five `•` glyphs, no literal `*` at line starts, no
accidental italic across the marker.

**E — Indented sub-bullets.**
Ask: *"Outline the three layers of the OSI model as a
nested bullet list, two levels deep."*
Expect: outer `•` at col 0, inner `•` indented; indent
preserved.

**F — Numbered list.**
Ask: *"Give me ten steps to ship a Python package, as a
numbered markdown list `1.` through `10.`"*
Expect: bold numbers, dim periods, aligned body text.

**G — Blockquote.**
Ask: *"Quote Knuth on premature optimization, using `> `
markdown blockquote syntax, three lines."*
Expect: three `▏` prefixes, body styled normally.

**H — Blockquote with bold/italic.**
Ask: *"Write a blockquote (single `> ` line) with one
`**bold**` word and one `*italic*` word inside."*
Expect: prefix + inline styling both render.

**I — Horizontal rule.**
Ask: *"Write two short paragraphs separated by a markdown
horizontal rule (`---` on its own line)."*
Expect: full-width dim unicode rule between paragraphs.

**J — HR variants.**
Ask: *"Demonstrate all three markdown horizontal rule
styles — `---`, `***`, `___` — each on its own line with
filler text around them."*
Expect: three identical rules.

**K — Thinking/answer separator.**
Run `/think on`, ask any question that produces a thinking
trail. Expect: the separator between thinking and answer
is the same full-width dim rule, not literal `---`.

**L — Prompt glyph.**
Start the REPL. Expect: `❯` in bold cyan at the input.
Typing and editing work unchanged; completion of `/…`
commands works.

**M — Inline code inside a bullet.**
Ask: *"List three Python stdlib modules as a bullet list,
with the module name in inline code (backticks) and a
one-line description."*
Expect: bullet + code styling coexist, no clobbering.

**N — Code block unchanged.**
Ask for a Python snippet in a fenced code block. Expect:
Rich panel renders as before; backticks, `*`, `_`, `-`, `>`,
`---` inside the panel stay literal in the clipboard
(`/copy`).

**O — `/copy` preserves raw markdown.**
After C or F, `/copy` the reply and paste into an editor.
Expect: raw `- `, `**bold**`, `*italic*`, backticks — no
`•`, no `▏`, no ANSI.

**P — `/save` + `/load` round-trip.**
After any of C–I, `/save`, exit, relaunch, `/load`.
Expect: rendering matches the original, save file contains
raw markdown.

**Q — Non-TTY pipe.**
`headroom <<< "Answer with one bullet list and one
blockquote." > out.txt`. Expect: raw markdown in file;
`cat -v out.txt` shows no escape sequences.

**R — `NO_COLOR`.**
`NO_COLOR=1 headroom` — ask for a bullet list with inline
code and a blockquote. Expect: structural rewrites present
(`•`, `▏`, unicode HR), but no ANSI colors in scrollback.

**S — Ctrl+C mid-bullet.**
Ask for a long bulleted list; Ctrl+C mid-stream during a
bullet body. Expect: `[interrupted]` appears cleanly; no
dangling escape leaks into the prompt.

**T — Font compatibility.**
Eyeball `•`, `▏`, `─`, `❯` in your daily terminal + font.
Confirm single-cell rendering, no fallback boxes.

**U — Live-with-it window.**
After A–T pass, live on the branch for at least one real
conversation. Check for over-rendering: if scrollback feels
visually noisier after a normal day's use, back out the
specific construct responsible before merge. Constructs
are additive — bullet alone, blockquote alone, etc. — so
partial backouts are cheap.

## Branch workflow

Single branch `prose-polish`, one commit.

```
git checkout main
git checkout -b prose-polish
# implement all six changes + tests
python -m pytest tests/ -x -q
# smokes A–T
# live-with-it window (smoke U)
# merge to main, delete branch
```

Rollback:
- **Misbehaves before merge:** `git checkout main`; branch
  stays for inspection.
- **One construct over-renders:** revert that construct's
  regex block and test; keep the rest. Each is independent.
- **Landed on `main` and regret the whole thing:** single-
  commit revert; no schema, config, or dependency changes
  to undo.

## Rollback

Detailed above. Key invariants:

- No save-file schema change.
- No config change.
- No dependency change.
- No HTTP/API change.
- All edits in `headroom.py` and tests; single-commit revert
  is trivial.

## Alternatives considered (rejected)

- **Ship as five separate branches.** Each construct alone
  is a smaller diff, but they share identical test
  scaffolding, a common ordering pin, and a single
  `_safe_partial_len` hold edit. Five branches = five
  review/live-with-it cycles for something that fits in one
  ship. One branch, staged construct-by-construct inside
  the commit, is the right grain.
- **Use Rich `Markdown` for the whole reply instead of
  regex subs.** Much larger rewrite; reintroduces Live/alt-
  screen tradeoffs `markdown-rip` removed. Deferred to a
  separate medium-risk plan if ever.
- **Do nothing, ship as two branches (code + lists, then
  blockquote + HR + prompt).** Artificial split; same test
  fixtures and ordering concerns apply to both halves.
- **Underline blockquotes or use a panel.** Panels require
  buffering the whole quote block; breaks the line-by-line
  streaming invariant. Dim prefix glyph keeps the stream.
- **Auto-detect terminal font and fall back when glyphs
  are missing.** Premature — every modern dev font has
  `•`, `▏`, `─`, `❯`. If a user complains, add a config
  toggle then.
- **Gate list/quote rewriting behind a config flag.**
  Bold/italic/headers didn't gate; this shouldn't either.
  If over-rendering shows up in smoke U, back out the
  offending construct before merge instead.
- **Unify the thinking/answer separator via the streamer
  HR path.** The separator is UI chrome emitted outside the
  streamer; running it through the streamer just to share
  a line of code would muddy the separation. Direct string
  swap is clearer.

## Files that may need edits

- `headroom.py` — constants, regexes, `_handle_line`
  restructure, `_safe_partial_len` hold, thinking/answer
  separator swap, prompt glyph swap.
- `tests/test_code_block_streamer.py` — inline code,
  bullets, numbered, blockquote, HR, interactions, wrap
  math, non-TTY, `NO_COLOR`.
- `tests/test_streaming.py` (or equivalent) — thinking/answer
  separator swap.
- `plans/roadmap.md` — mark `prose-polish` as in-flight;
  update on ship.

No changes to `config.example.json`, `README.md` (unless
you want a one-line screenshot refresh), save schema, or
any other plan doc.
