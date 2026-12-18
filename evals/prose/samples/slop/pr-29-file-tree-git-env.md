**Fix `check_file_trees` when run from a parent repo's commit hook**

## Summary

`check_file_trees()` in `scripts/validate-config.py` runs `git ls-files "*.md"` to find the Markdown files to scan. When this repo is a submodule and the validator runs from the **parent** repo's commit hook, git exports repo-local environment variables such as `GIT_INDEX_FILE` and `GIT_DIR` into the hook's environment. The `git ls-files` subprocess inherits them, so it reads the parent's index instead of this submodule's. That makes it list the wrong files or fail outright.

## Change

- Run `git rev-parse --local-env-vars` to get git's own list of repo-local variables (`GIT_DIR`, `GIT_INDEX_FILE`, `GIT_WORK_TREE`, `GIT_OBJECT_DIRECTORY`, etc.).
- Build a copy of `os.environ` without those variables and pass it as `env=` to the `git ls-files` call, so git finds the submodule's repository from `cwd=ROOT`.

Asking git for the list, instead of hardcoding variable names, keeps this correct if git adds more local variables later.

## Notes

- The process environment is left alone. Only the `ls-files` subprocess gets the filtered environment.
- When the script runs directly or from this repo's own hooks, nothing changes. Those variables are either unset or already point at this repo.
- `git rev-parse --local-env-vars` runs without `cwd=ROOT` or the filtered env. That's fine, because it only prints a fixed list of names and doesn't depend on any repository state.

## Testing

- [ ] Run `scripts/validate-config.py` directly in this repo. The file-tree check should behave as before.
- [ ] From a parent repo that includes this one as a submodule, commit with a hook that calls the validator. `check_file_trees` should scan this repo's `.md` files and not error or pick up the parent's files.
