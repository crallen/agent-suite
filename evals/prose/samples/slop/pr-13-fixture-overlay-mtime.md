## Fix `prepare_fixture` missing same-size edits in the `after/` overlay

### Problem

`prepare_fixture` commits the fixture's base files, then copies `after/` over the scratch repo to produce the working-tree changes an eval sees. That copy used `shutil.copytree`'s default `copy_function`, `shutil.copy2`, which preserves each source file's mtime.

Git decides whether a tracked file changed by comparing its stat data (size, mtime, etc.) with the index entry. If those match and the mtime is older than the index itself, git treats the file as unchanged without reading its contents. A fresh checkout gives all fixture files roughly the same, older mtime. So when an `after/` file had the same size as the committed version, it matched the committed file's index entry exactly. Git then reported the tree as clean, and the eval ran against a repo with no diff.

### Fix

Pass `copy_function=shutil.copy` to `copytree`. `shutil.copy` copies contents and permission bits but not timestamps, so overlaid files get a fresh mtime. The stat check then fails and git compares the actual contents. A comment at the call site explains why the default isn't used.

### Test

Added `test_after_overlay_is_seen_when_fixture_mtimes_are_old`. It sets every fixture `.txt` file's mtime to 60 seconds in the past to simulate a checked-out fixture that predates the commit `prepare_fixture` makes. It then asserts that `a.txt` shows as ` M` (modified, unstaged). This test fails with the old `copy2` behavior and passes with this change.
