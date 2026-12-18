Adds a design spec for making the prose we write for other people (PR descriptions, commit bodies, review comments, tickets, chat) easier to read. Recent PRs weren't too long. They read like a tour of internal names and resource addresses, with caveats the reviewer didn't need. The current skills keep text short but say nothing about keeping it clear.

The plan has two parts, each landing as its own PR. The first builds a way to measure the problem: a simple scorer that counts the usual signs of machine-written text (bold, headers, stock AI vocabulary, hedges, identifiers per sentence), plus five evals that ask for a PR description, commit body, review comment, explanation, and ticket. Those evals are expected to fail at first. The second PR adds a few plain-writing rules to the skills that already load for each kind of text, and its eval report should show those five cases passing. That gives a measured before and after.

This PR only adds the spec; nothing else changes. The parts most worth a reviewer's opinion are:

- the decision to skip an LLM judge and a new standalone skill
- whether a word-count scorer is a good enough floor
- the plan to set the scorer's limits from about ten good and ten bad writing samples
