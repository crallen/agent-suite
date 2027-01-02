#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Offline tests for the import direction among the eval modules: no cycles,
and no eval module loads the run-evals.py command line.

    scripts/test_eval_imports.py        run every test
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS = Path(__file__).resolve().parent
CLI = SCRIPTS / "run-evals.py"


def suite_imports(path: Path, local: set[str]) -> set[str]:
    """The scripts/ modules `path` imports anywhere in its body, deferred
    imports included, since a cycle through a function-level import still
    couples the two modules."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            found |= {alias.name.partition(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.partition(".")[0])
    return found & local


def find_cycle(graph: dict[str, set[str]]) -> list[str] | None:
    """A cycle in `graph` as the path of modules that closes it, or None."""
    done, path = set(), []

    def visit(node: str) -> list[str] | None:
        if node in path:
            return path[path.index(node):] + [node]
        if node in done:
            return None
        path.append(node)
        for dep in sorted(graph.get(node, ())):
            if cycle := visit(dep):
                return cycle
        path.pop()
        done.add(node)
        return None

    for node in sorted(graph):
        if cycle := visit(node):
            return cycle
    return None


def eval_modules() -> list[Path]:
    return sorted(SCRIPTS.glob("eval_*.py"))


class FindCycleTest(unittest.TestCase):
    def test_a_chain_has_no_cycle(self):
        self.assertIsNone(find_cycle({"a": {"b"}, "b": {"c"}, "c": set()}))

    def test_a_cycle_is_reported_as_the_path_that_closes_it(self):
        self.assertEqual(find_cycle({"a": {"b"}, "b": {"c"}, "c": {"b"}}), ["b", "c", "b"])


class ImportDirectionTest(unittest.TestCase):
    def test_the_eval_module_dependency_graph_is_acyclic(self):
        local = {path.stem for path in SCRIPTS.glob("*.py")}
        graph = {path.stem: suite_imports(path, local) for path in eval_modules()}
        self.assertIn("eval_runner", graph)
        self.assertIsNone(find_cycle(graph), "eval modules import one another in a cycle")

    def test_no_eval_module_loads_the_cli_in_a_fresh_interpreter(self):
        # Compared by file, so loading run-evals.py under any module name counts.
        probe = ("import json, sys\n"
                 "sys.path.insert(0, sys.argv[1])\n"
                 "__import__(sys.argv[2])\n"
                 "print(json.dumps([getattr(m, '__file__', None) or ''"
                 " for m in list(sys.modules.values())]))\n")
        for path in eval_modules():
            with self.subTest(module=path.stem):
                done = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", probe, str(SCRIPTS), path.stem],
                    capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                loaded = {Path(f).resolve() for f in json.loads(done.stdout) if f}
                loaded = {f for f in loaded if f.parent == SCRIPTS}
                self.assertIn(path, loaded)
                self.assertNotIn(CLI, loaded)


if __name__ == "__main__":
    unittest.main()
