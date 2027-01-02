"""Builders and loaders the offline eval tests share. Not a test suite itself.

At import it loads only the harness contract and the two adapters, never YAML,
so a test script importing it needs no third-party dependency on its account.
claude_plan() imports the runner, which loads YAML, only when called; a script
calling it declares PyYAML.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import eval_harness as h
from eval_claude import ClaudeHarness, read_stream
from eval_codex import CodexHarness

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
RECORDINGS = ROOT / "evals" / "recordings"
MODEL_CLIS = frozenset({"claude", "codex"})


def read_recording(name: str, route_window: int | None = 3) -> h.RunResult:
    """Parse a Claude recording under evals/recordings/."""
    with (RECORDINGS / f"{name}.jsonl").open() as lines:
        return read_stream(lines, route_window)


def codex_replay(name: str, case: h.Case) -> h.RunResult:
    """Parse a Codex recording under evals/recordings/codex/ for `case`."""
    parser = CodexHarness().parser(case)
    for line in (RECORDINGS / "codex" / f"{name}.jsonl").read_text().splitlines():
        if parser.feed(line):
            break
    return parser.finish(None, False)


def call(name: str, parent: str | None = None, **tool_input) -> h.ToolCall:
    return h.ToolCall(name, tool_input, parent)


def run_result(*calls, final_text: str = "", error_class: str = "none",
               routes: tuple[str, ...] = (), plugins: tuple[str, ...] = ()) -> h.RunResult:
    """A completed Claude run with full evidence, holding `calls` in order."""
    return h.RunResult(
        capabilities=h.Capabilities(actions=frozenset({"final_response"}),
                                    complete_routing=True, native_tools=True),
        tool_calls=tuple(calls), routes=routes, final_text=final_text, stop="result",
        exit_status=0, error_class=error_class, plugins=plugins, model="claude-sonnet-5-5",
    )


def claude_plan(cases):
    """A Claude plan over `cases` with default options and nothing excluded."""
    import eval_runner  # loads YAML; deferred so importing this module does not need PyYAML

    return eval_runner.Plan(ClaudeHarness(), h.Options(), cases, [], {}, {})


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout


def loaded_suite_modules(module: str) -> list[str]:
    """The scripts/ modules a fresh interpreter loads to import `module`."""
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        f"import {module}\n"
        f"scripts = {str(SCRIPTS)!r}\n"
        "print(json.dumps(sorted(name for name, m in sys.modules.items()\n"
        "    if (getattr(m, '__file__', None) or '').startswith(scripts + '/'))))\n"
    )
    done = subprocess.run([sys.executable, "-I", "-B", "-c", probe],
                          capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


@contextlib.contextmanager
def refuse_model_clis():
    """Fail any attempt to start a claude or codex process, so a patch left on
    a module that no longer looks the symbol up cannot reach a real harness.
    Yields the refused commands."""
    popen = subprocess.Popen
    refused = []

    def guarded(argv, *args, **kwargs):
        named = [a for a in ([argv] if isinstance(argv, (str, os.PathLike)) else argv)
                 if Path(os.fspath(a)).name in MODEL_CLIS]
        if named:
            refused.append(named[0])
            raise AssertionError(f"an offline test tried to start {named[0]}")
        return popen(argv, *args, **kwargs)

    with patch("subprocess.Popen", side_effect=guarded):
        yield refused
