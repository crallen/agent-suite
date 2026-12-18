When the dotfiles pre-commit hook runs the validator, git has already exported `GIT_INDEX_FILE` and similar variables. Inside the submodule they point at the wrong index, so `git ls-files` exited 128 and the new file-tree check crashed. The check now strips every variable listed by `git rev-parse --local-env-vars` before calling git.

evals: n/a — validator-only change, no skill or platform behavior
