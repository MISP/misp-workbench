"""Unit tests for editing an export and for the feed's catch-up decision
(no database, no OpenSearch, no storage)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from app.repositories import exports as exports_repository
from app.schemas.export import ExportUpdate


def _export(**fields):
    values = dict(
        id=7,
        name="Feed",
        query="type:ip-dst",
        index_target="attributes",
        format="ndjson",
        distribution=None,
        incremental=True,
        profile_id=None,
        format_options=None,
        status="completed",
        error=None,
        storage_key="exports/export-7.ndjson",
        file_size=10,
        record_count=2,
        checksum="c" * 64,
        cursor=1700000000,
    )
    values.update(fields)
    return SimpleNamespace(**values)


def _update(db_export, deltas=(), **changes):
    db = MagicMock()
    with patch.object(
        exports_repository, "get_export_by_id", return_value=db_export
    ), patch.object(
        exports_repository, "_deltas", return_value=list(deltas)
    ), patch.object(
        exports_repository, "delete_export_artifact"
    ) as deleted, patch.object(
        exports_repository, "_check_profile"
    ):
        result, rerun = exports_repository.update_export(
            db, 7, 1, ExportUpdate(**changes)
        )
    return result, rerun, deleted, db


def test_rename_only():
    db_export = _export()
    result, rerun, deleted, _ = _update(db_export, name="New name")
    assert result.name == "New name"
    assert not rerun
    assert db_export.storage_key == "exports/export-7.ndjson"
    assert db_export.cursor == 1700000000
    deleted.assert_not_called()


def test_content_change_discards_artifact_and_deltas():
    delta = SimpleNamespace(storage_key="exports/export-7-delta-1.ndjson")
    db_export = _export()
    _, rerun, deleted, db = _update(db_export, deltas=[delta], query="type:domain")
    assert rerun
    assert db_export.query == "type:domain"
    assert db_export.status == "queued"
    assert db_export.storage_key is None
    assert db_export.cursor is None
    assert db_export.checksum is None
    assert sorted(c.args[0] for c in deleted.call_args_list) == [
        "exports/export-7-delta-1.ndjson",
        "exports/export-7.ndjson",
    ]
    db.delete.assert_called_once_with(delta)


def test_format_options_compare_normalised():
    # Stored before rpz_redirect existed: same options once normalised.
    db_export = _export(
        format="rpz",
        incremental=False,
        format_options={"rule_action": "alert", "rpz_policy": "nxdomain"},
    )
    _, rerun, _, _ = _update(db_export, format_options={"rpz_policy": "nxdomain"})
    assert not rerun
    _, rerun, _, _ = _update(db_export, format_options={"rpz_policy": "nodata"})
    assert rerun
    assert db_export.format_options["rpz_policy"] == "nodata"


def test_invalid_result_rejected_and_nothing_changes():
    db_export = _export()
    with pytest.raises(ValidationError):
        _update(db_export, format="csv")  # incremental needs ndjson
    assert db_export.format == "ndjson"
    assert db_export.status == "completed"


def test_running_export_content_change_refused_rename_allowed():
    db_export = _export(status="running")
    with pytest.raises(exports_repository.ExportBusy):
        _update(db_export, query="type:domain")
    assert db_export.query == "type:ip-dst"
    result, rerun, _, _ = _update(db_export, name="Renamed")
    assert result.name == "Renamed" and not rerun


def test_rename_works_on_a_row_the_rules_now_reject():
    # An old row the current rules would refuse can still be renamed.
    db_export = _export(format="csv", incremental=True)
    result, rerun, _, _ = _update(db_export, name="Renamed")
    assert result.name == "Renamed" and not rerun


@pytest.mark.parametrize(
    "changes",
    [{"name": "  "}, {"query": ""}, {"name": None}, {"format": None}],
)
def test_update_schema_refuses_emptying(changes):
    with pytest.raises(ValidationError):
        ExportUpdate(**changes)


def _feed_deltas(cursor, deltas, since):
    with patch.object(exports_repository, "_deltas", return_value=deltas):
        return exports_repository.get_feed_deltas(
            MagicMock(), SimpleNamespace(id=7, cursor=cursor), since
        )


def test_feed_behind_cursor_without_deltas_starts_over():
    # The deltas were discarded by an edit: the consumer must re-download.
    assert _feed_deltas(200, [], since=100) is None
    assert _feed_deltas(200, [], since=200) == []


def test_feed_deltas_unchanged_otherwise():
    d1 = SimpleNamespace(since=100, until=200)
    d2 = SimpleNamespace(since=200, until=300)
    assert _feed_deltas(300, [d1, d2], since=100) == [d1, d2]
    assert _feed_deltas(300, [d1, d2], since=200) == [d2]
    assert _feed_deltas(300, [d2], since=100) is None
    assert _feed_deltas(300, [d1, d2], since=300) == []
