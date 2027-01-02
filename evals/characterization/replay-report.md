## Eval report

Base `main` (`bbbbbbbbbbbb`) vs head `cccccccccccc-dirty`, 3 runs per case per side, partial selection.

### claude

CLI claude-test, model `claude-sonnet-5-5`, effort default

1 REGRESSION · 0 FIXED · 1 UNSTABLE · 1 INCONCLUSIVE · 2 PASS · 1 FAIL · 2 UNSUPPORTED · 1 N/A

3 flagged cases re-run 10 more times per side
- REGRESSION `behavior/reproduce-first`: base 13/13; head 0/13 (p=1.9e-07; confirmed by 10 more runs per side)
- UNSTABLE `routing/security-analyst`: base 13/13; head 8/13 (first scored REGRESSION; p=0.039 after 10 more runs per side, a gap noise can produce)
- INCONCLUSIVE `behavior/errors`: base 0/1, 2 err; head 1/1, 2 err
- FAIL `routing/why`: base 8/13; head 4/13 (first scored REGRESSION; 10 more runs per side did not confirm it)
- 4 infrastructure errors. First example `behavior/errors` base
> Isolation warning: init listed plugins (cc-plugin-agents-md, cc-plugin-plugin-authoring, cc-plugin-telemetry)
- UNSUPPORTED `behavior/claude-grants` Claude cannot grant Bash(rm *) under read-only
- UNSUPPORTED `routing/codex-only` Claude cannot observe this
- N/A `behavior/native-tools` Codex only (<REDACTED>)

### codex

CLI codex-test, model `gpt-example`, effort high

0 REGRESSION · 0 FIXED · 0 UNSTABLE · 1 INCONCLUSIVE · 2 PASS · 0 FAIL · 4 UNSUPPORTED · 1 N/A

- INCONCLUSIVE `behavior/errors`: base 1/1, 2 err; head 1/3
- 3 infrastructure errors. First example `behavior/errors` base
- UNSUPPORTED `behavior/claude-only` Codex cannot observe this (<REDACTED>)
- UNSUPPORTED `behavior/native-tools` tool_not_called requires native tool evidence
- UNSUPPORTED `behavior/reproduce-first` Cannot order actions within one atomic operation
- UNSUPPORTED `routing/none-1` Incomplete visibility into the routing window
- N/A `behavior/claude-grants` Claude only

### Head comparison

- 1 CLAUDE GAP `routing/why`
- 1 UNCERTAIN `behavior/errors`
- 7 NOT COMPARABLE `behavior/claude-grants`, `behavior/claude-only`, `behavior/native-tools`, `behavior/reproduce-first`, `routing/codex-only`, `routing/none-1`, `routing/security-analyst`
- 1 ALIGNED 

<details><summary>claude Routing</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `routing/security-analyst` | 13/13 | 8/13 | UNSTABLE |
| `routing/why` | 8/13 | 4/13 | FAIL |
| `routing/none-1` | 3/3 | 2/3 | PASS |
| `routing/codex-only` | — | — | UNSUPPORTED |

</details>

<details><summary>claude Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/reproduce-first` | 13/13 | 0/13 | REGRESSION |
| `behavior/errors` | 0/1, 2 err | 1/1, 2 err | INCONCLUSIVE |
| `behavior/sentinel` | 3/3 | 3/3 | PASS |
| `behavior/claude-grants` | — | — | UNSUPPORTED |
| `behavior/native-tools` | — | — | N/A |

</details>

<details><summary>codex Routing</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `routing/why` | 3/3 | 2/3 | PASS |
| `routing/none-1` | — | — | UNSUPPORTED |

</details>

<details><summary>codex Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/errors` | 1/1, 2 err | 1/3 | INCONCLUSIVE |
| `behavior/sentinel` | 2/2, 1 err | 3/3 | PASS |
| `behavior/claude-only` | — | — | UNSUPPORTED |
| `behavior/native-tools` | — | — | UNSUPPORTED |
| `behavior/reproduce-first` | — | — | UNSUPPORTED |
| `behavior/claude-grants` | — | — | N/A |

</details>

<!-- evals: {"version":2,"base":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","head":"cccccccccccccccccccccccccccccccccccccccc","dirty":true,"runs":3,"full":false,"harnesses":{"claude":"claude-sonnet-5-5","codex":"gpt-example"}} -->
