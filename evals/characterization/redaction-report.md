## Eval report

Base `main` (`bbbbbbbbbbbb`) vs head `cccccccccccc`, 3 runs per case per side, full selection.

### claude

CLI claude <REDACTED> and <REDACTED>, model `model-<REDACTED>`, effort default

0 REGRESSION · 0 FIXED · 0 UNSTABLE · 0 INCONCLUSIVE · 0 PASS · 1 FAIL · 1 UNSUPPORTED · 1 N/A

- 2 infrastructure errors. First example `behavior/leak` base
> Isolation warning: init listed plugins (plugin-<REDACTED>)
> Isolation warning: warning <REDACTED> and <REDACTED>
- UNSUPPORTED `routing/gap` <REDACTED> and <REDACTED>
- N/A `behavior/x` <REDACTED> and <REDACTED>

### codex

CLI unavailable, model `model-<REDACTED>`, effort default

0 REGRESSION · 0 FIXED · 0 UNSTABLE · 0 INCONCLUSIVE · 0 PASS · 1 FAIL · 0 UNSUPPORTED · 0 N/A

- 2 infrastructure errors. First example `behavior/leak` base
> Isolation warning: init listed plugins (plugin-<REDACTED>)
> Isolation warning: warning <REDACTED> and <REDACTED>

### Head comparison

- 1 SHARED GAP `behavior/leak`
- 2 NOT COMPARABLE `behavior/x`, `routing/gap`

<details><summary>claude Routing</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `routing/gap` | — | — | UNSUPPORTED |

</details>

<details><summary>claude Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/leak` | 0/2, 1 err | 0/2, 1 err | FAIL |
| `behavior/x` | — | — | N/A |

</details>

<details><summary>codex Behavior</summary>

| Case | Base | Head | Status |
|---|---|---|---|
| `behavior/leak` | 0/2, 1 err | 0/2, 1 err | FAIL |

</details>

<!-- evals: {"version":2,"base":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","head":"cccccccccccccccccccccccccccccccccccccccc","dirty":false,"runs":3,"full":true,"harnesses":{"claude":"model-\u003cREDACTED\u003e","codex":"model-\u003cREDACTED\u003e"}} -->
