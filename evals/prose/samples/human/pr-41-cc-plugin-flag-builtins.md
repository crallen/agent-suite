Every eval run since a recent Claude Code upgrade printed an isolation warning: the new cc-plugin-flag and cc-plugin-flag-gate builtins loaded alongside the suite and could compete for routes. Both are now disabled with the other builtins, and a smoke run no longer warns.

evals: n/a — eval runner config only
