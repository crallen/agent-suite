"""Processes for eval runs: streams, timeouts, shared concurrency, cancellation
and cleanup. Execution manages processes without judging what they did."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from eval_harness import EventParser, Invocation, RunResult
from eval_results import redact

# Grace period between SIGTERM and SIGKILL for a harness process group.
KILL_GRACE_SECONDS = 5

# Each invocation starts a new session. Forward stop signals to its process group.
_live: set[subprocess.Popen] = set()
_live_lock = threading.Lock()
# Set by the stop-signal handler; no run starts after it.
_stopping = threading.Event()

T = TypeVar("T")


class Interrupted(Exception):
    """A run was not started because the runner is shutting down."""


def raise_if_stopping() -> None:
    if _stopping.is_set():
        raise Interrupted


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    # A child can outlive its group leader and keep a pipe open.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def kill_live_runs() -> None:
    with _live_lock:
        procs = list(_live)
    for proc in procs:
        _kill_group(proc)


@contextmanager
def live_process(invocation: Invocation, scratch: Path, timeout: float, *,
                 stderr: int = subprocess.DEVNULL) -> Iterator[tuple[subprocess.Popen, threading.Event]]:
    # Started under the lock, so a stop signal either sees this process in _live
    # or is seen here before it starts.
    with _live_lock:
        if _stopping.is_set():
            raise Interrupted
        proc = subprocess.Popen(
            invocation.argv, cwd=scratch, env=invocation.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=stderr, text=True,
            start_new_session=True,
        )
        _live.add(proc)
    timed_out = threading.Event()

    def expire() -> None:
        timed_out.set()
        _kill_group(proc)

    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    try:
        yield proc, timed_out
    finally:
        timer.cancel()
        _kill_group(proc)
        proc.wait()
        proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        with _live_lock:
            _live.discard(proc)


def run_process(invocation: Invocation, scratch: Path, timeout: float,
                stream: EventParser, secrets: Iterable[str] = ()) -> RunResult:
    """Stop at the adapter's routing boundary or the invocation timeout."""
    with live_process(invocation, scratch, timeout) as (proc, timed_out):
        for line in proc.stdout:
            if stream.feed(redact(line, secrets)):
                break
    return stream.finish(proc.returncode, timed_out.is_set())


def run_concurrently(tasks: Sequence[Callable[[], T]], jobs: int,
                     done: Callable[[int, T], None]) -> None:
    """Run the tasks on one pool of `jobs` workers, started in order, and call
    done(index, result) on this thread as each finishes. An exception from a
    task or from done cancels the queued tasks and waits for the started ones
    before it propagates."""
    pool = ThreadPoolExecutor(max_workers=jobs)
    try:
        futures = {pool.submit(task): index for index, task in enumerate(tasks)}
        for future in as_completed(futures):
            done(futures[future], future.result())
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


# Each one stops the runner. Runs start their own session, so a signal sent
# to the runner reaches its harness children only through this handler.
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def raise_interrupt(signum: int, frame: object) -> None:
    """Stop the harness process groups, then unwind through cleanup."""
    _stopping.set()
    kill_live_runs()
    raise KeyboardInterrupt


def install_stop_handlers() -> None:
    for signum in STOP_SIGNALS:
        signal.signal(signum, raise_interrupt)
