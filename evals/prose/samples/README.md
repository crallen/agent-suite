# Prose calibration samples

These samples set the limits of the prose scorer. Each one describes a real change
from this repo or from the dotfiles repo that holds it. A slop sample shares its file
name with the human sample for the same change, so a pair compares two texts about one
diff.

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

`slop/` keeps only output that reads like machine text. Ten changes were generated
and five came back plain (no bold, headers, stock AI words, or hedges, and no more
identifiers per sentence than a human sample), so they were dropped: a plainly
written sample isn't slop, whoever wrote it. That also says the failure the scorer
targets comes from agent sessions working inside a repo, not from a diff alone.
The scorer's tests require every human sample to pass and every slop sample to fail.

The samples only calibrate the formatting metrics: bold, headers, and inline headers
separate the two sets, while every slop sample scores at or under the limits for AI
vocabulary, hedges, identifiers per sentence, and sentence length. Those four limits
rest on the human samples alone, and none of them is shown to catch anything yet.
