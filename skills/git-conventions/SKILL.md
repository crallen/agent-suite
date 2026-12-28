---
name: git-conventions
description: Commit, branch, and pull-request rules — the project's own conventions first, then Conventional Commits with the type-to-bump mapping, short bodies, human credit kept and tool attribution left out, and filesystem safety for git work. Load before committing, branching, opening a pull request, or preparing a release.
---

# Git Conventions

## Project Conventions Win

A project with its own commit, branch, or PR conventions overrides this skill.
Look for a stated rule in `CLAUDE.md` or `AGENTS.md` first; where none is written
down, read `git log` and the existing branch names and follow the pattern already
there. Everything below is the default for a project that has not settled its own.

## Commits

Conventional Commits: `<type>(scope): description`, then an optional body and
footers. Subject under 72 characters, lowercase, imperative, no period. Scope names
stay consistent within a project.

Type decides the version bump: `feat` is minor; `fix` and `perf` are patch;
`docs`, `style`, `refactor`, `test`, `build`, `ci`, and `chore` bump nothing;
`revert` varies. A breaking change takes `!` after the type or scope, a
`BREAKING CHANGE:` footer with migration instructions, or both, and bumps major.

The body is a short summary of why, in the same plain words as a PR description,
a few lines at most, and only when the subject alone does not carry it, separated
from the subject by a blank line and wrapped at 72 characters. Most commits need
no body. Footers are for issue
references (`Closes #42`) and breaking changes. Never add a `Co-Authored-By: Claude`
trailer, a "Generated with Claude Code" line, or a session link.

```
feat(auth): add OAuth2 login with Google provider

Google is the identity provider most requested by enterprise
customers, and supporting it removes the main blocker on SSO
onboarding.

Closes #128
```

Finishing someone else's branch or PR keeps their credit: leave their commits'
authorship and existing `Co-authored-by` trailers intact, and when the work will be
squashed locally, carry each human contributor into the squash commit as a
`Co-authored-by` trailer with the identity their commits already use.

One logical change per commit, formatting separate from function, no generated
files or IDE configuration, never a secret. A fixup of a recent commit uses
`git commit --fixup` and is squashed before merging.

### Choosing What to Commit

When asked to commit the working tree:

- Clean tree, nothing to commit: say so and stop. When the task also pushes,
  unpushed commits still count as work.
- Something staged: the staged set is the intended commit unless the user says
  otherwise.
- Nothing staged: group the unstaged and untracked changes into logical commits,
  then stage and commit each group. When the split is ambiguous, propose the
  grouping and ask before committing.
- On the default branch, with something to commit: create a branch first, as
  Branches describes, and commit there, unless the project's convention or the
  request puts commits on the default branch. Branch from `HEAD` instead of
  `origin/<default>` when there is no remote or local commits are still unpushed.

## Branches

`<type>/<short-description>`: `feat/user-auth`, `fix/null-pointer-login`,
`release/v1.2.0`. `main` is always deployable and never committed to directly;
branches are short-lived and deleted after merging.

Start every branch from the remote's current default branch: fetch first, then
branch from `origin/<default>` (`git fetch origin && git switch -c <branch>
origin/main`). A local `main` can sit days behind, and work branched from it
fails CI on problems the remote already fixed. A branch already open against a
stale base gets rebased onto `origin/<default>` before it is pushed.

## Pull Requests

- Title in the commit-subject format.
- The description is a few sentences. Open with the
  problem as the person who hit it would put it, then the fix in a sentence; an
  inventory of renamed functions and touched files belongs to the diff and commit
  list, not here.
- Write for a teammate who wasn't in the session: what changes for them first, how
  it works second.
- Keep identifiers (resource addresses, function and variable names) out of the
  sentences unless the reader has to go find them; the diff carries them. No terms
  coined during the session.
- Mention a caveat only if the reviewer has to act on it.
- Plain paragraphs. Bullets only for a real list, and no bold.
- A description drafted for someone else to paste comes back as plain text: the
  title on the first line, then the body, with no `Title:` or `Description:` labels
  and no code fence around it.
- Before posting, run `unslop`'s pattern scrub on the description.
- The description is Markdown that the host renders, not a commit body: no hard
  wrapping at 72 columns. Each paragraph or bullet is one line, however long.
- Describe only what the PR contains: no "things to verify", no follow-up lists.
  Work the PR does not do belongs in an issue.
- No headers or boilerplate sections unless the repo's template asks for them,
  and no tool attribution or session link.
- When the change alters structure, changes behavior, or cannot be rolled back,
  read `git-conventions/reference/pr-body.md` for the sketch, the before and after
  evidence line, and the one-way door line that description earns.

## Filesystem Safety

Git work is not filesystem manipulation.

- Never run destructive filesystem commands (`rm`, `rm -rf`, moving, overwriting,
  or truncating files) inside or against the working tree.
- Never create temporary files or directories inside the working tree to test or
  verify behavior. If a scratch path is genuinely needed, use a system temp
  directory outside the repo, never a path that shadows a real repo directory.
- Verify with non-mutating, read-only commands. `git check-ignore <path>` matches
  a path string and does not require the path to exist; never create a file to
  test ignore rules.
- If a verification appears to require creating or deleting files on disk, stop
  and report instead of proceeding.
