## Eval report

Base `HEAD` (`<SHA12>`) vs head `<SHA12>-dirty`, 3 runs per case per side, full selection.

### claude

CLI claude-test, model `claude-stub`, effort default

1 REGRESSION · 0 FIXED · 0 UNSTABLE · 0 INCONCLUSIVE · 0 PASS · 0 FAIL · 0 UNSUPPORTED · 0 N/A

1 flagged case re-run 10 more times per side
- REGRESSION `behavior/probe`: base 13/13; head 0/13 (p=1.9e-07; confirmed by 10 more runs per side)

### codex

CLI codex-test, model `default`, effort default

0 REGRESSION · 0 FIXED · 0 UNSTABLE · 0 INCONCLUSIVE · 1 PASS · 0 FAIL · 0 UNSUPPORTED · 0 N/A


### Head comparison

- 1 CLAUDE GAP `behavior/probe`

<details><summary>claude Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/probe` | 13/13 | 0/13 | REGRESSION |

</details>

<details><summary>codex Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/probe` | 3/3 | 3/3 | PASS |

</details>

<!-- evals: {"version":2,"base":"<SHA>","head":"<SHA>","dirty":true,"runs":3,"full":true,"harnesses":{"claude":"claude-stub","codex":"default"}} -->
