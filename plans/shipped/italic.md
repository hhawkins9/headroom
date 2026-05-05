# Inline italic

> **Status: planned on `italic`.** Drafted 2026-04-21, stacked
> directly on the `bold-headers` ship. The rejected alternative
> from `bold-headers` ("add italic too") became the lived
> complaint once models started emitting parenthetical narration
> like `(*I can't stop thinking...*)`. Single construct, one
> regex, same pipeline as bold.

## Why

`bold-headers` deliberately skipped italic on the grounds that
(a) the lived complaint was `**bold**`, not `*italic*`, and (b)
the `* item` bullet ambiguity forces ordering rules. Both are
now addressable:

- Italic *is* the lived complaint. Models emit `(*narration*)`
  and `*emphasis*` in prose, and the literal `*` reads as noise
  the same way `**` did.
- The bullet ambiguity is cheap to sidestep: require no-space
  after the opening `*` and no-space before the closing `*`.
  `* item` (space after) is blocked; `*italic*` is not.

This is the same minimum-viable shape as the bold add: one
module-level regex, one substitution line, no parser, no
buffering, no state beyond the line currently being flushed.

## Approach

One commit on `italic`, stacked on the current `main` (which
already has the `bold-headers` and `latex-symbols` ships).

Add `_ITALIC_RE` at module scope near [headroom.py:97](headroom.py:97):

```python
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
```

Apply it in `_handle_line`'s prose branch, **after** the existing
bold substitution at [headroom.py:471](headroom.py:471):

```python
text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", text)
text = _ITALIC_RE.sub(f"{ITALIC}\\1{RESET}", text)
text = text + ("\n" if terminated else "")
```

Order matters — bold runs first and consumes every `**…**` pair,
so the italic pass only sees genuine single-star spans. The
`(?<!\*)` / `(?!\*)` lookarounds are belt-and-suspenders against
any stray `***` that survived the bold pass (e.g. `***word***`
where bold ate the outer pair and left `*word*`, which italic
should then style — the lookaround allows that, and only rejects
actual `**` boundaries).

`ITALIC` already exists at [headroom.py:73](headroom.py:73) and
is zeroed under `NO_COLOR` at [headroom.py:80](headroom.py:80),
so `NO_COLOR` gating is inherited for free. Wrap math already
handles ANSI after `bold-headers` made `_display_width`
escape-aware.

### What's deliberately not in scope

- **Underscore italic (`_italic_`).** Collides with snake_case
  identifiers in prose (`foo_bar_baz`) and would need word-
  boundary guards. The lived complaint is star-italic; skip.
- **Strikethrough (`~~text~~`).** Not the complaint.
- **Cross-line italic.** `[^*\n]` in the body excludes it.
  Same rationale as bold.
- **Italic inside code blocks.** Code blocks are captured before
  `_handle_line` reaches the prose path; already safe.
- **Links / images / inline code.** Still literal, same as
  bold-headers accepted.

## Impact surface

Single-file change, no schema or config fanout.

- **`CodeBlockStreamer._handle_line`** ([headroom.py:446](headroom.py:446)) —
  one new substitution line between the bold sub and the wrap
  write. The bold sub and latex sub above it are unchanged; the
  wrap write below is unchanged; fence detection, header
  detection, code-block path all untouched.
- **Ordering dependency** — italic must run *after* bold.
  Reversed order would let italic eat one `*` of every `**bold**`
  pair (`*` followed by a non-space letter matches) and produce
  garbled output. The plan pins the order; tests pin it.
- **Wrap math** — italic injects `\x1b[3m` + `\x1b[0m` (8 bytes
  per span), same shape as bold's `\x1b[1m` + `\x1b[0m`. Already
  handled by the escape-aware `_display_width` from
  `bold-headers`. No new wrap work.
- **Non-TTY / piped output** — guarded by `self._wrap_enabled`
  in the existing branch at [headroom.py:469](headroom.py:469).
  Pipes continue to receive plain text (decision A from
  `bold-headers`).
- **`NO_COLOR`** — `ITALIC` is zeroed at module load; substitution
  becomes a no-op wrapper that emits the captured group
  unchanged.
- **`/copy`, `/save`, `/load`** — orthogonal. Code blocks and
  `assistant_content` are never touched by the prose styling
  path.
- **Existing tests** ([tests/test_code_block_streamer.py](tests/test_code_block_streamer.py))
  run with `_wrap_enabled = False`, so italic sub doesn't fire
  there; all current cases stay byte-identical. Only the new
  TTY-mode italic cases need a TTY fixture (pattern already
  established by the bold-headers tests).

### Footguns (the real ones)

1. **Bullet-at-line-start `* item`.** Blocked by `(?!\s)` after
   the opening `*`. Verified for the common shapes: `* item`,
   `*   item` (multi-space), `* * *` HR-style (first `*` is
   followed by space, so no match starts there).
2. **Multiplication in prose `2 * 3 = 6`.** Spaces on both sides,
   opener guard rejects it.
3. **Unclosed `*foo`.** No closing `*`, regex doesn't match,
   passes literal. Same as bold.
4. **Over-rendering.** Models emit `*emphasis*` *much* more
   freely than `**bold**`. Scrollback that read cleanly before
   will now have italic spans. This is the lived-experience
   unknown — live with the branch before merging.
5. **`***bold italic***`.** Bold eats the outer pair first,
   leaves `*text*`, italic eats that. Renders bold+italic
   (nested ANSI: `\x1b[1m\x1b[3m…\x1b[0m\x1b[0m`). Most terminals
   render both; some render only the outer. Acceptable.

## Changes

1. **Add `_ITALIC_RE`** at [headroom.py:97](headroom.py:97), on
   the line after `_BOLD_RE`:

   ```python
   _ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
   ```

2. **Split the combined `text = ... + (\"\\n\" ...)` line** at
   [headroom.py:471](headroom.py:471) into three statements and
   insert the italic sub between bold and the newline append:

   ```python
   if self._wrap_enabled:
       text = _LATEX_SPAN_RE.sub(_latex_replace, line)
       text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", text)
       text = _ITALIC_RE.sub(f"{ITALIC}\\1{RESET}", text)
       text = text + ("\n" if terminated else "")
   else:
       text = line + ("\n" if terminated else "")
   ```

3. **No other edits** to `headroom.py`. Header path, fence path,
   partial-line path, code block rendering, status line — all
   untouched.

### Tests

Add cases to [tests/test_code_block_streamer.py](tests/test_code_block_streamer.py),
mirroring the bold-headers test set:

- `*foo*` mid-prose injects `ITALIC`/`RESET`; surrounding text
  intact.
- `(*narration*)` (parenthesized, from the lived example)
  styles the inside, parens pass through literally.
- `* item` at line start does **not** match — passes literally
  (bullet-list guard).
- `*   item` (multi-space) also does not match.
- `* * *` horizontal-rule shape passes literally.
- `2 * 3 = 6` passes literally (space-guarded multiplication).
- `*unclosed` on a line emits literally (no closing `*`).
- `*line\nbreak*` across two `feed` calls emits literally
  (newline excluded).
- `**bold**` alone still renders bold only (bold sub first, no
  single `*` left for italic to chew).
- `***both***` renders bold+italic (bold eats outer pair, italic
  eats remaining `*word*`).
- Italic inside a code block does **not** style (code path
  untouched).
- Non-TTY streamer (existing fixture) receives plain text:
  `*foo*` passes literally.
- `NO_COLOR=1` environment: italic substitution becomes a no-op
  (constants empty) — verify via the same pattern bold-headers
  tests use.
- Wrap-math correctness: a long line with a mid-sentence
  `*italic phrase*` wraps on the same column as the un-italicized
  version.

Run `python -m pytest tests/ -x -q` after the commit.

## Done when

- `*text*` in model prose renders italic inline; the `*`
  delimiters disappear.
- `(*narration*)` from the user's lived example renders with
  parens intact and the inside styled.
- `* item` bullet shapes stay literal (no accidental bullet-
  marker styling).
- `**bold**` unchanged; `***bold-italic***` renders with both.
- Long prose containing italic spans wraps on the same column
  as unstyled — no regression from the `_display_width` fix.
- `headroom > out.txt` produces plain text (non-TTY pass-
  through preserved).
- `NO_COLOR=1 headroom ...` produces plain italic-less output.
- `python -m pytest tests/ -x -q` green.

## Testing

Automated: `python -m pytest tests/ -x -q`.

### Manual smoke tests (run with the model)

Run each of these through a real session on the `italic` branch
and confirm the described outcome. The goal is to exercise every
footgun category at least once against real model output.

**A — The lived example.**
Ask the model: *"Write one sentence of first-person internal
monologue, wrapped in parentheses, with the whole sentence
italicized using single asterisks — like `(*thought here*)`."*
Expect: parens literal, interior italic, no stray `*` in
scrollback.

**B — Inline emphasis mid-prose.**
Ask: *"Explain what a closure is in two sentences, using
`*italic*` to emphasize the one most important word in each
sentence."*
Expect: two italic single-word spans, rest of the prose plain.

**C — Bullet list (the critical footgun).**
Ask: *"Give me a five-item markdown bullet list of terminal
shortcuts, using `* ` bullets."*
Expect: every line starts with a literal `* ` (space
preserved), **no** italic styling bleeds across items. This is
the test that proves the `(?!\s)` guard holds against real
model output.

**D — Mixed bold + italic.**
Ask: *"Write a short paragraph that uses both `**bold**` words
and `*italic*` words in the same sentence, at least twice
each."*
Expect: bold renders bold, italic renders italic, no crossed
wires, no literal `*` left behind.

**E — Bold-italic triple-star.**
Ask: *"Write one sentence with a phrase wrapped in
`***triple asterisks***`."*
Expect: phrase renders bold+italic (terminal-dependent —
inspect with a terminal you know honors both, e.g. iTerm2 or
kitty). Verify no stray `*` in scrollback.

**F — Math / arithmetic.**
Ask: *"Explain the formula `area = width * height * depth` in
prose."*
Expect: the formula passes through with literal `*` and
surrounding spaces; no accidental italic span spanning
`width * height`.

**G — Unclosed italic.**
Ask: *"Start a sentence with a literal asterisk followed by
the word 'note' — like `*note this is important`."*
Expect: literal `*note...` in scrollback, no runaway italic
styling to end of message.

**H — Long line wrap with italic.**
Ask: *"Write one very long sentence (at least 200 words) that
includes the phrase `*this is italicized*` somewhere in the
middle."*
Expect: the line wraps at the terminal width; wrap column is
the same whether the italic is present or not (visually spot-
check: un-italicize via follow-up prompt and compare).

**I — Italic inside a code block.**
Ask: *"Show me a Python function that has a docstring
containing `*italic*` markdown."*
Expect: the code block renders via the Rich panel (not the
prose path); the `*italic*` appears literal inside the panel.

**J — `/copy` preserves raw.**
After test D (mixed bold + italic), run `/copy` on the reply.
Expect: clipboard contents contain raw `**bold**` and
`*italic*` markdown, no ANSI escapes.

**K — `/save` + `/load` round-trip.**
After test A, `/save` the session, `/load` it in a fresh
process. Expect: `assistant_content` in the save file is raw
markdown (inspect the JSON); re-rendering on load produces the
same italic styling.

**L — Non-TTY pipe.**
Run `headroom <<< "Say one sentence using *italic* emphasis." > out.txt`
(or equivalent scripted invocation). Expect: `cat -v out.txt`
shows no `^[` escape sequences; the literal `*italic*` is
present in the file (non-TTY pass-through preserved).

**M — `NO_COLOR`.**
Run `NO_COLOR=1 headroom` and ask for a sentence with
`*italic*` emphasis. Expect: italic word emitted plain, no
escapes on screen.

**N — Ctrl+C mid-italic.**
Ask for a long reply that will contain italic spans; press
Ctrl+C mid-stream during a styled span. Expect: partial stream
retains styling already emitted; `[interrupted]` follows; no
dangling escape leaks into the subsequent prompt.

**O — Live-with-it window.**
After A–N pass, live on the branch for at least one real
conversation of normal use before merging. This is the
over-rendering check from the Impact surface — if `*emphasis*`
turns out to be so frequent in model output that scrollback
becomes visually busier than desired, back out before merge.

## Branch workflow

Single branch `italic`, one commit.

```
git checkout main
git checkout -b italic
# commit: add _ITALIC_RE + substitution line + tests
python -m pytest tests/ -x -q
# run manual smokes A–N
# live-with-it window (smoke O)
```

Rollback:
- **Misbehaves before merge:** `git checkout main`; branch
  stays for inspection.
- **Over-renders (smoke O fails):** same — don't merge.
- **Landed on `main` and regret it:** single-commit revert; no
  schema, config, or dependency changes to undo.

Don't merge to `main` until smokes A–N pass and smoke O has
confirmed the over-rendering concern is not real in lived use.

## Rollback

Detailed above. Key invariants:

- No save-file schema change.
- No config change.
- No dependency change.
- No HTTP/API change.
- Single-line addition + one-line split; revert is trivial.

## Alternatives considered (rejected)

- **Support `_italic_` underscores.** Collides with snake_case
  identifiers in prose (`the foo_bar_baz function`). Would need
  word-boundary guards and a separate ambiguity audit. Stars
  are the lived complaint; underscores are a separate plan if
  ever.
- **Run italic before bold.** Italic would eat one `*` of every
  `**bold**` pair (since `*` followed by a non-space letter
  satisfies the opener guard) and produce `*bold\x1b[3m*...*`-
  shaped garbage. Order is bold-first, pinned by tests.
- **Strip `*` without styling.** Loses the emphasis cue, same
  argument bold-headers rejected for `**`. If anyone wants
  noise-free-and-unstyled, that's a different plan.
- **Parse instead of regex-substitute.** Parser reintroduces
  the state-spread-across-the-streamer complexity the markdown-
  rip removed. Same line, regex, or literal — same contract as
  bold.
- **Always style on pipes (decision B from bold-headers).**
  Rejected there, rejected here for the same reason: pipes-as-
  text is the stronger default.

## Files that may need edits

- `headroom.py` — `_ITALIC_RE` at module scope, one substitution
  line in `_handle_line`.
- `tests/test_code_block_streamer.py` — italic cases (TTY + non-
  TTY + `NO_COLOR` + wrap correctness + ordering with bold).
- `plans/roadmap.md` — note `italic` as in-flight, update on
  ship.

No changes to `config.example.json`, `README.md`, save schema,
or any other plan doc.
