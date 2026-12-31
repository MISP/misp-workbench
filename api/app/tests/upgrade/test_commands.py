"""The commands scripts/upgrade.sh runs, and relies on the exit code of."""

from types import SimpleNamespace

import pytest
from app.database import engine
from app.tests.api_tester import require_test_environment
from app.upgrade import checks, jobs, migrations, opensearch
from app.upgrade.__main__ import app
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from sqlalchemy import text
from typer.testing import CliRunner


def invoke(*args):
    return CliRunner().invoke(app, list(args))


@pytest.fixture
def state(monkeypatch):
    """What is left to do, as the commands see it. Nothing, to begin with."""
    state = SimpleNamespace(
        revisions=[], changes=[], conflicts=[], backfills=[], dry_runs=[], calls=[]
    )

    class Setup:
        def __init__(self, client, dry_run=False, report=None):
            state.dry_runs.append(dry_run)
            self.changes, self.conflicts = state.changes, state.conflicts

        def run(self):
            return self

    monkeypatch.setattr(opensearch, "connect", lambda wait=0: "client")
    monkeypatch.setattr(opensearch, "Setup", Setup)
    monkeypatch.setattr(migrations, "pending", lambda connection: state.revisions)
    monkeypatch.setattr(jobs, "pending", lambda db: state.backfills)
    return state


def test_pending_migrations():
    require_test_environment()
    with engine.connect() as connection:
        assert migrations.pending(connection) == []
        connection.execute(
            text("UPDATE alembic_version SET version_num = 'd9e0f1a2b3c4'")
        )
        pending = migrations.pending(connection)
        connection.rollback()
    # Oldest first.
    assert [line.split()[0] for line in pending[:2]] == ["e0f1a2b3c4d5", "f1a2b3c4d5e6"]


def test_plan_lists_what_is_left_without_doing_it(state):
    state.revisions = ["abc add things"]
    state.changes = ["create index x"]
    state.conflicts = ["x: field y is keyword, should be long"]
    state.backfills = [jobs.Job("job", "Do it", "2026-01", lambda: 1 / 0)]

    result = invoke("plan")

    assert result.exit_code == 0, result.output
    for line in (
        "Database migrations: 1\n  - abc add things",
        "OpenSearch changes: 1\n  - create index x",
        "need a manual reindex: 1\n  - x: field y",
        "Data backfills: 1\n  - job: Do it (since 2026-01)",
    ):
        assert line in result.output
    assert state.dry_runs == [True]


def test_plan_with_nothing_left(state):
    result = invoke("plan")
    assert result.output.count(": none") == 3
    assert "reindex" not in result.output


def test_brief_plan_names_only_the_steps_to_run(state):
    """scripts/upgrade.sh reads this line."""
    assert invoke("plan", "--brief").output.strip() == "pending:"
    state.revisions, state.backfills = ["abc"], ["job"]
    assert invoke("plan", "--brief").output == "pending: migrations backfills\n"


@pytest.mark.parametrize("production", [True, False])
def test_opensearch_sets_up_dashboards_when_asked(state, monkeypatch, production):
    monkeypatch.setattr(opensearch, "production", lambda: production)
    monkeypatch.setattr(
        opensearch, "set_dashboards_password", lambda c: state.calls.append("user")
    )
    monkeypatch.setattr(
        opensearch, "import_saved_objects", lambda r: state.calls.append("objects")
    )
    options = ("opensearch", "--dashboards-user", "--saved-objects")

    assert "up to date" in invoke("opensearch").output
    assert invoke(*options, "--dry-run").exit_code == 0
    assert state.calls == []
    assert state.dry_runs == [False, True]

    assert invoke(*options).exit_code == 0
    assert state.calls == (["user", "objects"] if production else ["objects"])


@pytest.mark.parametrize(
    "error",
    [
        KeyError("OPENSEARCH_DASHBOARDS_PASSWORD"),
        OpenSearchConnectionError("N/A", "refused", None),
    ],
)
def test_dashboards_user_is_optional(state, monkeypatch, error):
    def fail(client):
        raise error

    monkeypatch.setattr(opensearch, "production", lambda: True)
    monkeypatch.setattr(opensearch, "set_dashboards_password", fail)
    result = invoke("opensearch", "--dashboards-user")
    assert result.exit_code == 0
    assert "WARNING: dashboards_system user not set" in result.output


def test_backfill_fails_when_a_job_did(monkeypatch):
    monkeypatch.setattr(jobs, "run_pending", lambda db, report: [])
    assert invoke("backfill").exit_code == 0
    monkeypatch.setattr(jobs, "run_pending", lambda db, report: ["a", "b"])
    result = invoke("backfill")
    assert result.exit_code == 1
    assert "Not completed: a, b" in result.output


def test_check(state, monkeypatch):
    asked = []

    def api_problem(wait, urls):
        asked.append(urls)
        return state.api

    state.api, state.queues = None, []
    monkeypatch.setattr(checks, "api_problem", api_problem)
    monkeypatch.setattr(checks, "queues_without_consumer", lambda wait: state.queues)

    assert invoke("check").exit_code == 0
    assert invoke("check", "--api-url", "http://x/health").exit_code == 0
    assert asked == [None, ["http://x/health"]]

    state.revisions, state.changes = ["abc"], ["create index x"]
    state.api, state.queues = "refused", ["bulk"]
    result = invoke("check")
    assert result.exit_code == 1
    assert result.output.count("PROBLEM: ") == 4
    assert "Is the bulk-worker service running?" in result.output
    assert "are fine" not in result.output


@pytest.mark.parametrize("problem", ["revisions", "changes"])
def test_check_fails_for_a_single_problem(state, monkeypatch, problem):
    monkeypatch.setattr(checks, "api_problem", lambda wait, urls: None)
    monkeypatch.setattr(checks, "queues_without_consumer", lambda wait: [])
    setattr(state, problem, ["something"])
    assert invoke("check").exit_code == 1
