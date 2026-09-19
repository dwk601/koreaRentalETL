"""Edge-case coverage for the trimmed Supercronic workflow runner.

Complements tests/unit/scheduler/test_runner.py: process plumbing, retry
bookkeeping, run-level timeout, signal handling, error paths and the CLI
surface that survived the monitoring trim.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from korean_rental_etl.scheduler import runner

REPO_ROOT = Path(__file__).resolve().parents[3]


def _summary(capsys) -> dict:
    """Return the single JSON summary line printed by a run."""
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, f"expected exactly one stdout line, got {lines!r}"
    return json.loads(lines[0])


@pytest.fixture
def state_dir(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    return tmp_path / "state"


def _workflow(monkeypatch, *tasks: runner.Task, **overrides) -> runner.Workflow:
    """Register a cleanup-shaped workflow with the given tasks."""
    workflow = replace(
        runner.WORKFLOWS["korean_rental_cleanup"],
        tasks=tasks,
        retries=overrides.pop("retries", 0),
        retry_delay_seconds=overrides.pop("retry_delay_seconds", 0),
        **overrides,
    )
    monkeypatch.setitem(runner.WORKFLOWS, workflow.dag_id, workflow)
    return workflow


# --------------------------------------------------------------------------
# monitoring surface removal
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["notify", "record", "history", "LOGS"])
def test_monitoring_surface_is_gone(name: str):
    """History file, log dir and SMTP notification helpers no longer exist."""
    assert not hasattr(runner, name)


def test_runner_source_has_no_smtp_or_log_env_reads():
    """No SMTP_* / SCHEDULER_LOG_DIR env reads remain in the runner."""
    source = Path(runner.__file__).read_text(encoding="utf-8")
    assert "SMTP" not in source
    assert "SCHEDULER_LOG_DIR" not in source
    assert "smtplib" not in source


def test_makefile_no_longer_calls_removed_workflows_subcommand():
    """`make smoke` / `make verify-deploy` must not call `etl-runner workflows`."""
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "etl-runner workflows" not in makefile
    assert "etl-runner healthcheck" in makefile


def test_paths_creates_state_dir_and_returns_lock_path(state_dir):
    lock_path = runner.paths()
    assert lock_path == state_dir / "runner.lock"
    assert state_dir.is_dir()


def test_command_for_cleanup_tasks_gets_no_run_identifiers():
    """Only extract/transform/load/validate receive audit identifiers."""
    workflow = runner.WORKFLOWS["korean_rental_cleanup"]
    for task in workflow.tasks:
        assert runner._command_for(task, workflow, "run-1") == list(task.command)


# --------------------------------------------------------------------------
# _run_task / _stop_process plumbing
# --------------------------------------------------------------------------


def test_run_task_does_not_capture_stdout(monkeypatch):
    """stdout must stay inherited (None) so output flows to Supercronic."""
    seen: dict = {}

    class FakePopen:
        def __init__(self, command, **kwargs):
            seen["command"] = command
            seen.update(kwargs)

        def wait(self, timeout=None):
            seen["timeout"] = timeout
            return 0

    monkeypatch.setattr(runner.subprocess, "Popen", FakePopen)
    child, exit_code = runner._run_task(["true"], 12.5)

    assert exit_code == 0
    assert isinstance(child, FakePopen)
    assert seen["stdout"] is None
    assert seen["timeout"] == 12.5


def test_run_task_propagates_child_exit_code():
    _, exit_code = runner._run_task([sys.executable, "-c", "raise SystemExit(3)"], 30)
    assert exit_code == 3


def test_run_task_kills_child_and_returns_124_on_timeout():
    child, exit_code = runner._run_task(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        0.2,
    )
    assert exit_code == 124
    assert child.poll() is not None, "timed-out child must not be left running"


def test_stop_process_tolerates_none_and_finished_children():
    runner._stop_process(None)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    runner._stop_process(child)  # already exited: must be a no-op
    assert child.poll() is not None


# --------------------------------------------------------------------------
# retries
# --------------------------------------------------------------------------


def test_retry_recovers_and_run_succeeds(state_dir, monkeypatch, capsys):
    """A task that fails once then succeeds keeps the workflow green."""
    workflow = _workflow(monkeypatch, runner.Task("cleanup", ("cleanup",)), retries=2)
    exit_codes = iter([1, 0])
    sleeps: list[float] = []
    monkeypatch.setattr(runner.time, "sleep", sleeps.append)
    monkeypatch.setattr(runner, "_run_task", lambda command, timeout: (None, next(exit_codes)))

    assert runner.run_workflow(workflow.dag_id, "retry-ok") == 0
    summary = _summary(capsys)
    assert summary["status"] == "success"
    assert summary["tasks"] == [
        {"name": "cleanup", "attempt": 1, "exit_code": 1},
        {"name": "cleanup", "attempt": 2, "exit_code": 0},
    ]
    assert sleeps == [workflow.retry_delay_seconds], "one backoff between the two attempts"


def test_no_retry_delay_after_the_final_attempt(state_dir, monkeypatch, capsys):
    workflow = _workflow(
        monkeypatch, runner.Task("cleanup", ("cleanup",)), retries=2, retry_delay_seconds=7
    )
    sleeps: list[float] = []
    monkeypatch.setattr(runner.time, "sleep", sleeps.append)
    monkeypatch.setattr(runner, "_run_task", lambda command, timeout: (None, 1))

    assert runner.run_workflow(workflow.dag_id, "retry-exhausted") == 1
    summary = _summary(capsys)
    assert [task["attempt"] for task in summary["tasks"]] == [1, 2, 3]
    assert sleeps == [7, 7], "no sleep after the last attempt"


# --------------------------------------------------------------------------
# continue_on_failure
# --------------------------------------------------------------------------


def test_continue_on_failure_task_exhausts_retries_before_moving_on(state_dir, monkeypatch, capsys):
    workflow = _workflow(
        monkeypatch,
        runner.Task("extract", ("extract",), continue_on_failure=True),
        runner.Task("load", ("load",)),
        retries=1,
    )
    commands: list[str] = []

    def fake_run(command, timeout):
        commands.append(command[0])
        return None, 2 if command[0] == "extract" else 0

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "extract-retries") == 1
    assert commands == ["extract", "extract", "load"]
    summary = _summary(capsys)
    assert summary["status"] == "failed"
    assert [(t["name"], t["attempt"]) for t in summary["tasks"]] == [
        ("extract", 1),
        ("extract", 2),
        ("load", 1),
    ]


def test_failing_load_after_failing_extract_still_stops_the_workflow(
    state_dir, monkeypatch, capsys
):
    """continue_on_failure is per task: a plain task failure still aborts."""
    workflow = _workflow(
        monkeypatch,
        runner.Task("extract", ("extract",), continue_on_failure=True),
        runner.Task("transform", ("transform",)),
        runner.Task("load", ("load",)),
    )
    commands: list[str] = []

    def fake_run(command, timeout):
        commands.append(command[0])
        return None, 2

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "transform-stops") == 1
    assert commands == ["extract", "transform"], "load must not run after transform fails"
    assert _summary(capsys)["status"] == "failed"


def test_continue_on_failure_is_only_set_on_extract():
    """Exactly one task in the shipped workflows tolerates failure."""
    tolerant = [
        (workflow.dag_id, task.name)
        for workflow in runner.WORKFLOWS.values()
        for task in workflow.tasks
        if task.continue_on_failure
    ]
    assert tolerant == [("korean_rental_full_etl", "extract")]


def test_task_defaults_to_aborting_the_workflow():
    assert runner.Task("x", ("x",)).continue_on_failure is False


# --------------------------------------------------------------------------
# run-level timeout, interruption and error paths
# --------------------------------------------------------------------------


def test_exhausted_run_timeout_reports_124_without_launching_the_task(
    state_dir, monkeypatch, capsys
):
    workflow = _workflow(monkeypatch, runner.Task("cleanup", ("cleanup",)), run_timeout_seconds=0)

    def fail(command, timeout):  # pragma: no cover - must never run
        raise AssertionError("task must not start once the run budget is gone")

    monkeypatch.setattr(runner, "_run_task", fail)

    assert runner.run_workflow(workflow.dag_id, "out-of-budget") == 1
    summary = _summary(capsys)
    assert summary["status"] == "failed"
    assert summary["tasks"] == [{"name": "cleanup", "attempt": 1, "exit_code": 124}]


def test_signal_during_run_marks_cancelled_and_skips_later_tasks(state_dir, monkeypatch, capsys):
    workflow = _workflow(
        monkeypatch,
        runner.Task("first", ("first",)),
        runner.Task("second", ("second",)),
        retries=1,
    )
    commands: list[str] = []

    def fake_run(command, timeout):
        commands.append(command[0])
        os.kill(os.getpid(), signal.SIGTERM)  # handled by the runner's own handler
        return None, 143

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "cancelled") == 1
    assert commands == ["first"], "no retry and no later task after an interrupt"
    summary = _summary(capsys)
    assert summary["status"] == "cancelled"
    # Only the interrupted task may appear; "second" was never reached. The number
    # of records is asserted separately in the fabrication regression test below.
    assert {task["name"] for task in summary["tasks"]} == {"first"}


def test_summary_does_not_fabricate_attempts_for_tasks_that_never_ran(
    state_dir, monkeypatch, capsys
):
    """WORKER-BUG: an attempt skipped for lack of run budget is reported as a real run.

    The task runs once and exits 2; the run budget is then gone, so attempt 2 is
    never launched. The summary - now the only workflow history - nevertheless
    records a second attempt with exit_code 124, inventing a timeout that never
    happened. Only attempts that actually started a process may be reported.
    """
    workflow = _workflow(
        monkeypatch,
        runner.Task("cleanup", ("cleanup",)),
        retries=1,
        run_timeout_seconds=100,
    )
    ticks = iter([0.0, 0.0, 1_000.0])  # start, attempt 1 check, attempt 2 check
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(ticks, 1_000.0))
    launched: list[list[str]] = []

    def fake_run(command, timeout):
        launched.append(command)
        return None, 2

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "phantom") == 1
    summary = _summary(capsys)
    assert len(launched) == 1
    assert summary["tasks"] == [{"name": "cleanup", "attempt": 1, "exit_code": 2}]


def test_summary_does_not_fabricate_a_second_attempt_after_an_interrupt(
    state_dir, monkeypatch, capsys
):
    """Regression for dde1b06: one launched process yields exactly one record.

    a91ed88 fixed only the run-budget half of the fabrication and kept an
    explicit ``or interrupted`` carve-out, so a task that ran exactly once and
    was killed by SIGTERM was recorded twice (attempt 1 and a phantom attempt 2,
    both exit_code 143). dde1b06 dropped the carve-out. The summary is the only
    workflow-level history, so an invented attempt overstates work performed.
    """
    workflow = _workflow(monkeypatch, runner.Task("first", ("first",)), retries=1)
    launched: list[list[str]] = []

    def fake_run(command, timeout):
        launched.append(command)
        os.kill(os.getpid(), signal.SIGTERM)
        return None, 143

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "interrupted-once") == 1
    summary = _summary(capsys)
    assert len(launched) == 1, "exactly one process is started"
    assert summary["status"] == "cancelled"
    assert summary["tasks"] == [{"name": "first", "attempt": 1, "exit_code": 143}]


def test_task_never_launched_under_interrupt_is_recorded_once_despite_retries(
    state_dir, monkeypatch, capsys
):
    """Companion to the above: the *not yet started* task must not repeat either.

    The interrupt lands while "first" runs, so "second" never launches a single
    process. With retries=2 the skip branch is reachable three times; the
    ``attempt == 0`` guard plus ``break`` must collapse that into one 143
    record. Without the guard the summary grows one phantom attempt per retry.
    """
    workflow = _workflow(
        monkeypatch,
        runner.Task("first", ("first",)),
        runner.Task("second", ("second",)),
        retries=2,
    )
    launched: list[str] = []

    def fake_run(command, timeout):
        launched.append(command[0])
        os.kill(os.getpid(), signal.SIGTERM)
        return None, 0  # exits cleanly, but the run was cancelled

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "interrupt-before-second") == 1
    assert launched == ["first"], "second must never start"
    summary = _summary(capsys)
    second = [task for task in summary["tasks"] if task["name"] == "second"]
    assert second == [{"name": "second", "attempt": 1, "exit_code": 143}]


def test_sigterm_terminates_the_in_flight_child_and_cancels_the_run(state_dir, monkeypatch):
    """WORKER-BUG: the signal handler can never see the running process.

    ``run_workflow`` binds ``child`` only from the *return value* of
    ``_run_task`` (runner.py:155), but ``_run_task`` creates the Popen itself and
    returns only after ``wait()`` finishes. So for the whole window in which a
    child is actually running, the handler's ``child`` is still None (or the
    previous task's already-exited process) and ``_stop_process`` is a no-op.

    Consequences, both reproduced here with a real subprocess:
      * SIGTERM does not stop the running task - it runs to completion;
      * because that task then exits 0, the run is reported "success" with exit
        code 0 even though cancellation was requested.

    Uses the real ``_run_task`` on purpose: a monkeypatched ``_run_task`` hides
    this defect entirely, which is why earlier passes missed it.
    """
    sleep_seconds = 3.0
    workflow = _workflow(
        monkeypatch,
        runner.Task("first", (sys.executable, "-c", f"import time; time.sleep({sleep_seconds})")),
        retries=0,
    )
    seen: list[object] = []
    real_stop = runner._stop_process

    def recording_stop(child):
        seen.append(child)
        real_stop(child)

    monkeypatch.setattr(runner, "_stop_process", recording_stop)

    killer = threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM))
    killer.daemon = True
    killer.start()
    started = time.monotonic()
    try:
        exit_code = runner.run_workflow(workflow.dag_id, "real-sigterm")
    finally:
        killer.cancel()
    elapsed = time.monotonic() - started

    assert seen, "the SIGTERM handler must reach _stop_process"
    assert seen[0] is not None, (
        "handler saw no child: run_workflow binds `child` only after _run_task returns"
    )
    assert elapsed < sleep_seconds, (
        f"SIGTERM must kill the in-flight child; ran the full {sleep_seconds}s ({elapsed:.1f}s)"
    )
    assert exit_code == 1, "a cancelled run must not report success"


def test_child_started_hook_is_live_during_a_run_and_cleared_afterwards(
    state_dir, monkeypatch, capsys
):
    """3ffa4af's child hook is module-global state; it must not leak past a run.

    ``_run_task`` now reports its Popen through the module-level
    ``_child_started`` hook. The hook has to be live while a task runs --
    otherwise the SIGTERM handler is blind again, which is the defect 3ffa4af
    fixed -- and it must be restored afterwards so a finished run's closure
    cannot keep mutating its dead ``child`` or pin that process object.
    """
    assert runner._child_started is None, "hook must start clean"
    _workflow(monkeypatch, runner.Task("only", ("only",)))
    during: list[object] = []

    def fake_run(command, timeout):
        during.append(runner._child_started)
        return None, 0

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow("korean_rental_cleanup", "hook-clean") == 0
    _summary(capsys)

    assert during and during[0] is not None, "hook must be live while a task runs"
    assert runner._child_started is None, "hook leaked past the run"


def test_child_started_hook_is_cleared_when_the_workflow_raises(state_dir, monkeypatch, capsys):
    """The hook restore shares the ``finally`` that restores the signal handlers.

    An exception mid-run must not strand the global pointing at a dead run's
    closure; the next run would then have two writers for its ``child``.
    """
    _workflow(monkeypatch, runner.Task("only", ("only",)))

    def boom(command, timeout):
        raise RuntimeError("popen exploded")

    monkeypatch.setattr(runner, "_run_task", boom)

    assert runner.run_workflow("korean_rental_cleanup", "hook-raise") == 1
    assert _summary(capsys)["status"] == "failed"
    assert runner._child_started is None, "hook leaked after an exception"


def test_interrupt_during_the_only_task_still_cancels_a_zero_exit_run(
    state_dir, monkeypatch, capsys
):
    """A task that exits 0 as the signal lands must not be reported as success.

    3ffa4af hoisted the ``if interrupted:`` check above the ``if exit_code:``
    branch, so cancellation wins even when the task itself succeeded. With a
    single task there is no following task to mark skipped and the ``continue``
    falls straight out of the loop, so this is the case where a missed
    ``status`` assignment would silently resurface as "success"/0.
    """
    _workflow(monkeypatch, runner.Task("only", ("only",)))

    def fake_run(command, timeout):
        os.kill(os.getpid(), signal.SIGTERM)
        return None, 0

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow("korean_rental_cleanup", "interrupt-last") == 1
    summary = _summary(capsys)
    assert summary["status"] == "cancelled"
    assert summary["tasks"] == [{"name": "only", "attempt": 1, "exit_code": 0}]


def test_sigterm_stops_the_running_task_not_an_earlier_finished_one(state_dir, monkeypatch, capsys):
    """The hook must hand over the *current* child, not a finished predecessor.

    Before 3ffa4af ``child`` only ever held what the previous ``_run_task``
    returned, so a signal arriving during task two could at best reach task
    one's already-exited process, where ``_stop_process`` returns immediately on
    its ``poll()`` guard. Uses the real ``_run_task`` with two real subprocesses
    -- the first exits at once, the second sleeps -- so the signal lands while
    the second is genuinely in flight.
    """
    sleep_seconds = 3.0
    _workflow(
        monkeypatch,
        runner.Task("quick", (sys.executable, "-c", "pass")),
        runner.Task("slow", (sys.executable, "-c", f"import time; time.sleep({sleep_seconds})")),
    )
    seen: list[object] = []
    real_stop = runner._stop_process

    def recording_stop(child):
        seen.append(child)
        real_stop(child)

    monkeypatch.setattr(runner, "_stop_process", recording_stop)

    killer = threading.Timer(0.6, lambda: os.kill(os.getpid(), signal.SIGTERM))
    killer.daemon = True
    killer.start()
    started = time.monotonic()
    try:
        assert runner.run_workflow("korean_rental_cleanup", "stale-child") == 1
    finally:
        killer.cancel()
    elapsed = time.monotonic() - started
    _summary(capsys)

    assert seen, "the SIGTERM handler must reach _stop_process"
    assert seen[-1] is not None, "handler saw no child at all"
    assert "time.sleep" in " ".join(seen[-1].args), (
        f"handler got a stale child, not the running task: {seen[-1].args!r}"
    )
    assert elapsed < sleep_seconds, (
        f"the running task survived SIGTERM ({elapsed:.1f}s of {sleep_seconds}s)"
    )


def test_signal_handlers_are_restored_after_a_run(state_dir, monkeypatch, capsys):
    _workflow(monkeypatch, runner.Task("cleanup", ("cleanup",)))
    monkeypatch.setattr(runner, "_run_task", lambda command, timeout: (None, 0))
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}

    assert runner.run_workflow("korean_rental_cleanup", "handlers") == 0
    capsys.readouterr()

    assert {sig: signal.getsignal(sig) for sig in before} == before


def test_unexpected_error_still_prints_a_summary_and_fails(state_dir, monkeypatch, capsys):
    _workflow(monkeypatch, runner.Task("cleanup", ("cleanup",)))

    def boom(command, timeout):
        raise RuntimeError("popen exploded")

    monkeypatch.setattr(runner, "_run_task", boom)

    assert runner.run_workflow("korean_rental_cleanup", "boom") == 1
    captured = capsys.readouterr()
    summary = json.loads(captured.out.strip())
    assert summary["status"] == "failed"
    assert summary["tasks"] == []
    assert "RuntimeError: popen exploded" in captured.err


def test_default_run_id_is_generated_when_omitted(state_dir, monkeypatch, capsys):
    _workflow(monkeypatch, runner.Task("cleanup", ("cleanup",)))
    monkeypatch.setattr(runner, "_run_task", lambda command, timeout: (None, 0))

    assert runner.run_workflow("korean_rental_cleanup") == 0
    assert _summary(capsys)["run_id"].startswith("scheduled__")


def test_lock_is_released_so_the_next_invocation_can_run(state_dir, monkeypatch, capsys):
    _workflow(monkeypatch, runner.Task("cleanup", ("cleanup",)))
    monkeypatch.setattr(runner, "_run_task", lambda command, timeout: (None, 0))

    assert runner.run_workflow("korean_rental_cleanup", "first") == 0
    assert runner.run_workflow("korean_rental_cleanup", "second") == 0
    statuses = [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()]
    assert statuses == ["success", "success"]


# --------------------------------------------------------------------------
# CLI surface
# --------------------------------------------------------------------------


def test_main_run_forwards_workflow_and_run_id(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        runner, "run_workflow", lambda dag, run_id: calls.append((dag, run_id)) or 7
    )

    assert runner.main(["run", "korean_rental_cleanup", "--run-id", "abc"]) == 7
    assert calls == [("korean_rental_cleanup", "abc")]


@pytest.mark.parametrize("argv", [[], ["status"], ["history"], ["workflows"]])
def test_removed_subcommands_and_missing_command_are_rejected(argv):
    with pytest.raises(SystemExit) as excinfo:
        runner.main(argv)
    assert excinfo.value.code == 2


def test_main_rejects_unknown_workflow():
    with pytest.raises(SystemExit) as excinfo:
        runner.main(["run", "not_a_workflow"])
    assert excinfo.value.code == 2


def test_healthcheck_is_idempotent_and_does_not_truncate_the_lock(state_dir, monkeypatch):
    assert runner.main(["healthcheck"]) == 0
    lock = state_dir / "runner.lock"
    lock.write_text("marker", encoding="utf-8")

    assert runner.main(["healthcheck"]) == 0
    assert lock.read_text(encoding="utf-8") == "marker"
