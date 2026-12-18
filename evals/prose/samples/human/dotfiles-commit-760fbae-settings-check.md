feat(check): verify settings.json and wire pre-commit hooks

make check now fails when the gitignored settings file is missing or
lacks a deny rule from the suite example, which is how this machine ran
without one for two weeks. make hooks points both repos at their
tracked .githooks, and make install calls it.
