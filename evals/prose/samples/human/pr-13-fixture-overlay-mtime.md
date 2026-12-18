copytree's default copy2 keeps the source mtime, so a same-size file in after/ could match the committed file's stat data and git would miss the edit. That flaked test_evals on main after #12 and could silently drop edits from real behavior fixtures.

Copy the overlay with shutil.copy; a new test ages the fixture mtimes and fails without the fix.
