## Eval report

Base `HEAD` (`<SHA12>`) vs head `<SHA12>-dirty`, 3 runs per case per side, partial selection.

### claude

CLI claude-test, model `default`, effort default

0 REGRESSION · 0 FIXED · 0 UNSTABLE · 0 INCONCLUSIVE · 1 PASS · 0 FAIL · 0 UNSUPPORTED · 0 N/A


### codex

CLI codex-test, model `default`, effort default

0 REGRESSION · 0 FIXED · 0 UNSTABLE · 0 INCONCLUSIVE · 0 PASS · 0 FAIL · 1 UNSUPPORTED · 0 N/A

- UNSUPPORTED `behavior/probe` Cannot observe final_response

### Head comparison

- 1 NOT COMPARABLE `behavior/probe`

<details><summary>claude Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/probe` | 3/3 | 3/3 | PASS |

</details>

<details><summary>codex Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/probe` | — | — | UNSUPPORTED |

</details>

<!-- evals: {"version":2,"base":"<SHA>","head":"<SHA>","dirty":true,"runs":3,"full":false,"harnesses":{"claude":"default","codex":"default"}} -->
