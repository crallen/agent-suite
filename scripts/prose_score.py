#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Score prose for the tells of machine-written text and check it against limits.

    uv run scripts/prose_score.py < text.md

Prints the metrics as JSON, then `prose: PASS` or `prose: FAIL <metric>, ...`.
For each failing metric, stderr gets the value, its limit, and up to three
quoted spans that tripped it. Exit status: 0 on PASS, 1 on FAIL.

Fenced code, <details> blocks, and Markdown table rows are not scored: they
hold identifiers by design. A fence with no language, or tagged markdown, md, or
text, is scored: models wrap paste-ready prose in one. The word lists live in evals/prose/wordlists.yaml.

For other scripts (the eval runner's `prose` assertion):

    result = prose_score.score(text)           # .metrics and .spans per metric
    names = prose_score.failed(result, limits) # metrics over their limit, or []
    prose_score.explain(result, name, limits)  # 'bold 4 > 0: "one"; "two"; ...'

`limits` overrides single entries of LIMITS and may be omitted.

Standard library only, so the word-list file is read as a small YAML subset.
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

WORDLISTS = Path(__file__).resolve().parent.parent / "evals" / "prose" / "wordlists.yaml"

# A metric fails when its value is greater than its limit. The values come from
# the calibration samples in evals/prose/samples/, where every human sample must
# pass; "human max" below is the highest value among them.
LIMITS: dict[str, float] = {
    "bold": 0,                        # human max 0; plain paragraphs need none
    "headers": 0,                     # human max 0
    "inline_headers": 0,              # human max 0
    "em_dashes": 2,                   # human max 2: a parenthetical pair, or an `evals: n/a —` line
    "ai_vocab": 1,                    # human max 0; one stray word is weak evidence, two are a pattern
    "hedges": 1,                      # human max 0; same reasoning as ai_vocab
    "identifiers_per_sentence": 1.5,  # human max 1.33 (pr-2)
    "avg_sentence_words": 30,         # human max 26 (a commit body), with room for one long sentence
}

QUOTE_CHARS = 80
SPANS_SHOWN = 3


@dataclass(frozen=True)
class Span:
    """A piece of text that tripped a metric, with its sentence or a count."""

    quote: str
    sentence: str | None = None
    note: str | None = None

    def __str__(self) -> str:
        out = f'"{_clip(self.quote)}"'
        if self.sentence is not None:
            out += f' in "{_clip(self.sentence)}"'
        if self.note is not None:
            out += f" ({self.note})"
        return out


@dataclass(frozen=True)
class Score:
    metrics: dict[str, float]
    spans: dict[str, list[Span]]


def _clip(text: str) -> str:
    return text if len(text) <= QUOTE_CHARS else text[:QUOTE_CHARS - 1].rstrip() + "…"


# --- word lists ---------------------------------------------------------------

def load_wordlists(path: Path = WORDLISTS) -> dict[str, list[str]]:
    """Read top-level keys holding `- item` lists; anything else is an error."""
    lists: dict[str, list[str]] = {}
    key = None
    for number, line in enumerate(path.read_text().splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if match := re.fullmatch(r"([a-z_]+):", line):
            key = match[1]
            lists[key] = []
        elif key and (match := re.fullmatch(r"\s+- (\S.*)", line)):
            lists[key].append(match[1].strip().lower())
        else:
            raise ValueError(f"{path.name} line {number}: expected `key:`, "
                             f"`  - item`, or a comment, got {line!r}")
    for required in ("ai_vocab", "hedges"):
        if not lists.get(required):
            raise ValueError(f"{path.name}: the `{required}` list is missing or empty")
    return lists


@functools.cache
def _default_patterns() -> tuple[re.Pattern, re.Pattern]:
    lists = load_wordlists()
    return _word_pattern(lists["ai_vocab"]), _word_pattern(lists["hedges"])


def _word_pattern(entries: list[str]) -> re.Pattern:
    def form(entry: str) -> str:
        escaped = re.escape(entry)
        if entry.endswith("e"):
            return f"(?:{escaped}(?:s|d|ly)?|{re.escape(entry[:-1])}ing)"
        return f"{escaped}(?:s|es|ed|ly)?"
    # Longest first, so an entry beats a shorter one it contains.
    alternatives = "|".join(form(e) for e in sorted(entries, key=len, reverse=True))
    return re.compile(rf"(?<![\w-])(?:{alternatives})(?![\w-])", re.IGNORECASE)


# --- text to blocks and sentences -----------------------------------------------

CODE = "\x00"  # brackets a placeholder for one inline code span
FENCE = re.compile(r"\s*(```|~~~)\s*([\w+-]*)")
PROSE_FENCES = {"", "markdown", "md", "text"}
DETAILS = re.compile(r"<details\b.*?</details>", re.IGNORECASE | re.DOTALL)
INLINE_CODE = re.compile(r"(`+)([^\n]+?)\1")
HEADING = re.compile(r" {0,3}#{1,6}\s")
QUOTE = re.compile(r" {0,3}(?:> ?)+")
LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+")
SENTENCE_END = re.compile(rf"([.!?][\"')\]]*)\s+(?=[A-Z0-9{CODE}\"'(\[*_])")
BOLD = re.compile(r"\*\*(.+?)\*\*")
BOLD_LABEL = re.compile(r"\*\*[^*]+\*\*")
COLON_LABEL = re.compile(r"([^:]+):(?:\s|$)")
LABEL_WORDS = 4
DASH = re.compile(r"—|(?<=\S) - (?=\S)")
CURLY = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


@dataclass
class _Block:
    kind: str  # "heading", "item", or "paragraph"
    text: str


def _visible_lines(text: str) -> list[str]:
    """Drop details blocks, code fences, table rows, and blockquote markers.

    A prose fence (see PROSE_FENCES) loses only its delimiter lines.
    """
    lines: list[str] = []
    fence, is_code = None, False  # the open fence's delimiter, and whether it is code
    for line in DETAILS.sub("", text).splitlines():
        if quote := QUOTE.match(line):
            line = line[quote.end():]
        if match := FENCE.match(line):
            if fence is None:
                fence, is_code = match[1], match[2].lower() not in PROSE_FENCES
                continue
            if match[1] == fence and not match[2]:
                fence, is_code = None, False
                continue
        if not is_code and not line.lstrip().startswith("|"):
            lines.append(line)
    return lines


def _blocks(lines: list[str]) -> list[_Block]:
    """Group lines into headings, list items, and paragraphs; wrapped lines join."""
    blocks: list[_Block] = []
    current: _Block | None = None
    for line in lines:
        if not line.strip():
            current = None
        elif HEADING.match(line):
            blocks.append(_Block("heading", line.strip()))
            current = None
        elif match := LIST_ITEM.match(line):
            current = _Block("item", line[match.end():].strip())
            blocks.append(current)
        elif current is not None:
            current.text += " " + line.strip()
        else:
            current = _Block("paragraph", line.strip())
            blocks.append(current)
    return blocks


def _sentences(text: str) -> list[str]:
    out, start = [], 0
    for match in SENTENCE_END.finditer(text):
        out.append(text[start:match.end(1)])
        start = match.end()
    out.append(text[start:])
    return [s.strip() for s in out if s.strip()]


def _words(sentence: str) -> int:
    return sum(1 for token in sentence.split() if re.search(r"\w", token) or CODE in token)


# --- scoring --------------------------------------------------------------------

def score(text: str, wordlists: dict[str, list[str]] | None = None) -> Score:
    """Measure `text`; each metric's spans quote what raised it, worst first."""
    if wordlists is None:
        vocab, hedges = _default_patterns()
    else:
        vocab, hedges = _word_pattern(wordlists["ai_vocab"]), _word_pattern(wordlists["hedges"])

    codes: list[str] = []

    def protect(match: re.Match) -> str:
        codes.append(match[0])
        return f"{CODE}{len(codes) - 1}{CODE}"

    def restore(s: str) -> str:
        return re.sub(rf"{CODE}(\d+){CODE}", lambda m: codes[int(m[1])], s)

    visible = INLINE_CODE.sub(protect, "\n".join(_visible_lines(text.translate(CURLY))))
    blocks = _blocks(visible.splitlines())
    sentences = [s for block in blocks for s in _sentences(block.text)]

    spans: dict[str, list[Span]] = {name: [] for name in LIMITS}
    counts = dict.fromkeys(LIMITS, 0)

    for block in blocks:
        for match in BOLD.finditer(block.text):
            spans["bold"].append(Span(restore(match[1])))
        if block.kind == "heading":
            spans["headers"].append(Span(restore(block.text)))
        if block.kind == "item" and _opens_with_label(block.text):
            spans["inline_headers"].append(Span(restore(block.text)))

    for sentence in sentences:
        if dashes := len(DASH.findall(sentence)):
            counts["em_dashes"] += dashes
            spans["em_dashes"].append(Span(restore(sentence)))
        for name, pattern in (("ai_vocab", vocab), ("hedges", hedges)):
            for match in pattern.finditer(sentence):
                spans[name].append(Span(match[0], restore(sentence)))

    for name in ("bold", "headers", "inline_headers", "ai_vocab", "hedges"):
        counts[name] = len(spans[name])

    identifiers = [(s.count(CODE) // 2, s) for s in sentences]
    words = [(_words(s), s) for s in sentences]
    if sentences:
        counts["identifiers_per_sentence"] = round(sum(n for n, _ in identifiers) / len(sentences), 2)
        counts["avg_sentence_words"] = round(sum(n for n, _ in words) / len(sentences), 2)
    spans["identifiers_per_sentence"] = [
        Span(restore(s), note=str(n))
        for n, s in sorted(identifiers, key=lambda pair: -pair[0]) if n]
    spans["avg_sentence_words"] = [
        Span(restore(s), note=f"{n} words") for n, s in sorted(words, key=lambda pair: -pair[0])]
    return Score(counts, spans)


def _opens_with_label(item: str) -> bool:
    if BOLD_LABEL.match(item):
        return True
    match = COLON_LABEL.match(item)
    return bool(match) and len(match[1].split()) <= LABEL_WORDS


# --- verdict --------------------------------------------------------------------

def _limits(overrides: dict[str, float] | None) -> dict[str, float]:
    unknown = sorted(set(overrides or {}) - set(LIMITS))
    if unknown:
        raise ValueError(f"unknown prose limits {unknown}; known: {sorted(LIMITS)}")
    return {**LIMITS, **(overrides or {})}


def failed(result: Score, limits: dict[str, float] | None = None) -> list[str]:
    """The metrics over their limit, in LIMITS order; empty when the text passes."""
    merged = _limits(limits)
    return [name for name in LIMITS if result.metrics[name] > merged[name]]


def explain(result: Score, metric: str, limits: dict[str, float] | None = None,
            shown: int = SPANS_SHOWN) -> str:
    """`<metric> <value> > <limit>`, then up to `shown` quoted spans."""
    limit = _limits(limits)[metric]
    head = f"{metric} {result.metrics[metric]:g} > {limit:g}"
    quoted = "; ".join(str(span) for span in result.spans[metric][:shown])
    return f"{head}: {quoted}" if quoted else head


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.split("\n\n")[0]).parse_args(argv)
    result = score(sys.stdin.read())
    print(json.dumps(result.metrics, indent=2))
    names = failed(result)
    for name in names:
        print(explain(result, name), file=sys.stderr)
    print(f"prose: FAIL {', '.join(names)}" if names else "prose: PASS")
    return 1 if names else 0


if __name__ == "__main__":
    sys.exit(main())
