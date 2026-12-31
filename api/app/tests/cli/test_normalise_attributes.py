from types import SimpleNamespace

import pytest
from app.cli import __main__ as cli
from app.services import normalisation
from typer.testing import CliRunner


@pytest.fixture
def reindex(monkeypatch):
    """A background run that reports ``statuses`` in turn."""
    statuses, slept = [], []
    monkeypatch.setattr(normalisation, "sync", lambda: None)
    monkeypatch.setattr(normalisation, "reapply", lambda: "node:1")
    monkeypatch.setattr(
        cli.correlations_repository, "reindex_status", lambda task: statuses.pop(0)
    )
    monkeypatch.setattr("time.sleep", slept.append)
    return SimpleNamespace(statuses=statuses, slept=slept)


def _status(completed, updated, failures=()):
    return {
        "completed": completed,
        "updated": updated,
        "total": 5,
        "failures": list(failures),
    }


def _invoke(*args):
    return CliRunner().invoke(cli.app, ["normalise-attributes", *args])


def test_only_starts_it_by_default(reindex):
    result = _invoke()
    assert result.exit_code == 0
    assert "OpenSearch task node:1" in result.output


def test_wait_follows_it_to_the_end(reindex):
    reindex.statuses += [_status(False, 2), _status(True, 5)]
    result = _invoke("--wait")
    assert result.exit_code == 0
    assert "2/5" in result.output
    assert "5 attribute(s) normalised, 0 failure(s)." in result.output
    assert len(reindex.slept) == 1


def test_wait_fails_when_attributes_did(reindex):
    reindex.statuses.append(_status(True, 4, ["bad document"]))
    result = _invoke("--wait")
    assert result.exit_code == 1
    assert "failed: bad document" in result.output
