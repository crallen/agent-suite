# Eval runner characterization

These files are the eval runner's output frozen before its responsibilities were
split into modules. The `Characterize*` tests in `scripts/test_evals.py` replay
fixed evidence through the runner and compare every result with them, so an
extraction that changes a verdict, rate, confirmation decision, status, exit
code, report line or findings field fails offline.

Pre-extraction revision: `e2e29a500575217c29e975b3b1199a31d2d1d20d`

That commit is the runner the goldens came from, and the `BASE` for the live
comparison that closes the refactor. Commit `9d848c1` has the same runner plus
the `Characterize*` tests, so it is the only place the goldens can be
regenerated.

## What each group covers

- `cli-options.json` holds every flag's spelling, default, choices and help,
  and the parsed defaults.
- `scoring.json` holds rates, statuses, Fisher p-values and confirmation
  decisions over a grid of rates, the exit code for sets of statuses, and the
  shared thresholds and timeouts.
- `verdicts.json` judges the Claude and Codex recordings, plus synthetic
  timeout, nonzero-exit and skill-read streams, against every assertion type,
  passing and failing, including ambiguous ordering and unsupported evidence.
- The `replay-*` files come from `evaluate()` with only the harness process
  replaced: scripted streams for both harnesses, confirmation that confirms,
  flips back and turns UNSTABLE, errors, timeouts, a run that fails to start,
  unsupported capabilities and inventory gaps. They hold the Markdown report,
  the findings file in both formats, the progress lines, and the rows, run
  counts, comparisons and exit code.
- The `redaction-*` files come from a report whose every string carries a
  synthetic credential, skipping the redaction a run applies first.
- The `cli-*` files come from the real command against stub harness CLIs: a
  confirmed regression (exit 1), missing response evidence (exit 2), the
  dry-run plan and setup errors.

Synthetic credential values are placed in streams, errors, evidence and
inventory reasons. The tests fail if one reaches a report or findings file.

## Normalized values

Only metadata that changes from run to run is replaced:

- The replay and redaction reports use fixed base and head commit IDs
  (`bbbb…` and `cccc…`).
- Each Codex run's temporary configuration home becomes `<CODEX_HOME>`.
- In the `cli-*` files, the temporary suite's commit ID becomes `<SHA>` or
  `<SHA12>` and its temporary directory `<TMP>`.
- The replay ignores `ResourceWarning`, whose timing depends on the garbage
  collector.

## Changing a golden

Regenerate only at `9d848c1`, whose runner is identical to the revision above, with
`UPDATE_CHARACTERIZATION=1 uv run scripts/test_evals.py -k Characterize`.
The refactor moves the symbols and patch targets these tests use, never these
files. A golden that must change records a behavior change, which belongs in
its own commit with the reason.
