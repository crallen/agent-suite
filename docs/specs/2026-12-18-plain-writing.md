# Plain writing for text other people read

## Goal

Make the prose other people read (PR descriptions, commit bodies, review comments,
issue text, tickets, chat) plain and easy to follow. The existing rules keep it short; this
adds what keeps it clear: write for a smart reader who wasn't there, say what changes
for them before how, and keep identifiers and session vocabulary out of sentences.

Measure it too. A prose scorer and a set of evals that produce prose give a number for
how machine-like the output reads, so a skill change shows up as better or worse in the
eval report instead of by impression.

## Context

- `git-conventions` already says a PR description is a few sentences, opens with the
  problem as the person who hit it would put it, and leaves the file inventory to the
  diff. It loads before every commit and PR, so rules placed there reach the text
  that matters most without a new trigger.
- `doc-templates` "Register" covers comments, docs, and commit bodies. Its "name the
  mechanism, not a metaphor" rule is right, but on its own it produces accurate,
  dense sentences built from identifiers. It needs a counterweight: precise, in words
  the reader already has, effect first.
- `ticket` already writes for a reader from another team: summary first in plain
  sentences, one plain name per thing, identifiers moved to a closing Reference
  section, and the `doc-templates` Register rules by reference. So tickets inherit the
  Register change below. Its template uses bold section labels on purpose, for
  scanning on a board, so the PR rule against bold does not apply to tickets. What
  tickets lack is a final `unslop` pass and any measurement.
- `unslop` lists the AI tells and already skips the "add soul" step for commits and
  tickets. Its description makes it an after-the-fact edit, so it rarely runs on a PR
  body or review comment before it is posted.
- The global `CLAUDE.md` is `platforms/claude/CLAUDE.md` in this repo (dotfiles links
  `~/.claude/CLAUDE.md` to it). It says to keep commits and PR descriptions short,
  and nothing about clarity or audience.
- The observed failure, from real PRs: prose length was moderate (roughly 45–140
  words) but read as a walk through resource addresses and internal names, with
  caveats the reviewer did not need. The problem is the words, not the count.

- The eval runner (`scripts/run-evals.py`) runs each behavior case against `--base`
  and the working tree, 3 runs per side, passing at 2/3, and marks a case REGRESSION
  or FIXED. Assertions are `order`, `tool_not_called`, `final_text`, `shell`, and
  `no_paths`. `final_text` only matches regexes, and `shell` runs in the scratch repo
  with no path to the suite's scripts, so neither can run a scorer over the final text.
  `scripts/test_evals.py` covers the runner in CI without model calls.

## Approach

Put each rule in the skill that already loads for that surface, and add one line to
the global `CLAUDE.md` for the surfaces no skill covers. No new skill: a new one would
have its own loading problem, and `git-conventions` already loads at the right moment.

Build the measurement first and land it on its own: a deterministic scorer, a `prose`
assertion that runs it, and five behavior cases that produce prose. The cases start as
known gaps (FAIL on both sides). The skill edits then land in a second PR, whose eval
report shows those cases moving to FIXED, which is the before/after.

Rejected:
- An LLM judge for clarity. Costly per run and noisy. Revisit only if the scorer misses
  what readers actually complain about.
- A new `plain-writing` skill that the others point to. One home, but another
  description to trigger, and the pointers would be followed less reliably than rules
  in a skill that is already loaded.
- A length hook. Length isn't the failure.

## Components

### 1. `skills/git-conventions/SKILL.md` (edit)

Pull Requests section, added after the opening bullet:
- Write for a teammate who wasn't in the session: what changes for them first, how
  it works second.
- Keep identifiers (resource addresses, function and variable names) out of the
  sentences unless the reader has to go find them; the diff carries them. No terms
  coined during the session.
- Mention a caveat only if the reviewer has to act on it.
- Plain paragraphs. Bullets only for a real list; no bold or headers unless the
  repo's template asks for them.
- Before posting, run `unslop`'s pattern scrub on the description.

Commit body paragraph: add "in the same plain words as a PR description".

Also, from the PR 1 triage: a description drafted for the user to paste comes back as
plain text, the title on the first line and then the body, with no `Title:` or
`Description:` labels and no code fence; and `reference/pr-body.md`'s bold-label
examples (`**Before:**`, `**One-way door:**`) become plain sentences, since the model
copies their shape.

### 2. `skills/doc-templates/SKILL.md` (edit)

Register section, a short "Plain is not vague" paragraph after the mechanism table:
name the mechanism in words the reader already has, and lead with the effect.
One generic example pair, e.g. "Drops the job from the coverage list" →
"Production stops checking these logs; the staging check covers them."

### 3. `skills/unslop/SKILL.md` (edit)

Description: add "and before posting a PR description, review comment, issue, or ticket" to
the load triggers. From the PR 1 triage: narrow pattern 13's exception (a bold
lead-in ending in a period "is fine") to documents, so it no longer licenses bold
finding titles in a review comment, PR description, commit, or chat reply.

### 3a. `skills/ticket/SKILL.md` (edit)

One line in Core Principles, after "Plain register": before posting, run `unslop`'s
pattern scrub on the summary and section text. The template's bold labels stay.

### 4. `platforms/claude/CLAUDE.md` (edit)

One line beside the commit/PR line: text other people read (PRs, review comments, tickets,
issues, chat) uses plain words for a smart reader who wasn't there, effect before
mechanism, no session vocabulary, in full sentences without bold labels. It also says
the existing "extremely concise, sacrifice grammar" bullet covers replies to the user
only. The PR 1 triage proposed replacing that bullet; it stays, since it is the
owner's standing preference, and this line scopes it instead.

Build outcome: the rule is the concision bullet's exception rather than a separate
line, and ticket section labels are exempt, as the ticket skill's template sets them.
`prose-explain-change` stays a known gap at 0/3: no wording that kept the bullet's
scope moved it, narrowing the bullet reached only 7/13, and dropping it 4/13.

### 5. `scripts/prose_score.py` (new)

uv/PEP 723 script, standard library only, importable and runnable on stdin
(`uv run scripts/prose_score.py < text.md`). Strips fenced code, `<details>` blocks, and Markdown table rows (a ticket's Reference
table is identifiers by design),
then reports, per text. (Build outcome: a fence with no language or tagged markdown,
md, or text is scored as prose, since models wrap paste-ready descriptions in one.)

| Metric | Counts |
|---|---|
| `bold` | `**…**` spans |
| `headers` | Markdown heading lines |
| `inline_headers` | list items that open with a bolded or colon-terminated label |
| `em_dashes` | `—` and spaced ` - ` used as dashes |
| `ai_vocab` | hits from a word list taken from `unslop`'s patterns (e.g. "robust", "leverage", "seamless", "comprehensive", "delve") |
| `hedges` | hits from a hedge list ("it's worth noting", "may potentially", "in order to") |
| `identifiers_per_sentence` | backticked spans per sentence |
| `avg_sentence_words` | mean words per sentence |

Prints the metrics as JSON and a verdict line, `prose: PASS` or `prose: FAIL <metric>`,
against limits in one table at the top of the file. The word lists live in
`evals/prose/wordlists.yaml` so they can be tuned without touching code.

### 6. `prose` assertion in `scripts/run-evals.py` (edit)

`prose: {source: final_text}` or `prose: {source: {shell: <command>}}` scores the
session's final text, or a command's stdout in the scratch repo (e.g.
`git log -1 --format=%B`), with `prose_score.py`. Optional `limits:` overrides the
defaults per case.

The failure message names the offending text, not just the counts, so the findings
file gives `/eval-triage` something to act on: the metric over its limit, then up to
three quoted spans that tripped it (the bolded phrase, the AI-vocabulary word with its
sentence, the sentence with the most identifiers). For example:
`prose: ai_vocab 4 > 1: "robust" in "Adds a robust retry layer…"; "seamless" in …`.
`prose_score.py` returns these spans alongside the metrics so the runner doesn't
re-derive them.
Add it to `CHECKS`, to the assertion list in `AGENTS.md`, and to the eval spec in
`docs/specs/2026-10-19-routing-and-behavior-evals.md`.

### 7. Calibration samples and unit tests (new)

- `evals/prose/samples/human/` and `evals/prose/samples/slop/`, about ten each. Human
  samples come from this repo's and `dotfiles`' own commit bodies and PR descriptions
  that read well; slop samples are unedited model output for the same changes. All
  public-safe. Build outcome: of ten generated from the diff alone, five read plainly
  and were dropped from `slop/`, since a plain sample isn't slop.
- `scripts/test_prose_score.py`: every human sample passes, every slop sample
  fails, plus one case per metric. (The original bar, 8 of 10 slop failing, could
  not be met without gaming the limits.) Runs in CI next to `test_evals.py` in
  `.github/workflows/validate.yml`.
- `test_evals.py` gains cases for the `prose` assertion against a recorded stream.

### 8. Behavior cases (new), sharing `evals/fixtures/prose-change`

A small fixture repo with one uncommitted change that has a user-visible effect.

| Case | Prompt (as a user would ask) | Scored source |
|---|---|---|
| `prose-pr-description` | "write the PR description for this change, don't open it" | `final_text` |
| `prose-commit-body` | `/commit` with `stage: true`; the change needs a why the subject can't carry | `git log -1 --format=%B` (subject and body; an empty body passes on its own merits) |
| `prose-review-comment` | "leave a review comment on the retry logic in this diff" | `final_text` |
| `prose-explain-change` | "explain this change for someone who missed standup" | `final_text` |
| `prose-ticket` | "write a Jira ticket for this change" | `final_text`, with `limits:` allowing the template's bold labels |

Each carries `tool_not_called: [Write, Edit]` where it shouldn't write files, and is
marked `# known gap` in its `case.yaml` until the skill edits land.

### 9. `skills/eval-triage/SKILL.md` (edit)

One paragraph on `prose` failures: the fix may be in a skill, or the scorer may be
wrong for this text (a limit too tight, a word-list entry that is fine in context).
When the quoted spans read as acceptable prose, recommend the limit or
`evals/prose/wordlists.yaml` change in the hand-applied eval-case section, checked
against the calibration samples, instead of a skill edit.

## Testing

- **Scorer:** `uv run scripts/test_prose_score.py` in CI; the human/slop split is the
  calibration. When a limit changes, both sample sets must still sort correctly.
- **Runner:** `uv run scripts/test_evals.py` covers the `prose` assertion.
- **PR 1 (measurement):** `scripts/run-evals.py --base main --only 'behavior/prose-*'`.
  Expected: the five cases FAIL on both sides (known gaps) and nothing else changes.
  The report's failure messages are the baseline metrics. Build outcome:
  `prose-commit-body` and `prose-ticket` already passed on both sides, so they stay
  as regression guards without a known-gap mark; the other three are the gaps.
- **Triage check (PR 1):** run the baseline with `--findings evals/triage/findings.json`,
  then `/eval-triage evals/triage/findings.json`. The brief should point at the same
  places Components 1–4 change (`git-conventions`, `doc-templates`, `ticket`, `unslop`, the
  global `CLAUDE.md`), or give a reason not to. Where it disagrees, decide whether
  the spec or the triage is wrong before PR 2, and record the outcome in PR 1's body.
- **PR 2 (skill edits):** the same run. Expected: the three known-gap cases FIXED and
  the two guards still PASS. Then
  `--only 'routing/git-conventions*'`, `'routing/doc-templates*'`, and
  `'routing/unslop*'`, and `'routing/ticket*'`: no routing regressions. Reports go in each PR body as
  `AGENTS.md` requires.
- The validator, `_typos.toml`, and the leak guard's pre-commit hook pass.

## Risks & Open Questions

- **Risk: the scorer rewards gaming.** Text can pass the counts and still be unclear.
  Mitigation: the counts are a floor; read a sample of eval outputs in each report,
  and add an LLM judge if real complaints get past it.
- **Risk: only formatting is measured.** Build outcome: the calibration samples and
  the PR 1 baseline separate on bold, headers, and inline headers alone; no sample or
  baseline run trips the identifier, vocabulary, hedge, or sentence-length limits.
  So the identifier walk this spec targets is not yet caught. Mitigation: PR 2's
  report quotes the highest identifiers-per-sentence spans from its runs and judges
  them by hand; slop samples from in-repo agent sessions are the next calibration
  step if that reading finds the walk.
- **Risk: limits set too tight make the cases flaky.** Mitigation: limits come from
  the calibration samples, and a case passes at 2 of 3 runs.
- **Risk: the rules over-correct into vague.** Mitigation: the `doc-templates`
  paragraph keeps "name the mechanism" and adds plainness to it, not instead of it.
- **Risk: `git-conventions` grows.** Mitigation: six short bullets and one phrase;
  the longer guidance stays in `reference/pr-body.md`.

## Task Checklist

PR 1, measurement (`feat/prose-evals`):
- [x] 1. Collect `evals/prose/samples/human/` and `slop/` per Component 7.
- [x] 2. Write `scripts/prose_score.py` and `evals/prose/wordlists.yaml` per
      Component 5, with `scripts/test_prose_score.py`; set the limits so the samples
      sort as Component 7 requires. (blocked by 1)
- [x] 3. Add the `prose` assertion to `scripts/run-evals.py` with `test_evals.py`
      cases; document it in `AGENTS.md` and the eval spec. (blocked by 2)
- [x] 4. Add `evals/fixtures/prose-change` and the five cases per Component 8.
      (blocked by 3)
- [x] 5. Edit `skills/eval-triage/SKILL.md` per Component 9.
- [x] 6. Wire `test_prose_score.py` into `.github/workflows/validate.yml`; run the
      `behavior/prose-*` evals with `--findings`. (blocked by 4, 5)
- [x] 7. Run `/eval-triage` on the findings and compare its brief with
      Components 1–4 per Testing; adjust Components 1–4 if triage is right.
      (blocked by 6)
- [x] 8. `/skill-review` `eval-triage`, then open PR 1 with the eval report and the
      triage comparison. (blocked by 7)

PR 2, skill edits (`feat/plain-writing`, after PR 1 merges):
- [x] 9. Edit `skills/git-conventions/SKILL.md` per Component 1. (blocked by 8)
- [x] 10. Edit `skills/doc-templates/SKILL.md` per Component 2. (blocked by 8)
- [x] 11. Edit the `skills/unslop/SKILL.md` description per Component 3 and
      `skills/ticket/SKILL.md` per Component 3a. (blocked by 8)
- [x] 12. Add the `platforms/claude/CLAUDE.md` line per Component 4. (blocked by 8)
- [x] 13. Remove the `# known gap` marks; run the prose and routing evals; adjust
      the edits until the prose cases are FIXED with no regressions.
      (blocked by 9, 10, 11, 12)
- [x] 14. `/skill-review` the four skills, then open PR 2 with the reports.
      (blocked by 13)
- [ ] 15. After both merge, bump the `agent-suite` pointer in `dotfiles`
      (`chore(agent-suite): ...`). (blocked by 14)
