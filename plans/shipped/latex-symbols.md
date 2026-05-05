# Inline LaTeX symbols (category 5 only)

> **Status: planned on `latex-symbols`.** Drafted 2026-04-21 after
> observing the model emit `$\rightarrow$` literally in prose
> (e.g., "Eye $\rightarrow$ Eye $\rightarrow$ Mouth"). Scoped to
> the model's own category 5 — relational / mapping symbols that
> render cleanly as Unicode in a monospace terminal. Categories
> 1–4 (equations, statistics, set theory with structure, matrices)
> explicitly stay as raw LaTeX; partial rendering there would be
> worse than the current behavior.

## Why

The model uses LaTeX in five documented situations (confirmed by
asking it directly). Four require 2-D typesetting (fractions,
radicals, matrices, subscripts/superscripts) and have no faithful
monospace rendering — leaving them raw is the least-bad option in a
terminal. Category 5 is different: `$\rightarrow$`, `$\text{A}
\rightarrow \text{B}$`, quantifier arrows. These resolve to a single
Unicode glyph (`→`) that reads better than the raw LaTeX in every
case.

The lived complaint is specifically category 5. Fixing it is a
narrow visual win with a bounded symbol table. Doing more invites
half-rendered equations, which is worse than untouched LaTeX.

## Approach

Single commit on `latex-symbols`. One new substitution pass in
`_handle_line` (prose path, TTY only), plus a small extension to
`_safe_partial_len` for the streaming boundary.

### The substitution

Module-level additions alongside `_HEADER_RE` / `_BOLD_RE`
([headroom.py:96](headroom.py:96)):

```python
_LATEX_SPAN_RE = re.compile(r"\$([^$\n]+?)\$")
_LATEX_TEXT_RE = re.compile(r"\\text\{([^{}]*)\}")
_LATEX_SYMBOLS = {
    r"\to":            "→",
    r"\rightarrow":    "→",
    r"\leftarrow":     "←",
    r"\leftrightarrow": "↔",
    r"\Rightarrow":    "⇒",
    r"\Leftarrow":     "⇐",
    r"\Leftrightarrow": "⇔",
    r"\mapsto":        "↦",
}
# Structural-math markers. Presence of any one → leave the span raw.
_LATEX_SKIP_MARKERS = (
    r"\frac", r"\sqrt", r"\begin", r"\displaystyle",
    r"\sum", r"\int", r"\prod", r"\lim",
    r"\mathbb", r"\mathcal", r"\mathrm",
    "^", "_",
)
```

And a substitution function:

```python
def _latex_replace(match: re.Match) -> str:
    body = match.group(1)
    # Gate 1: must contain a backslash command. Kills "$5 and $10".
    if "\\" not in body:
        return match.group(0)
    # Gate 2: skip structural math. Kills "$x = \frac{1}{2}$" etc.
    if any(marker in body for marker in _LATEX_SKIP_MARKERS):
        return match.group(0)
    # Strip \text{...} wrappers (model pairs them with arrows).
    out = _LATEX_TEXT_RE.sub(r"\1", body)
    # Replace known commands, longest first (so \Leftrightarrow before \Leftarrow).
    for cmd in sorted(_LATEX_SYMBOLS, key=len, reverse=True):
        out = out.replace(cmd, _LATEX_SYMBOLS[cmd])
    # Gate 3: if any `\` remains, we didn't fully resolve the span. Bail.
    if "\\" in out:
        return match.group(0)
    return out
```

Three gates mean the function is conservative: unless the span
matches *and* all commands inside are known *and* nothing
structural is present, pass through untouched. "Leave it raw" is
always safer than half-rendered.

Integration in `_handle_line` ([headroom.py:424](headroom.py:424)):

```python
if self._wrap_enabled:
    text = _LATEX_SPAN_RE.sub(_latex_replace, line)
    text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", text) + ("\n" if terminated else "")
else:
    text = line + ("\n" if terminated else "")
```

LaTeX pass runs before bold so that `**$\rightarrow$**` (unlikely
but possible) still gets both applied.

### The streaming boundary

This is the concern that drove the plan. `feed()` emits partial
prose word-by-word before `_handle_line` sees the complete line.
Without guarding, `$\rightarrow` could stream out before `$`
arrives, and we'd emit raw LaTeX that we can't retract.

`_safe_partial_len` ([headroom.py:352](headroom.py:352)) already
holds back `**` spans and trailing lone `*`. Add two parallel
cases:

```python
def _safe_partial_len(self, s: str) -> int:
    if not self._wrap_enabled:
        return len(s)
    # Header candidate: `#` at a fresh visible line start.
    if self._col == 0 and not self._word_buf and s.startswith("#"):
        return 0
    # Hold from earliest withholding marker.
    candidates = [len(s)]
    # Bold: from the first `**` onward.
    i = s.find("**")
    if i >= 0:
        candidates.append(i)
    # Trailing lone `*` might grow into `**`.
    if s.endswith("*"):
        candidates.append(len(s) - 1)
    # LaTeX span: from `$\` onward.
    i = s.find("$\\")
    if i >= 0:
        candidates.append(i)
    # Trailing `$` might grow into `$\`.
    if s.endswith("$"):
        candidates.append(len(s) - 1)
    return min(candidates)
```

The hold is bounded: at `\n`, `feed()` routes the full line through
`_handle_line` and the substitution either fires or doesn't. If
the span never closes on one line, the line streams out literally
— same outcome as today.

Plain `$` followed by anything other than `\` (prices, shell vars)
is *not* held. Only `$\` triggers the hold, which matches the
category-5 shape.

## Impact surface

Scope is small: one file edited, one file of tests.

- **`_handle_line`** ([headroom.py:401](headroom.py:401)) — one new
  regex pass before the existing bold pass on the prose path. TTY
  only; non-TTY stays pass-through. Code blocks are already
  captured upstream.
- **`_safe_partial_len`** ([headroom.py:352](headroom.py:352)) —
  two additional hold cases, composed via `min()` over candidates.
  Existing bold/header/star logic is unchanged in intent; I'm
  reshaping the function so holds compose rather than
  short-circuit. Risk: subtle behavior change in the existing bold
  path. Mitigation: existing tests
  (`test_bold_list_item_not_held`, `test_full_bold_list_item_in_prose`)
  pin the bold hold/release boundaries and must stay green.
- **`_could_be_fence`** ([headroom.py:371](headroom.py:371)) — no
  change. `$` and `\` aren't fence characters.
- **Header path** ([headroom.py:414](headroom.py:414)) — headers
  emit `m.group(2)` directly without bold/latex processing.
  Unchanged. If a header ever contains `$\rightarrow$`, it stays
  raw. Accepted: headers containing LaTeX are vanishingly rare.
- **Code blocks** — untouched. `_in_code` branch doesn't reach the
  prose styling path.
- **`/copy` and save/load** — orthogonal. `assistant_content` on
  disk is raw model output; `/copy` returns raw code blocks.
  Neither intersects the new substitution.
- **Non-TTY / pipes** — `_wrap_enabled` is False, so the new
  substitution is skipped. Pipes receive raw LaTeX, matching the
  existing "plain text on pipes" contract.
- **`NO_COLOR`** — the substitution emits only Unicode, no ANSI
  escapes, so `NO_COLOR` is irrelevant. Arrows render the same
  under `NO_COLOR=1`.
- **Wrap math** — Unicode arrows (`→`, `←`, etc.) are single
  east-asian-narrow glyphs. `_display_width` counts them as 1 cell,
  matching their actual width. No ANSI escapes injected, so
  commit 1 of `bold-headers` (escape-aware `_display_width`) isn't
  relevant here.

## Changes

1. **Add module-level constants** below `_BOLD_RE` at
   [headroom.py:97](headroom.py:97):
   - `_LATEX_SPAN_RE` (non-greedy `$...$`, no `$` or `\n` inside).
   - `_LATEX_TEXT_RE` (`\text{...}` with no nested braces).
   - `_LATEX_SYMBOLS` dict (8 entries: arrows, Rightarrow variants,
     mapsto).
   - `_LATEX_SKIP_MARKERS` tuple (structural-math flags).

2. **Add module-level `_latex_replace(match)`** adjacent to the
   constants. Three gates (backslash required, skip markers absent,
   all commands resolved), then the substitution. Returns the
   original match text on any gate failure.

3. **Wire into `_handle_line`** at
   [headroom.py:424](headroom.py:424). One line before the existing
   bold `re.sub`:

   ```python
   if self._wrap_enabled:
       text = _LATEX_SPAN_RE.sub(_latex_replace, line)
       text = _BOLD_RE.sub(f"{BOLD}\\1{RESET}", text) + ("\n" if terminated else "")
   ```

4. **Reshape `_safe_partial_len`** at
   [headroom.py:352](headroom.py:352) to a `min()`-over-candidates
   form. Add two candidates: `s.find("$\\")` and trailing `$`.
   Existing bold/star/header cases preserved.

5. **Unit tests** — add to `tests/test_code_block_streamer.py`
   alongside the existing `TestHeaders` / `TestBold` classes. See
   Testing below for the exhaustive list.

## Done when

- `$\rightarrow$` in prose renders as `→`.
- `$\text{Eye} \rightarrow \text{Mouth}$` renders as `Eye → Mouth`.
- `$x = \frac{1}{2}$` stays literal (skip marker triggered).
- `$\sum_{i=0}^n$` stays literal (skip marker + `^`/`_`).
- `$\begin{pmatrix}a & b\end{pmatrix}$` stays literal.
- `$5 and $10` stays literal (no backslash in body).
- `$$x^2$$` (display math) stays literal (empty span regex doesn't
  match the outer `$$`).
- Char-by-char feed of `"$\\rightarrow$"` emits `→` exactly once,
  never partial LaTeX.
- Split feed `["$", "\\rightarrow$"]` emits `→`.
- Split feed `["$\\rig", "htarrow$"]` emits `→`.
- Unknown command `$\unknowncmd$` stays literal (gate 3 trips).
- Non-TTY streamer passes `$\rightarrow$` through literally.
- LaTeX inside a fenced code block stays literal (not the prose
  path).
- Bold + LaTeX on the same line both render:
  `**Hello** $\rightarrow$ world` → bold "Hello" then "→ world".
- Existing tests
  (`test_bold_list_item_not_held`, `test_full_bold_list_item_in_prose`,
  header tests, wrap tests) all still green.
- `python -m pytest tests/ -x -q` green.

## Testing

### Unit tests

New `TestLatexSymbols` class in
`tests/test_code_block_streamer.py`:

- `test_rightarrow_converts` — `$\rightarrow$\n` → `→\n`.
- `test_to_converts` — `$\to$\n` → `→\n`.
- `test_leftarrow_converts` — `$\leftarrow$\n` → `←\n`.
- `test_rightarrow_capital` — `$\Rightarrow$\n` → `⇒\n`.
- `test_mapsto_converts` — `$\mapsto$\n` → `↦\n`.
- `test_text_wrapper_stripped` — `$\text{Eye} \rightarrow \text{Mouth}$`
  → `Eye → Mouth`.
- `test_triangle_gaze` — `$\text{Eye} \rightarrow \text{Eye}
  \rightarrow \text{Mouth} \rightarrow \text{Eye}$` → the full
  4-node chain.
- `test_multiple_arrows_one_span` — `$A \to B \to C$` → `A → B → C`.
- `test_inside_prose` — `First $\rightarrow$ second.\n` →
  `First → second.\n`.
- `test_equation_not_touched` — `$x = \frac{1}{2}$\n` → literal.
- `test_sum_not_touched` — `$\sum_{i=0}^n i$\n` → literal
  (both `\sum` and `_`/`^` trigger skip).
- `test_matrix_not_touched` —
  `$\begin{pmatrix}a & b\end{pmatrix}$\n` → literal.
- `test_mathbb_not_touched` — `$\forall x \in \mathbb{R}$\n` →
  literal (`\mathbb` marker; also `\forall`/`\in` aren't in our
  table so gate 3 would trip anyway).
- `test_unknown_command_not_touched` — `$\unknowncmd$\n` → literal
  (gate 3: backslash remains after substitution).
- `test_price_not_touched` — `Cost is $5 and $10.\n` → literal
  (gate 1: no backslash in body).
- `test_shell_var_not_touched` — `Use $PATH to find it.\n` →
  literal (gate 1).
- `test_display_math_untouched` — `$$x + y$$\n` → literal
  (the span regex matches `$x + y$` with no leading/trailing `$`
  left, but body has no backslash; gate 1 trips; outer `$` pair
  stays).
- `test_streaming_char_by_char` — feed
  `list("$\\rightarrow$\n")` one char at a time, expect a single
  `→\n` in output and no intermediate `$` or `\r`.
- `test_streaming_split_after_dollar` —
  `["$", "\\rightarrow$", "\n"]` → `→\n`.
- `test_streaming_split_mid_command` —
  `["$\\rig", "htarrow$\n"]` → `→\n`.
- `test_streaming_dollar_then_not_latex` —
  `["cost $", "5 today\n"]` → `cost $5 today\n`. Verifies the
  `$`-hold releases when the next char isn't `\`.
- `test_non_tty_literal` — default streamer, `$\rightarrow$\n` →
  literal (pipes get raw).
- `test_inside_code_block_literal` —
  `["```\n", "$\\rightarrow$\n", "```\n"]` → block captured with
  LaTeX intact; no `→` in prose.
- `test_bold_and_latex_same_line` —
  `**Eye** $\rightarrow$ **Mouth**\n` → both bold spans + arrow.
- `test_unclosed_dollar_emits_literal` —
  `["a $\\rightarrow with no close\n"]` → literal on that line.
- `test_two_spans_one_line` —
  `$\rightarrow$ and $\leftarrow$\n` → `→ and ←\n`.

Existing tests must stay green, specifically:
- `test_bold_list_item_not_held` — the `_safe_partial_len` reshape
  must not regress bold-list partial emission.
- `test_full_bold_list_item_in_prose` — same.
- Header / bold / wrap / fence tests — unchanged behavior expected.

Run `python -m pytest tests/ -x -q` between each logical edit.

### Manual smoke prompts

Run after unit tests pass. Send these to the model via a normal
`headroom` session on the branch:

1. `Describe a simple state machine with three states using arrow
   notation.`
   → Arrows render as `→`. No visible `$\rightarrow$`.

2. `Show me the triangle gaze pattern: Eye to Eye to Mouth to Eye.
   Use LaTeX.`
   → Reproduces the original bug input. Should render as
   `Eye → Eye → Mouth → Eye` (or similar).

3. `Derive the quadratic formula step by step and show the final
   form.`
   → Raw LaTeX visible for the formula (fractions, radicals).
   Arrows in prose, if any, render as `→`. **Critically: nothing
   mid-equation gets converted.** If you see a fraction with some
   symbols replaced and others not, the skip heuristic has a hole.

4. `Explain forall and exists with examples involving the real
   numbers. Use LaTeX.`
   → `$\forall$`, `$\exists$`, `$\in$`, `$\mathbb{R}$` stay raw
   (not in our table + `\mathbb` skip marker). Any relational
   arrows convert.

5. `Give me a 2x2 matrix example in LaTeX.`
   → Matrix span stays entirely raw (`\begin` skip marker).

6. `Write a short paragraph containing the price $5.99 and the
   variable $PATH.`
   → Both stay literal (no backslash in the `$...$` body, gate 1
   trips).

7. **Boundary stress:** open the model with a slow-streaming
   setting if available, or just trust that real streaming breaks
   tokens mid-command; send a prompt that forces many arrows in one
   response (prompt 2 above repeated). Watch for any flash of `$`
   or `\rightarrow` before the arrow glyph appears. There should
   be none — the hold should swallow the partial state.

If prompt 3 or 5 shows any partial conversion inside an equation,
tighten `_LATEX_SKIP_MARKERS` and add a regression test. If prompt
7 shows intermittent `$` flashes, the `_safe_partial_len` hold has
a hole — add the offending sequence as a char-by-char unit test
and fix.

## Branch workflow

Single branch `latex-symbols`, one commit.

```
git checkout main
git checkout -b latex-symbols
# one commit: constants + _latex_replace + _handle_line wiring
#             + _safe_partial_len reshape + tests
```

Rollback:
- **Tests fail or smoke reveals a hole:** iterate on the branch.
- **Landed on main and regret:** `git revert <sha>`. No schema,
  config, or dependency changes to undo.

Don't merge to `main` until all seven manual smoke prompts pass.

## Rollback

Key invariants preserved (nothing to undo at the data layer):
- No save-file schema change.
- No config change.
- No dependency change.
- No HTTP/API change.
- No changes to `/copy`, `/save`, `/load`, `assistant_content`
  on disk.

## Alternatives considered (rejected)

- **Render the full LaTeX set (categories 1–5).** Fractions,
  radicals, matrices require 2-D typesetting that monospace
  terminals can't faithfully represent. Partial rendering would
  leave visibly broken equations, which is worse than raw LaTeX
  that the user can read or paste elsewhere. Scope explicitly
  stops at category 5.
- **Prompt the model to avoid LaTeX via a system prompt.** Would
  fix category 5 at the source but would also suppress categories
  1–4 where raw LaTeX is the best available terminal
  representation. Also requires introducing a system-prompt surface
  that doesn't exist today.
- **Strip `$` pairs unconditionally.** Would break the model's own
  "raw LaTeX for equations" fallback that's actively useful for
  categories 1–4.
- **Greedy `$...$` regex.** Would span across prose containing
  multiple `$`s (prices, shell vars). Non-greedy + `\` gate is the
  right shape.
- **Handle display math `$$...$$`.** Only used for categories 1–4
  (the shape that *needs* display). Conversion would be the same
  half-rendering trap. Let it stay raw.
- **Convert `\forall`, `\exists`, `\in`, `\cap`, `\alpha`, etc.**
  (category 3 symbols). Individually each converts fine to
  Unicode, but they usually appear *inside* equation-like
  structures where the surrounding 2-D bits stay raw — mixed
  rendering looks worse than either extreme. Park until someone
  reports category 3 prose specifically.
- **Apply substitution inside headers.** Vanishingly rare; headers
  containing `$\rightarrow$` can stay raw without anyone noticing.
  Saves a branch in the header path.

## Files that may need edits

- `headroom.py` — four new module-level constants, one new
  module-level function (`_latex_replace`), two-line change to
  `_handle_line`, reshape of `_safe_partial_len`.
- `tests/test_code_block_streamer.py` — new `TestLatexSymbols`
  class with ~20 cases.
- `plans/roadmap.md` — note `latex-symbols` as in-flight; update
  on ship to point at `plans/shipped/latex-symbols.md`.

No changes to `config.example.json`, `README.md`, save schema, or
any other plan doc.
