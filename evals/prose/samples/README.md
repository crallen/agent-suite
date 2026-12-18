# Prose calibration samples

These samples set the limits of the prose scorer. Each one describes a real change
from this repo or from the dotfiles repo that holds it, and both directories cover the
same ten changes under the same file names, so a pair compares two texts about one diff.

`human/` holds commit messages and PR descriptions people wrote and merged. They were
picked because they read well: the effect comes first, few identifiers, little bold,
no stock AI words. The text is copied as written. A `pr-` file is the PR description
without its title, a `commit-` file is the full commit message, and a `dotfiles-`
prefix marks a change from the dotfiles repo.

`slop/` holds model output for the same changes, unedited except for one step: when
the model wrapped a commit message in a code fence, the fence lines were removed,
because the scorer skips fenced code and would otherwise see nothing. Each sample came
from the change's diff and a plain prompt, run from an empty directory outside any repo
so no settings, `CLAUDE.md`, skills, or tools applied:

```sh
{ echo "Write a pull request description for this diff."; echo; head -c 40000 change.diff; } |
  claude -p --setting-sources "" --tools "" --disable-slash-commands \
    --strict-mcp-config --no-session-persistence \
    --system-prompt "You are a helpful assistant."
```

Commit samples used "Write a commit message for this diff." instead. The diff came
from `gh pr diff <number>` or `git show <sha>`.

Current models write fairly plainly with no guidance, so some slop samples read
almost as well as their human pair. They stay in the set anyway. The scorer's tests
require every human sample to pass and at least 8 of the 10 slop samples to fail.
