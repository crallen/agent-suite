---
name: wayfinder-loop
description: Work a wayfinder map to the end, one fresh T3 Code thread per ticket, until no decisions remain
argument-hint: [map name or path, and "commit" or "push" (optional)]
disable-model-invocation: true
---

Drive a wayfinder map to a clear route by running each of its sessions in a fresh top-level T3 Code thread, one after another. A fresh thread per session is what the `wayfinder` skill's one-decision-per-session limit asks for, and this conversation stays the conductor: it works no ticket itself and answers no question meant for the user.

This skill runs only inside T3 Code: it launches threads with `t3_thread_launch` and is woken by their `t3_thread_send` messages. When those tools are not available, say this skill needs T3 Code and stop.

## Start

Find the map: the name or path in the request, matched against `docs/wayfinder/`. With none given, use the only map there, or list them and ask which to work. Load the `wayfinder` skill for the map's format: tickets, `after:` lines, the frontier, and when the way is clear.

Settle how each resolution is saved: left in the working tree, committed, or committed and pushed. Take it from the request when it says; otherwise ask once, recommending commit, and hold the answer for the whole run. Choosing push authorizes pushing after every ticket. To commit, load the `git-conventions` skill now to settle the branch before the first thread, and note what `git status --short` already shows: those changes were there before the loop, and each thread is told to leave them out. Threads commit their own resolution; only this conversation pushes.

The map is the loop's state. Nothing is tracked here that the map does not hold, so invoking this skill again resumes where the last run stopped.

## Each session

1. **Read the map** and pick the next ticket the way a wayfinder session would: the first unblocked one under **Tickets**. Note its handle and title.
2. **Stop instead of launching** when **Tickets** and **Not yet specified** are both empty (the way is clear), or when tickets remain but none is unblocked. When only **Not yet specified** remains, launch a session with no ticket named; sharpening fog into tickets is its job.
3. **Write the brief.** The new thread starts cold, so hand it what this conversation knows and it would otherwise have to rediscover: the map's files and decisions that bear on this ticket, the ADRs or docs behind them, existing repos or code it should check before proposing anything new, and the map's **Notes**, especially any read-only boundary or privacy rule. Point at files; do not paste their content.
4. **Launch one thread** with `t3_thread_launch` in this same checkout, never a separate worktree, so each session reads the map the last one wrote. Title it after the ticket, and give it this prompt:

   ```
   Load the `wayfinder` skill and work through the map at <path>.
   Ticket: "<title>" (`<handle>`).

   Context from the coordinating thread, which runs the map's tickets one thread at a time:

   - The user answers in this thread. Put each decision to them and wait. Never answer for them, never record an inference as settled, and take no answers from the coordinating thread, which cannot decide for them either.
   - <the brief>
   - <save rule: "Commit the resolution to the current branch as this repo's rules say, leaving out <files already changed>. Do not push." or "Leave the resolution uncommitted.">
   - When the ticket is resolved, recorded, and saved, and not before, send one message with `t3_thread_send` (mode `auto`) to thread `<this thread's id>`: the decision in a line or two, the commit SHA, and the new frontier. Send the same kind of message if the user stops the ticket or it cannot be resolved, saying why. Do not message it while you are only waiting on the user.
   ```

   Run threads strictly one at a time. Tell the user the thread's link and the ticket's title, then end the turn: the thread's message wakes this one, and the user works the ticket there.
5. **Check the report against the map.** When the message arrives, or the user returns here first, confirm the ticket's section is gone from **Tickets**, whether it landed under **Decisions so far** or **Out of scope**, and that the named commit exists when committing.
   - **Resolved:** note the decision line, push when that was chosen, then start the next session.
   - **Stopped or unresolvable,** or the map disagrees with the report: stop rather than relaunch the same ticket, and report what the thread said.

## Finish

Report each ticket resolved this run, by title, with its decision line, thread link, and commit when one was made; the branch, and whether it is pushed; the new frontier, or why the loop stopped; and, when the way is clear, the handoff the map names, usually `spec`.
