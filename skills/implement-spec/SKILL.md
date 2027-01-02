---
name: implement-spec
description: Implement a whole spec in one run — read its tasks as a task graph, work the ready frontier with parallel implementer subagents in their own worktrees, and land everything on one integration branch that is reviewed against the spec. Load when asked to implement a spec or a set of tickets end to end, or when the user invokes it by name.
argument-hint: [spec file (optional; defaults to the most recent)]
---

# Implement Spec

Build an approved spec on a single **integration branch**. The spec's tasks are a **task graph**, not a list of steps: each task names the tasks that block it, so there is always a **frontier** of tasks whose blockers are done and which can be worked at once.

You orchestrate; fresh-context subagents implement. Brief them with **context pointers** (the spec path, the task number, the notes path, the commits that landed before) and leave the content where it already lives. A brief that restates the spec is a second copy to drift.

## Steps

1. **Read the graph.** Start with `git status --short --branch`. Use the spec the user names; with none named, list `docs/specs/*.md` newest first, take the most recent, and confirm it with the user before going on. The source is the spec's Task Checklist with its "blocked by" edges, or a set of tickets with their Depends on lines. Given ticket references, fetch each ticket and the spec it links, state each ticket's title, and ask when a reference is ambiguous; every brief then points at the linked spec as well as the ticket. Where tasks carry no edges, derive them: a task that consumes another's interface or edits the same files is blocked by it, and everything else is independent. Show the user the graph and the first frontier. Done when every task has its edges and the user has confirmed them.

2. **Explore once.** When several tasks need the same background (how a module works, what an external API accepts), send one exploration subagent to write notes into a directory outside the repo that every later subagent can read. Skip this when the spec's Context section already covers it. Done when the notes answer every question two or more tasks share.

3. **Create the integration branch** from the default branch, named per `git-conventions`. Every task lands here and nowhere else. Done when the branch exists and the default branch is untouched.

4. **Work the frontier.** Start one implementer subagent per frontier task, concurrently, each in its own worktree on its own branch cut from the integration branch tip. Name in each brief the domain skill for every area the task touches; a task that spans areas gets each one's skill.

   | The task changes | Domain skill |
   |---|---|
   | UI components, pages, styling, client state | `frontend-patterns` |
   | Handlers, services, validation, auth, integrations | `backend-patterns` |
   | Schema, migrations, SQL, indexes, transactions | `database-patterns` |
   | A Dockerfile or Compose file | `docker-best-practices` |
   | A CI/CD pipeline | `ci-pipeline` |
   | READMEs, API docs, changelogs | `doc-templates` |

   Run implementers as background subagents with worktree isolation, preferring the host's managed worktree isolation when available rather than creating child worktrees in the shell: UI tasks go to the harness's frontend agent where it has one, the rest to a general-purpose subagent. A subagent starts without skills, so its brief names every skill below.

   Each implementer:
   - confirms its worktree is based on the integration branch tip, and resets onto it if not;
   - loads `coding-guardrails`, `test-strategy`, and its domain skills, and builds the task test-first where it has testable behavior; a docs or config task proves itself with its own check instead (build, lint, link check, the image starting);
   - loads `debugging-methodology` when a check fails for a reason it cannot explain, before reporting the task stuck;
   - commits per `git-conventions`, then merges the current integration tip into its branch and re-runs the task's checks before reporting done.

   An implementer is done when its task's checks pass on a branch that contains the integration tip.

5. **Merge and advance.** As each implementer reports, merge its branch into the integration branch, one merge at a time, and run the checks there. A check that fails after a merge goes to a fresh implementer briefed with the failure. Tick the task in the spec. Recompute the frontier and start an implementer for every task this unblocked, without waiting for the rest of the previous frontier. Done when every task is ticked.

6. **Review the whole.** Run the full test suite on the integration branch, then review its diff against the spec with `code-review-checklist`, through the harness's reviewer agent where it has one, passing the integration branch's base ref and the spec path. When the spec touches auth, untrusted input, secrets, or a new dependency, run a security review with `security-analysis` alongside it, through the harness's security agent where it has one, in parallel with the same inputs. Fix every CRITICAL and WARNING review finding and every CRITICAL and HIGH security finding in a single pass, through one fresh implementer unless the fixes are small enough to leave your context clear, then re-run the suite. Done when the suite is green and none of those findings remain.

7. **Close out.** Remove any task worktrees you created manually with `git worktree remove` (leaving host-managed worktrees to the host) and delete the merged task branches. Report the integration branch, the tasks landed, the review result, and any safety claim left unproven. Open a pull request when the project lands work through them or the user asks: write its body per `git-conventions`, close each source ticket from it, and post the review result as a PR comment. Merging to the default branch is the user's call. Done when `git worktree list` shows no manually created task worktree and the report is delivered.

## When a task fails

A task whose implementer cannot finish stays unticked, and every task it blocks stays off the frontier. Keep working the tasks it does not block, then report the stuck task with what was tried. A spec that turns out wrong mid-build goes back to the user as a spec change, never patched silently in code.

## Sizing

A linear chain has a frontier of one: work it yourself, in sequence on the integration branch, and start an implementer only for a task large enough to crowd your context. A spec of one or two small tasks needs no orchestration; implement it directly. In a harness without subagents or worktrees, work the frontier one task at a time on the integration branch and keep every other step.
