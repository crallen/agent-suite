#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Tests for the prose scorer: one case per metric, then the calibration samples.

    scripts/test_prose_score.py           run every test
    scripts/test_prose_score.py -v        name each test as it runs

The calibration tests are the scorer's contract: every human sample passes and
every slop sample fails. A limit or word-list change must keep both true.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
SAMPLES = ROOT / "evals" / "prose" / "samples"

sys.dont_write_bytecode = True  # no scripts/__pycache__ left behind
sys.path.insert(0, str(SCRIPTS))
import prose_score  # noqa: E402


def metrics(text: str) -> dict:
    return prose_score.score(text).metrics


def spans(text: str, metric: str) -> list[str]:
    return [str(span) for span in prose_score.score(text).spans[metric]]


class BoldTest(unittest.TestCase):
    def test_each_double_star_span_counts_and_is_quoted(self):
        text = "This is **very** important. Read the **migration notes** first."
        self.assertEqual(metrics(text)["bold"], 2)
        self.assertEqual(spans(text, "bold"), ['"very"', '"migration notes"'])

    def test_single_star_emphasis_is_not_bold(self):
        self.assertEqual(metrics("This is *slightly* emphasized.")["bold"], 0)


class HeadersTest(unittest.TestCase):
    def test_heading_lines_count_at_any_level(self):
        text = "## Summary\n\nFixes the thing.\n\n### Testing\n\nRan it."
        self.assertEqual(metrics(text)["headers"], 2)
        self.assertEqual(spans(text, "headers"), ['"## Summary"', '"### Testing"'])

    def test_hash_without_a_space_is_not_a_heading(self):
        self.assertEqual(metrics("Fixes #42 for good.")["headers"], 0)


class InlineHeadersTest(unittest.TestCase):
    def test_list_item_opening_with_a_bold_label_counts(self):
        text = "- **Performance:** Performance improved a lot.\n- plain item"
        self.assertEqual(metrics(text)["inline_headers"], 1)
        self.assertEqual(spans(text, "inline_headers"),
                         ['"**Performance:** Performance improved a lot."'])

    def test_list_item_opening_with_a_short_colon_label_counts(self):
        text = ("- scripts/links.py: add the settings check\n"
                "- `Makefile`: add a hooks target\n"
                "1. Docs: describe it")
        self.assertEqual(metrics(text)["inline_headers"], 3)

    def test_a_long_clause_before_a_colon_is_not_a_label(self):
        text = "- retires the old unit when it is still loaded: stops it and reloads"
        self.assertEqual(metrics(text)["inline_headers"], 0)

    def test_a_colon_label_outside_a_list_is_not_an_inline_header(self):
        self.assertEqual(metrics("Note: this is a paragraph.")["inline_headers"], 0)


class EmDashesTest(unittest.TestCase):
    def test_em_dashes_and_spaced_hyphens_count(self):
        text = "The fix — a small one — lands today. It works - mostly."
        self.assertEqual(metrics(text)["em_dashes"], 3)

    def test_hyphenated_words_and_list_bullets_are_not_dashes(self):
        text = "- a well-known pre-commit hook\n- another item"
        self.assertEqual(metrics(text)["em_dashes"], 0)

    def test_quoted_list_bullets_are_not_dashes(self):
        text = "> - Retry only 5xx errors.\n> - Add jitter.\n>\n> > - Nested quote."
        self.assertEqual(metrics(text)["em_dashes"], 0)

    def test_span_is_the_sentence_holding_the_dash(self):
        text = "Plain sentence. The fix — a small one — lands today."
        self.assertEqual(spans(text, "em_dashes"),
                         ['"The fix — a small one — lands today."'])


class AiVocabTest(unittest.TestCase):
    def test_hits_are_quoted_with_their_sentence(self):
        text = "Fixes a bug. Adds a robust retry layer. It is a seamless change."
        self.assertEqual(metrics(text)["ai_vocab"], 2)
        self.assertEqual(spans(text, "ai_vocab"), [
            '"robust" in "Adds a robust retry layer."',
            '"seamless" in "It is a seamless change."',
        ])

    def test_matching_ignores_case_and_takes_inflections(self):
        text = "Additionally, it leverages and leveraged the cache, leveraging it."
        self.assertEqual(metrics(text)["ai_vocab"], 4)

    def test_a_word_inside_a_longer_word_is_not_a_hit(self):
        self.assertEqual(metrics("The robustness check and delved code.")["ai_vocab"], 1)

    def test_words_inside_inline_code_are_not_hits(self):
        self.assertEqual(metrics("Set `robust: true` in the config.")["ai_vocab"], 0)


class HedgesTest(unittest.TestCase):
    def test_hedge_phrases_count_with_their_sentence(self):
        text = "In order to fix it, we patch. It's worth noting that it may potentially fail."
        self.assertEqual(metrics(text)["hedges"], 3)
        self.assertEqual(spans(text, "hedges")[0],
                         '"In order to" in "In order to fix it, we patch."')

    def test_curly_apostrophes_match_straight_ones(self):
        self.assertEqual(metrics("It\u2019s worth noting the cost.")["hedges"], 1)


class IdentifiersPerSentenceTest(unittest.TestCase):
    def test_mean_backticked_spans_per_sentence(self):
        text = "Calls `a` and `b` and `c`. Then stops."
        self.assertEqual(metrics(text)["identifiers_per_sentence"], 1.5)

    def test_spans_are_the_sentences_with_the_most_identifiers_first(self):
        text = "Uses `x`. Calls `a` and `b` and `c`. Then stops."
        self.assertEqual(spans(text, "identifiers_per_sentence")[0],
                         '"Calls `a` and `b` and `c`." (3)')


class AvgSentenceWordsTest(unittest.TestCase):
    def test_mean_words_per_sentence(self):
        self.assertEqual(metrics("One two three. Four five six seven eight.")
                         ["avg_sentence_words"], 4.0)

    def test_an_inline_code_span_is_one_word(self):
        self.assertEqual(metrics("Run `git rev-parse --local-env-vars` now.")
                         ["avg_sentence_words"], 3.0)

    def test_abbreviations_and_file_names_do_not_end_a_sentence(self):
        text = "Reads settings.json and the rest, e.g. caches. Done here."
        self.assertEqual(metrics(text)["avg_sentence_words"], 4.5)

    def test_paragraphs_and_list_items_end_a_sentence(self):
        text = "feat(x): add a thing\n\nBody text is here.\n\n- one item\n- two item"
        self.assertEqual(metrics(text)["avg_sentence_words"], 3.0)

    def test_a_hard_wrapped_line_continues_its_sentence(self):
        text = "A commit body wrapped\nat seventy-two columns\n  - and an item\n    that wraps too"
        self.assertEqual(metrics(text)["avg_sentence_words"], 6.5)

    def test_span_is_the_longest_sentence(self):
        text = "Short one. This sentence is clearly the longest of them all."
        self.assertEqual(spans(text, "avg_sentence_words")[0],
                         '"This sentence is clearly the longest of them all." (9 words)')


class StrippingTest(unittest.TestCase):
    def test_fenced_code_details_and_table_rows_are_not_scored(self):
        text = (
            "Plain text.\n\n"
            "```python\n**robust** — `x`\n```\n\n"
            "<details>\n<summary>Log</summary>\n\n## Robust **log**\n</details>\n\n"
            "| **Field** | `value` |\n|---|---|\n| leverage | `y` |\n"
        )
        m = metrics(text)
        for metric in ("bold", "headers", "em_dashes", "ai_vocab"):
            self.assertEqual(m[metric], 0, metric)
        self.assertEqual(m["identifiers_per_sentence"], 0)

    def test_untagged_and_markdown_fences_are_scored_as_prose(self):
        for opener in ("```", "```markdown", "~~~md", "```text"):
            with self.subTest(opener=opener):
                text = f"{opener}\n**Title:** Retry the fetch.\n{opener[:3]}\n"
                self.assertEqual(metrics(text)["bold"], 1)

    def test_a_code_fence_inside_a_prose_fence_still_closes_it(self):
        text = "```markdown\nPlain text.\n```\n\n```python\n**x** = 1\n```\n"
        self.assertEqual(metrics(text)["bold"], 0)

    def test_empty_text_scores_zero_everywhere(self):
        self.assertTrue(all(value == 0 for value in metrics("").values()))


class WordlistTest(unittest.TestCase):
    def test_the_shipped_lists_load(self):
        lists = prose_score.load_wordlists()
        self.assertIn("robust", lists["ai_vocab"])
        self.assertIn("in order to", lists["hedges"])

    def test_the_yaml_subset_parses_with_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yaml"
            path.write_text("# lists\nai_vocab:\n  # inline note\n  - Robust\n\n"
                            "hedges:\n  - in order to\n")
            self.assertEqual(prose_score.load_wordlists(path),
                             {"ai_vocab": ["robust"], "hedges": ["in order to"]})

    def test_a_line_outside_the_subset_is_rejected_with_its_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yaml"
            path.write_text("ai_vocab:\n  - robust\n  nested: [a, b]\n")
            with self.assertRaisesRegex(ValueError, "line 3"):
                prose_score.load_wordlists(path)

    def test_an_empty_list_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yaml"
            path.write_text("ai_vocab:\nhedges:\n  - in order to\n")
            with self.assertRaisesRegex(ValueError, "ai_vocab"):
                prose_score.load_wordlists(path)


class VerdictTest(unittest.TestCase):
    def test_failed_names_every_metric_over_its_limit(self):
        result = prose_score.score("## Head\n\nA **robust** fix.")
        self.assertEqual(prose_score.failed(result), ["bold", "headers"])

    def test_limit_overrides_replace_single_defaults(self):
        result = prose_score.score("A **bold** label.")
        self.assertEqual(prose_score.failed(result, {"bold": 3}), [])

    def test_an_unknown_limit_name_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "boldd"):
            prose_score.failed(prose_score.score("x"), {"boldd": 1})

    def test_explain_gives_the_value_the_limit_and_up_to_three_spans(self):
        text = "A **one** and **two** and **three** and **four**."
        self.assertEqual(
            prose_score.explain(prose_score.score(text), "bold"),
            'bold 4 > 0: "one"; "two"; "three"',
        )

    def test_long_quotes_are_cut_with_an_ellipsis(self):
        text = "Adds a robust " + "very " * 40 + "long layer."
        quoted = spans(text, "ai_vocab")[0]
        self.assertTrue(quoted.endswith('…"'), quoted)
        self.assertLess(len(quoted), 120)


class CliTest(unittest.TestCase):
    def run_cli(self, text: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(SCRIPTS / "prose_score.py")],
                              input=text, capture_output=True, text=True)

    def test_plain_text_prints_metrics_and_passes(self):
        proc = self.run_cli("Fixes the retry loop so a timeout no longer drops the job.\n")
        self.assertEqual(proc.returncode, 0)
        self.assertIn('"bold": 0', proc.stdout)
        self.assertEqual(proc.stdout.splitlines()[-1], "prose: PASS")

    def test_failing_text_names_metrics_and_exits_one(self):
        proc = self.run_cli("## Summary\n\nA **robust** fix.\n")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout.splitlines()[-1], "prose: FAIL bold, headers")
        self.assertIn('bold 1 > 0: "robust"', proc.stderr)


def sample_files(kind: str) -> list[Path]:
    return sorted((SAMPLES / kind).glob("*.md"))


class CalibrationTest(unittest.TestCase):
    def test_every_human_sample_passes(self):
        files = sample_files("human")
        self.assertEqual(len(files), 10)
        for path in files:
            with self.subTest(sample=path.name):
                result = prose_score.score(path.read_text())
                self.assertEqual(prose_score.failed(result), [], result.metrics)

    def test_every_slop_sample_fails(self):
        files = sample_files("slop")
        self.assertTrue(files)
        for path in files:
            with self.subTest(sample=path.name):
                result = prose_score.score(path.read_text())
                self.assertNotEqual(prose_score.failed(result), [], result.metrics)

if __name__ == "__main__":
    unittest.main()
