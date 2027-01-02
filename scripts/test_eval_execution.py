#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for process execution: timeouts, concurrency and interruption.

    scripts/test_eval_execution.py        run every test

Every process here is a Python child of this interpreter; no model CLI runs.
"""

from __future__ import annotations

import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import eval_execution
import eval_harness as h
from eval_test_support import loaded_suite_modules


def python(code: str, *args: str) -> h.Invocation:
    return h.Invocation((sys.executable, "-c", code, *args), {"PATH": os.defpath})


# Prints one line per argument, then sleeps and exits as told.
ECHO_SLEEP_EXIT = (
    "import sys, time\n"
    "for line in sys.argv[3:]: print(line, flush=True)\n"
    "time.sleep(float(sys.argv[1])); sys.exit(int(sys.argv[2]))\n"
)


class LinesParser:
    """A minimal EventParser: keeps every line, stops at one equal to `stop`."""

    def __init__(self, stop: str | None = None):
        self.lines: list[str] = []
        self.stop = stop

    def feed(self, line: str) -> bool:
        self.lines.append(line.rstrip("\n"))
        return line.rstrip("\n") == self.stop

    def finish(self, exit_status: int | None, timed_out: bool) -> h.RunResult:
        error = "timeout" if timed_out else "none" if exit_status == 0 else "error"
        return h.RunResult((), (), "\n".join(self.lines), "result", exit_status, error, (), "")


def run(sleep: float, exit_code: int, *lines: str, timeout: float = 30,
        stop: str | None = None, secrets: tuple[str, ...] = ()) -> h.RunResult:
    with tempfile.TemporaryDirectory() as scratch:
        return eval_execution.run_process(
            python(ECHO_SLEEP_EXIT, str(sleep), str(exit_code), *lines), Path(scratch),
            timeout, LinesParser(stop), secrets)


def wait_for_live(count: int = 1, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while len(eval_execution._live) < count and time.monotonic() < deadline:
        time.sleep(0.01)


class ImportDirectionTest(unittest.TestCase):
    def test_execution_depends_only_on_the_harness_contract_and_results(self):
        self.assertEqual(loaded_suite_modules("eval_execution"),
                         ["eval_execution", "eval_harness", "eval_results"])


class RunProcessTest(unittest.TestCase):
    def test_a_clean_exit_reports_its_status_and_every_line(self):
        result = run(0, 0, "one", "two")
        self.assertEqual((result.exit_status, result.error_class), (0, "none"))
        self.assertEqual(result.final_text, "one\ntwo")
        self.assertFalse(eval_execution._live)

    def test_a_nonzero_exit_is_passed_to_the_parser(self):
        self.assertEqual(run(0, 3).exit_status, 3)

    def test_a_silent_process_is_killed_at_the_timeout(self):
        started = time.monotonic()
        result = run(60, 0, timeout=0.5)
        self.assertEqual(result.error_class, "timeout")
        self.assertLess(time.monotonic() - started, 30)
        self.assertFalse(eval_execution._live)

    def test_the_parser_can_stop_a_run_before_the_process_exits(self):
        started = time.monotonic()
        result = run(60, 0, "a", "stop", "b", stop="stop")
        self.assertEqual(result.final_text, "a\nstop")
        self.assertNotEqual(result.exit_status, 0)
        self.assertNotEqual(result.error_class, "timeout")
        self.assertLess(time.monotonic() - started, 30)

    def test_secrets_are_redacted_before_the_parser_sees_a_line(self):
        result = run(0, 0, "key tok-example here", secrets=("tok-example",))
        self.assertEqual(result.final_text, "key <REDACTED> here")

    def test_a_child_that_outlives_its_group_leader_is_killed(self):
        # The leader exits at once; its child holds stdout open for a minute.
        code = ("import subprocess, sys\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "print('leader done', flush=True)\n")
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as scratch:
            result = eval_execution.run_process(python(code), Path(scratch), 0.5, LinesParser())
        self.assertEqual(result.final_text, "leader done")
        self.assertLess(time.monotonic() - started, 30)


class InterruptionTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(eval_execution._stopping.clear)

    def test_killing_live_runs_ends_every_running_process(self):
        results = []
        workers = [threading.Thread(target=lambda: results.append(run(60, 0, timeout=60)))
                   for _ in range(2)]
        for worker in workers:
            worker.start()
        wait_for_live(2)
        self.assertEqual(len(eval_execution._live), 2)
        eval_execution.kill_live_runs()
        for worker in workers:
            worker.join(15)
            self.assertFalse(worker.is_alive())
        self.assertEqual([r.error_class for r in results], ["error", "error"])
        self.assertFalse(eval_execution._live)

    def test_no_process_starts_once_stopping(self):
        eval_execution._stopping.set()
        with self.assertRaises(eval_execution.Interrupted):
            run(0, 0)
        with self.assertRaises(eval_execution.Interrupted):
            eval_execution.raise_if_stopping()
        self.assertFalse(eval_execution._live)

    def test_raise_if_stopping_passes_while_running(self):
        eval_execution.raise_if_stopping()

    def test_every_stop_signal_sets_stopping_and_raises_keyboard_interrupt(self):
        # Runs start their own session, so only the runner's handler can reach
        # them; a SIGTERM or SIGHUP that skipped it would orphan them.
        self.assertEqual(eval_execution.STOP_SIGNALS,
                         (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
        saved = {s: signal.getsignal(s) for s in eval_execution.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        eval_execution.install_stop_handlers()
        for signum in eval_execution.STOP_SIGNALS:
            with self.subTest(signal=signum.name):
                eval_execution._stopping.clear()
                with self.assertRaises(KeyboardInterrupt):
                    os.kill(os.getpid(), signum)
                    time.sleep(1)  # the handler runs between bytecodes
                self.assertTrue(eval_execution._stopping.is_set())

    def test_a_stop_signal_kills_a_running_process_before_unwinding(self):
        saved = {s: signal.getsignal(s) for s in eval_execution.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        eval_execution.install_stop_handlers()
        results = []
        worker = threading.Thread(target=lambda: results.append(run(60, 0, timeout=60)))
        worker.start()
        wait_for_live()
        with self.assertRaises(KeyboardInterrupt):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
        worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0].error_class, "error")
        self.assertFalse(eval_execution._live)


class RunConcurrentlyTest(unittest.TestCase):
    def test_one_worker_runs_tasks_in_submission_order(self):
        order = []
        tasks = [lambda i=i: order.append(i) or i * 10 for i in range(5)]
        done = []
        eval_execution.run_concurrently(tasks, 1, lambda i, result: done.append((i, result)))
        self.assertEqual(order, [0, 1, 2, 3, 4])
        self.assertEqual(done, [(0, 0), (1, 10), (2, 20), (3, 30), (4, 40)])

    def test_no_more_than_jobs_tasks_run_at_once(self):
        lock = threading.Lock()
        running = peak = 0

        def task():
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            with lock:
                running -= 1

        done = []
        eval_execution.run_concurrently([task] * 12, 3, lambda i, _: done.append(i))
        self.assertEqual(peak, 3)
        self.assertEqual(sorted(done), list(range(12)))

    def test_a_failure_cancels_queued_tasks_and_waits_for_started_ones(self):
        started, finished = [], []
        release = threading.Event()

        def slow(i):
            started.append(i)
            release.wait(5)
            finished.append(i)

        def fail():
            raise RuntimeError("boom")

        tasks = [fail, *[lambda i=i: slow(i) for i in range(1, 6)]]
        threading.Timer(0.5, release.set).start()
        with self.assertRaises(RuntimeError):
            eval_execution.run_concurrently(tasks, 2, lambda i, _: None)
        # At most the two workers' next tasks started; the queue behind them
        # was canceled, and the started ones finished before the error surfaced.
        self.assertLessEqual(len(started), 2)
        self.assertEqual(sorted(finished), sorted(started))

    def test_an_exception_from_done_cancels_the_queue(self):
        ran = []
        tasks = [lambda i=i: ran.append(i) for i in range(5)]

        def done(i, _):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            eval_execution.run_concurrently(tasks, 1, done)
        self.assertLess(len(ran), 5)


if __name__ == "__main__":
    unittest.main()
