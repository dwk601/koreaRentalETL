import fcntl
import json
from dataclasses import replace

from korean_rental_etl.scheduler import runner


def test_workflows_preserve_schedules_and_task_order():
    full = runner.WORKFLOWS["korean_rental_full_etl"]
    cleanup = runner.WORKFLOWS["korean_rental_cleanup"]

    assert full.schedule == "0 */6 * * *"
    assert full.retries == 1
    assert full.task_timeout_seconds == 14400
    assert full.run_timeout_seconds == 18000
    assert [task.name for task in full.tasks] == [
        "source_preflight",
        "extract",
        "transform",
        "load",
        "validate",
    ]
    assert next(task for task in full.tasks if task.name == "extract").continue_on_failure is True
    assert all(task.name != "health_check" for task in full.tasks)
    assert cleanup.schedule == "0 3 * * *"
    assert cleanup.retries == 2
    assert [task.command for task in cleanup.tasks] == [
        ("korean-rental-etl", "cleanup", "mark-stale", "--days", "14"),
        ("korean-rental-etl", "cleanup", "purge-pages", "--days", "90"),
    ]


def test_command_propagates_same_audit_identifiers():
    workflow = runner.WORKFLOWS["korean_rental_full_etl"]
    tasks = {task.name: task for task in workflow.tasks}

    assert runner._command_for(tasks["extract"], workflow, "run-1")[-4:] == [
        "--dag-id",
        "korean_rental_full_etl",
        "--run-id",
        "run-1",
    ]
    assert runner._command_for(tasks["validate"], workflow, "run-1")[-2:] == [
        "--run-id",
        "run-1",
    ]
    assert runner._command_for(tasks["source_preflight"], workflow, "run-1") == [
        "korean-rental-etl",
        "sources",
        "check",
    ]


def _summary(capsys):
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def test_successful_run_executes_in_order_and_prints_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    workflow = replace(
        runner.WORKFLOWS["korean_rental_full_etl"],
        tasks=(runner.Task("extract", ("extract",)), runner.Task("validate", ("validate",))),
        retries=0,
    )
    monkeypatch.setitem(runner.WORKFLOWS, workflow.dag_id, workflow)
    commands = []

    def fake_run(command, timeout):
        commands.append(command)
        return None, 0

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "manual-1") == 0
    assert commands == [
        ["extract", "--dag-id", workflow.dag_id, "--run-id", "manual-1"],
        ["validate", "--run-id", "manual-1"],
    ]
    assert _summary(capsys) == {
        "dag_id": workflow.dag_id,
        "run_id": "manual-1",
        "status": "success",
        "tasks": [
            {"name": "extract", "attempt": 1, "exit_code": 0},
            {"name": "validate", "attempt": 1, "exit_code": 0},
        ],
    }


def test_failed_task_retries_and_stops_following_tasks(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    workflow = replace(
        runner.WORKFLOWS["korean_rental_full_etl"],
        tasks=(runner.Task("source_preflight", ("preflight",)), runner.Task("load", ("load",))),
        retries=1,
        retry_delay_seconds=0,
    )
    monkeypatch.setitem(runner.WORKFLOWS, workflow.dag_id, workflow)
    commands = []

    def fake_run(command, timeout):
        commands.append(command)
        return None, 2

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "failed-1") == 1
    assert len(commands) == 2
    summary = _summary(capsys)
    assert summary["status"] == "failed"
    assert [task["attempt"] for task in summary["tasks"]] == [1, 2]


def test_failed_extract_allows_later_tasks_but_fails_workflow(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    workflow = replace(
        runner.WORKFLOWS["korean_rental_full_etl"],
        tasks=(
            runner.Task("extract", ("extract",), continue_on_failure=True),
            runner.Task("load", ("load",)),
        ),
        retries=0,
    )
    monkeypatch.setitem(runner.WORKFLOWS, workflow.dag_id, workflow)
    commands = []

    def fake_run(command, timeout):
        commands.append(command)
        return None, 2 if command[0] == "extract" else 0

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "extract-failed") == 1
    assert [command[0] for command in commands] == ["extract", "load"]
    summary = _summary(capsys)
    assert summary["status"] == "failed"
    assert summary["tasks"] == [
        {"name": "extract", "attempt": 1, "exit_code": 2},
        {"name": "load", "attempt": 1, "exit_code": 0},
    ]


def test_run_returns_75_when_lock_is_already_held(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    lock_path = runner.paths()
    with lock_path.open("w", encoding="utf-8") as held_lock:
        fcntl.flock(held_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert runner.run_workflow("korean_rental_cleanup", "locked") == 75

    assert capsys.readouterr().out == ""


def test_task_timeout_returns_124_and_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    workflow = replace(
        runner.WORKFLOWS["korean_rental_cleanup"],
        tasks=(runner.Task("cleanup", ("cleanup",)),),
        retries=0,
    )
    monkeypatch.setitem(runner.WORKFLOWS, workflow.dag_id, workflow)

    def fake_run(command, timeout):
        return None, 124

    monkeypatch.setattr(runner, "_run_task", fake_run)

    assert runner.run_workflow(workflow.dag_id, "timed-out") == 1
    summary = _summary(capsys)
    assert summary["tasks"] == [{"name": "cleanup", "attempt": 1, "exit_code": 124}]


def test_healthcheck_creates_writable_state(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    assert runner.main(["healthcheck"]) == 0
    assert (tmp_path / "state" / "runner.lock").exists()
