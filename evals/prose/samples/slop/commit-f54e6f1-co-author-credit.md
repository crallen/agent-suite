docs(git-conventions): keep human co-author credit, drop tool attribution

The old "no attribution footers" rule was broad enough to strip a human
contributor's Co-authored-by trailer. Narrow it to tool and session
attribution and say explicitly that human credit stays, including when
squashing someone else's branch.

Also reframe PR descriptions to open with the problem as the reporter
would describe it, leaving file and rename inventories to the diff.
