---
name: wayfinder-loop
description: Work a wayfinder map to the end, one fresh thread per ticket, until no decisions remain
argument-hint: [map name or path, and "commit" or "push" (optional)]
disable-model-invocation: true
---

Drive a wayfinder map to a clear route by running each of its sessions in a fresh top-level thread, one after another. A fresh thread per session is what the `wayfinder` skill's one-decision-per-session limit asks for, and this conversation stays the conductor: it works no ticket itself and answers no question meant for the user.

This needs a harness that can launch a top-level thread in this project and wait on it. Without one, say so and stop.

## Start

Find the map: the name or path in the request, matched against `docs/wayfinder/`. With none given, use the only map there, or list them and ask which to work. Load the `wayfinder` skill for the map's format: tickets, `after:` lines, the frontier, and when the way is clear.

Settle how each resolution is saved: left in the working tree, committed, or committed and pushed. Take it from the request when it says; otherwise ask once, recommending commit, and hold the answer for the whole run. Choosing push authorizes pushing after every ticket. To commit, load the `git-conventions` skill now, so a run on the default branch starts on a new branch, and note what `git status --short` already shows: those changes were there before the loop and stay out of its commits.

The map is the loop's state. Nothing is tracked here that the map does not hold, so invoking this skill again resumes where the last run stopped.

## Each session

1. **Read the map** and pick the next ticket the way a wayfinder session would: the first unblocked one under **Tickets**. Note its handle and title.
2. **Stop instead of launching** when **Tickets** and **Not yet specified** are both empty (the way is clear), or when tickets remain but none is unblocked. When only **Not yet specified** remains, launch a session with no ticket named; sharpening fog into tickets is its job.
3. **Launch one thread** in this same checkout, never a separate worktree, so each session reads the map the last one wrote. Title it after the ticket, and give it this prompt:

   ```
   Load the `wayfinder` skill and work through the map at <path>.
   Ticket: <title>. Resolve only this ticket, then report.
   ```

   Run threads strictly one at a time. Tell the user the thread's link as it starts.
4. **Wait on the thread** with the harness's thread wait, never a sleep loop, and follow any instruction the wait returns about ending the turn.
5. **Check the map when the thread goes idle.** The ticket is resolved when its section is gone from **Tickets**, whether it landed under **Decisions so far** or **Out of scope**.
   - **Resolved:** note the decision line. When committing, stage only what this session changed (the map, plus any ADR or `CONTEXT.md` edit) and commit it as one commit whose subject names the decision; push when that was chosen. Then start the next session.
   - **Waiting on the user:** most tickets are worked with the user, who answers in that thread. Hand them the link and what it is asking, then end the turn. When they come back here, check the map again.
   - **Ended without resolving it:** the thread reported done, failed, or stalled while the ticket still stands. Stop rather than relaunch the same ticket, and report what the thread said.

## Finish

Report each ticket resolved this run, by title, with its decision line, thread link, and commit when one was made; the branch, and whether it is pushed; the new frontier, or why the loop stopped; and, when the way is clear, the handoff the map names, usually `spec`.
