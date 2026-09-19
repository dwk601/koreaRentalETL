"""Small, durable workflow runner used by Supercronic."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

STATE = Path(os.getenv("SCHEDULER_STATE_DIR", "/var/lib/korean-rental-etl"))
TERMINATE_GRACE_SECONDS = 10

# ``_run_task`` waits synchronously, so run_workflow cannot learn about its
# child from the return value until the child has already exited.  This hook is
# installed only for the duration of a workflow and lets the signal handler
# receive the child immediately after Popen creates it.
_child_started: Callable[[subprocess.Popen[bytes]], None] | None = None


@dataclass(frozen=True)
class Task:
    name: str
    command: tuple[str, ...]
    continue_on_failure: bool = False


@dataclass(frozen=True)
class Workflow:
    dag_id: str
    schedule: str
    tasks: tuple[Task, ...]
    retries: int
    retry_delay_seconds: int = 300
    task_timeout_seconds: int = 14400
    run_timeout_seconds: int = 18000


WORKFLOWS = {
    "korean_rental_full_etl": Workflow(
        dag_id="korean_rental_full_etl",
        schedule="0 */6 * * *",
        tasks=(
            Task("source_preflight", ("korean-rental-etl", "sources", "check")),
            Task(
                "extract",
                ("korean-rental-etl", "extract", "--all"),
                continue_on_failure=True,
            ),
            Task("transform", ("korean-rental-etl", "transform", "--all")),
            Task("load", ("korean-rental-etl", "load")),
            Task("validate", ("korean-rental-etl", "validate")),
        ),
        retries=1,
    ),
    "korean_rental_cleanup": Workflow(
        dag_id="korean_rental_cleanup",
        schedule="0 3 * * *",
        tasks=(
            Task(
                "mark_stale_listings_inactive",
                ("korean-rental-etl", "cleanup", "mark-stale", "--days", "14"),
            ),
            Task(
                "purge_old_raw_pages",
                ("korean-rental-etl", "cleanup", "purge-pages", "--days", "90"),
            ),
        ),
        retries=2,
    ),
}


def paths() -> Path:
    STATE.mkdir(parents=True, exist_ok=True)
    return STATE / "runner.lock"


def _command_for(task: Task, workflow: Workflow, run_id: str) -> list[str]:
    command = list(task.command)
    if task.name in {"extract", "transform", "load"}:
        command += ["--dag-id", workflow.dag_id, "--run-id", run_id]
    elif task.name == "validate":
        command += ["--run-id", run_id]
    return command


def _stop_process(child: subprocess.Popen[bytes] | None) -> None:
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def _run_task(command: list[str], timeout_seconds: float) -> tuple[subprocess.Popen[bytes], int]:
    child = subprocess.Popen(command, stdout=None, stderr=subprocess.STDOUT)
    if _child_started is not None:
        _child_started(child)
    try:
        return child, child.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _stop_process(child)
        return child, 124


def run_workflow(dag_id: str, run_id: str | None = None) -> int:
    workflow = WORKFLOWS[dag_id]
    run_id = run_id or "scheduled__" + datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lock_path = paths()

    with lock_path.open("w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another workflow is already running; skipping this invocation.", file=sys.stderr)
            return 75

        status = "running"
        task_results: list[dict[str, object]] = []
        started = time.monotonic()
        child: subprocess.Popen[bytes] | None = None
        interrupted = False
        workflow_failed = False

        def child_started(running_child: subprocess.Popen[bytes]) -> None:
            nonlocal child
            child = running_child

        def stop(*_: object) -> None:
            nonlocal interrupted
            interrupted = True
            _stop_process(child)

        previous_handlers = {
            sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)
        }
        global _child_started
        previous_child_started = _child_started
        _child_started = child_started
        try:
            for task in workflow.tasks:
                command = _command_for(task, workflow, run_id)
                exit_code = 1
                for attempt in range(workflow.retries + 1):
                    remaining = workflow.run_timeout_seconds - (time.monotonic() - started)
                    if remaining <= 0 or interrupted:
                        exit_code = 124 if not interrupted else 143
                        # A task that never gets its first attempt is represented
                        # once, but a failed attempt must not fabricate another
                        # attempt when its retry is skipped.
                        if attempt == 0:
                            task_results.append(
                                {
                                    "name": task.name,
                                    "attempt": attempt + 1,
                                    "exit_code": exit_code,
                                }
                            )
                        break
                    child, exit_code = _run_task(
                        command,
                        min(workflow.task_timeout_seconds, remaining),
                    )
                    task_results.append(
                        {
                            "name": task.name,
                            "attempt": attempt + 1,
                            "exit_code": exit_code,
                        }
                    )
                    if exit_code == 0:
                        break
                    if attempt < workflow.retries and not interrupted:
                        time.sleep(workflow.retry_delay_seconds)

                if interrupted:
                    workflow_failed = True
                    status = "cancelled"
                    # A task that reports success after cancellation may have
                    # completed just as the signal arrived. Continue once so
                    # the next task can be recorded as skipped; a terminated
                    # task ends the workflow immediately.
                    if exit_code == 0:
                        continue
                    break
                if exit_code:
                    workflow_failed = True
                    status = "failed"
                    if not interrupted:
                        print(
                            f"Task {task.name} failed after {workflow.retries + 1} attempt(s); "
                            "continuing."
                            if task.continue_on_failure
                            else f"Task {task.name} failed; stopping workflow.",
                            file=sys.stderr,
                        )
                    if interrupted or not task.continue_on_failure:
                        break
            if status == "running" and not workflow_failed:
                status = "success"
        except Exception as error:
            status = "failed"
            print(f"Workflow runner failed: {type(error).__name__}: {error}", file=sys.stderr)
        finally:
            _child_started = previous_child_started
            for sig, handler in previous_handlers.items():
                signal.signal(sig, handler)
            summary = {
                "dag_id": dag_id,
                "run_id": run_id,
                "status": status,
                "tasks": task_results,
            }
            print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))

    return 0 if status == "success" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="etl-runner")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="Run one workflow immediately")
    run_parser.add_argument("workflow", choices=WORKFLOWS)
    run_parser.add_argument("--run-id")
    subparsers.add_parser("healthcheck", help="Check writable scheduler state")
    args = parser.parse_args(argv)

    if args.command == "run":
        return run_workflow(args.workflow, args.run_id)
    lock_path = paths()
    with lock_path.open("a", encoding="utf-8"):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
