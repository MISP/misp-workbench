import inspect

import pytest
import typer
from app.database import SessionLocal
from app.models.upgrade_job import UpgradeJob
from app.tests.api_tester import require_test_environment
from app.upgrade import checks, jobs
from app.upgrade.__main__ import app
from sqlalchemy import delete
from typer.testing import CliRunner


@pytest.fixture
def db():
    require_test_environment()
    with SessionLocal() as db:
        db.execute(delete(UpgradeJob))
        db.commit()
        yield db
        db.rollback()
        db.execute(delete(UpgradeJob))
        db.commit()


@pytest.fixture
def ran(monkeypatch):
    """Three jobs that only note they ran; ``ran.errors`` makes them fail."""

    class Ran(list):
        errors = {}

    ran = Ran()

    def job(name, **options):
        def run():
            ran.append(name)
            if name in ran.errors:
                raise ran.errors[name]

        return jobs.Job(name, name, "2026-01", run, **options)

    def use(**versions):
        monkeypatch.setattr(
            jobs,
            "JOBS",
            (
                job("a", version=versions.get("a", "1")),
                job("b", after=("a",), redo_after=("a",)),
                job("c"),
            ),
        )

    ran.use = use
    ran.errors = {}
    use()
    return ran


def test_each_job_runs_once(db, ran):
    assert jobs.run_pending(db, print) == []
    assert ran == ["a", "b", "c"]
    assert jobs.pending(db) == []
    assert jobs.run_pending(db, print) == []
    assert ran == ["a", "b", "c"]


def test_a_new_version_runs_again_with_what_builds_on_it(db, ran):
    jobs.run_pending(db, print)
    ran.clear()
    ran.use(a="2")
    assert jobs.run_pending(db, print) == []
    assert ran == ["a", "b"]


@pytest.mark.parametrize("error", [RuntimeError("boom"), typer.Exit(1)])
def test_a_failed_job_holds_back_only_what_needs_it(db, ran, error):
    ran.errors = {"a": error}
    assert jobs.run_pending(db, print) == ["a", "b"]
    assert ran == ["a", "c"]

    ran.clear()
    ran.errors = {}
    assert jobs.run_pending(db, print) == []
    assert ran == ["a", "b"]


def test_mark_done(db, ran):
    result = CliRunner().invoke(app, ["backfill", "--mark-done", "a"])
    assert result.exit_code == 0, result.output
    assert [job.name for job in jobs.pending(db)] == ["b", "c"]
    assert CliRunner().invoke(app, ["backfill", "--mark-done", "x"]).exit_code == 2


def test_bundled_lists_run_again_when_they_change(db, tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "SUBMODULES_DIR", tmp_path)
    ran = []
    job = jobs.Job("lists", "", "", lambda: ran.append(1), source="lists")
    monkeypatch.setattr(jobs, "JOBS", (job,))

    # A submodule that isn't there must not count as done.
    assert jobs.run_pending(db, print) == ["lists"]
    assert ran == []

    (tmp_path / "lists").mkdir()
    (tmp_path / "lists" / "one.json").write_text("{}")
    assert jobs.run_pending(db, print) == []
    assert jobs.pending(db) == []
    (tmp_path / "lists" / "one.json").write_text('{"version": 2}')
    assert jobs.pending(db) == [job]


def test_registry_is_consistent():
    names = [job.name for job in jobs.JOBS]
    assert len(set(names)) == len(names)
    for index, job in enumerate(jobs.JOBS):
        assert set(job.after) | set(job.redo_after) <= set(names[:index])


def test_every_queue_is_checked():
    from app.routers.diagnostics import CELERY_QUEUES

    assert set(checks.QUEUE_SERVICES) == set(CELERY_QUEUES)


# Called as a function, a command gets no defaults: an option left out is
# typer's description of it, which counts as true.
@pytest.mark.parametrize(
    "job, command, options",
    [
        ("normalise-attributes", "normalise_attributes", {"wait": True}),
        (
            "backfill-ja4",
            "backfill_ja4",
            {"dry_run": False, "skip_correlations": False},
        ),
        ("load-warninglists", "load_warninglists", {"evaluate": True}),
        ("backfill-deleted-events", "backfill_deleted_events", {"dry_run": False}),
        (
            "sync-event-counts",
            "sync_event_counts",
            {"event_uuid": None, "dry_run": False},
        ),
        ("rebuild-indicators", "rebuild_indicators", {"wait": 1800}),
    ],
)
def test_jobs_give_commands_every_option(monkeypatch, job, command, options):
    from app.cli import __main__ as cli

    assert set(inspect.signature(getattr(cli, command)).parameters) == set(options)
    calls = []
    monkeypatch.setattr(cli, command, lambda **given: calls.append(given))
    _run(job)
    assert calls == [options]


def _run(name):
    next(job for job in jobs.JOBS if job.name == name).run()


def test_lists_that_do_not_load_are_a_failure(monkeypatch):
    from app.repositories import users
    from app.worker import tasks

    loaded = {"value": True}
    monkeypatch.setattr(tasks, "load_taxonomies", lambda: loaded["value"])
    monkeypatch.setattr(tasks, "load_galaxies", lambda user_id: loaded["value"])
    monkeypatch.setattr(users, "get_users", lambda db, skip, limit: ["user"])
    _run("load-taxonomies")
    _run("load-galaxies")

    loaded["value"] = False
    for name in ("load-taxonomies", "load-galaxies"):
        with pytest.raises(jobs.JobFailed, match="see the error above"):
            _run(name)

    monkeypatch.setattr(users, "get_users", lambda db, skip, limit: [])
    with pytest.raises(jobs.JobFailed, match="create-user"):
        _run("load-galaxies")


def test_lookup_cache_waits_for_a_rebuild_that_is_running(monkeypatch):
    from app.repositories import lookup

    slept, results = [], [None, None, 0]
    monkeypatch.setattr(jobs.time, "sleep", slept.append)
    monkeypatch.setattr(lookup, "rebuild_cache", lambda: results.pop(0))
    _run("rebuild-lookup-cache")
    assert (results, len(slept)) == ([], 2)

    monkeypatch.setattr(lookup, "rebuild_cache", lambda: None)
    with pytest.raises(jobs.JobFailed, match="still running"):
        _run("rebuild-lookup-cache")
