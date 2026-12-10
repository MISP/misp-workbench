"""Previewing an export before it is created, and auditing export changes (#481)."""

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import auth
from app.models import audit_log as audit_log_models
from app.models import detection_profile as profile_models
from app.models import export as export_models
from app.repositories import exports as exports_repository
from app.repositories import indicators
from app.repositories import runtime_settings as runtime_settings_repository
from app.repositories import stream_exports
from app.services.opensearch import get_opensearch_client
from app.services.redis import get_redis_client
from app.tests.api.test_indicators import _attribute, _event, _refresh, _reset_redis
from app.tests.api_tester import ApiTester

EVENT = "efefefef-0000-4000-8000-000000000001"
DOMAINS = [f"c2-{i:02d}.preview.example" for i in range(25)]
IP = "185.220.101.77"
CREATE = ["exports:create"]


def _uuid(i: int) -> str:
    return f"efefefef-1000-4000-8000-{i:012d}"


class TestExportPreview(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup):
        client = get_opensearch_client()
        _reset_redis()
        client.index(
            index="misp-events",
            id=EVENT,
            body=_event(
                EVENT,
                source={"type": "local", "id": None, "name": None},
                organisation={"name": "Preview Org"},
                tags=["tlp:green"],
            ),
        )
        docs = [
            _attribute(_uuid(i), EVENT, "domain", value)
            for i, value in enumerate(DOMAINS)
        ]
        docs.append(_attribute(_uuid(99), EVENT, "ip-dst", IP))
        # The same value twice: once in the line formats.
        docs.append(_attribute(_uuid(98), EVENT, "ip-src", IP))
        for doc in docs:
            client.index(index="misp-attributes", id=doc["uuid"], body=doc)
        _refresh("misp-events", "misp-attributes")
        indicators.rebuild()
        _refresh(indicators.INDEX)
        yield
        _reset_redis()

    def _preview(self, client, token, **body):
        response = client.post(
            "/exports/preview",
            json={"query": "*", **body},
            headers={"Authorization": "Bearer " + token},
        )
        return response

    @pytest.mark.parametrize("scopes", [CREATE])
    def test_a_format_s_first_lines(
        self, client: TestClient, auth_token: auth.Token, db: Session
    ):
        suricata = self._preview(
            client,
            auth_token,
            query="type:domain",
            index_target="attributes",
            format="suricata",
            format_options={"rule_action": "drop"},
        ).json()
        assert suricata["error"] is None
        assert (suricata["matching"], suricata["unit"]) == (25, "attributes")
        lines = suricata["sample"].splitlines()
        assert len(lines) == exports_repository.PREVIEW_RECORDS
        assert all(line.startswith("drop ") for line in lines)
        assert suricata["truncated"] is True
        assert suricata["sample_records"] is None

        rpz = self._preview(
            client,
            auth_token,
            query=f'value:"{DOMAINS[0]}"',
            index_target="indicators",
            format="rpz",
            format_options={"rpz_policy": "redirect", "rpz_redirect": "garden.test"},
        ).json()
        assert rpz["unit"] == "indicators"
        assert f"{DOMAINS[0]} CNAME garden.test." in rpz["sample"]
        assert rpz["truncated"] is False

        csv = self._preview(
            client,
            auth_token,
            query="type:ip*",
            index_target="attributes",
            format="csv",
        ).json()
        assert csv["matching"] == 2
        assert csv["sample_records"] == 2
        assert csv["sample"].splitlines()[0].startswith("uuid,event_uuid")
        assert csv["truncated"] is False

        records = self._preview(
            client, auth_token, index_target="attributes", format="json"
        ).json()
        assert records["matching"] == 27
        assert records["sample_records"] == exports_repository.PREVIEW_RECORDS
        assert records["truncated"] is True
        # Indented to be read.
        assert len(json.loads(records["sample"])) == exports_repository.PREVIEW_RECORDS
        assert records["sample"].startswith("[\n")

        # Nothing created.
        assert db.query(export_models.Export).count() == 0

    @pytest.mark.parametrize("scopes", [CREATE])
    def test_lines_are_values(self, client: TestClient, auth_token: auth.Token):
        text = self._preview(
            client,
            auth_token,
            query="type:ip*",
            index_target="attributes",
            format="text",
        ).json()
        # Two attributes, one value: one line.
        assert text["matching"] == 2
        assert text["sample"] == f"{IP}\n"
        assert text["truncated"] is False

    @pytest.mark.parametrize("scopes", [CREATE])
    def test_exactly_a_sample_is_not_truncated(
        self, client: TestClient, auth_token: auth.Token, monkeypatch
    ):
        monkeypatch.setattr(exports_repository, "PREVIEW_RECORDS", len(DOMAINS))
        text = self._preview(
            client,
            auth_token,
            query="type:domain",
            index_target="attributes",
            format="text",
        ).json()
        assert len(text["sample"].splitlines()) == len(DOMAINS)
        assert text["truncated"] is False
        monkeypatch.setattr(exports_repository, "PREVIEW_RECORDS", len(DOMAINS) - 1)
        shorter = self._preview(
            client,
            auth_token,
            query="type:domain",
            index_target="attributes",
            format="text",
        ).json()
        assert shorter["truncated"] is True

    @pytest.mark.parametrize("scopes", [CREATE])
    def test_a_profile_s_indicators(
        self, client: TestClient, auth_token: auth.Token, db: Session
    ):
        # Profiles outlive the test database wipe: removed when done.
        db.query(profile_models.DetectionProfile).filter_by(
            name="preview profile"
        ).delete()
        profile = profile_models.DetectionProfile(
            name="preview profile",
            granularity="indicators",
            rules={"types": ["ip-dst"]},
            created_at=datetime.now(timezone.utc),
        )
        db.add(profile)
        db.commit()
        try:
            self._check_profile(client, auth_token, profile.id)
        finally:
            db.delete(profile)
            db.commit()

    def _check_profile(self, client, auth_token, profile_id):
        zeek = self._preview(
            client, auth_token, profile_id=profile_id, format="zeek"
        ).json()
        assert zeek["error"] is None
        assert (zeek["matching"], zeek["unit"]) == (1, "indicators")
        assert zeek["sample"].splitlines()[0].startswith("#fields")
        assert zeek["sample"].splitlines()[1].startswith(f"{IP}\tIntel::ADDR")

        missing = self._preview(client, auth_token, profile_id=999999, format="zeek")
        assert missing.json()["error"] == "Detection profile not found"

    @pytest.mark.parametrize("scopes", [CREATE])
    def test_errors(self, client: TestClient, auth_token: auth.Token):
        bad_query = self._preview(
            client, auth_token, query="type:(", index_target="attributes"
        )
        assert bad_query.status_code == status.HTTP_200_OK
        assert "type:(" in bad_query.json()["error"]
        assert bad_query.json()["sample"] == ""

        # The rules of a new export: a line format has no lines for events.
        refused = self._preview(
            client, auth_token, index_target="events", format="text"
        )
        assert refused.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        # A MISP export's distribution isn't needed to preview it.
        misp = self._preview(
            client, auth_token, index_target="attributes", format="misp"
        )
        assert misp.status_code == status.HTTP_200_OK, misp.text
        assert '"Event"' in misp.json()["sample"]

    @pytest.mark.parametrize("scopes", [CREATE])
    def test_takes_an_export_slot(
        self,
        client: TestClient,
        auth_token: auth.Token,
        db: Session,
        api_tester_user,
        monkeypatch,
    ):
        os_client = get_opensearch_client()
        key = f"exports:active:{api_tester_user.id}"
        redis = get_redis_client()
        redis.delete(key)
        runtime_settings_repository.set_setting(
            db, "exports", {"max_concurrent_per_user": 1}
        )
        try:
            # A streamed preview gives back its slot and its snapshot.
            done = self._preview(
                client, auth_token, index_target="attributes", format="text"
            )
            assert done.json()["sample"], done.text
            assert redis.zcard(key) == 0
            assert os_client.get_all_pits().get("pits", []) == []

            running = stream_exports.acquire_slot(api_tester_user.id, 1)
            busy = self._preview(
                client, auth_token, index_target="attributes", format="text"
            )
            assert busy.status_code == status.HTTP_200_OK
            assert "exports running" in busy.json()["error"]
            assert busy.json()["sample"] == ""
            # The formats built in memory open no snapshot and need no slot.
            csv = self._preview(
                client, auth_token, index_target="attributes", format="csv"
            )
            assert csv.json()["error"] is None
            running.release()

            def refuse(*args, **kwargs):
                raise stream_exports.SnapshotUnavailable("too many PITs")

            monkeypatch.setattr(stream_exports, "open_snapshot", refuse)
            refused = self._preview(
                client, auth_token, index_target="attributes", format="text"
            )
            assert "unavailable" in refused.json()["error"]
            # The slot taken for it is given back.
            assert redis.zcard(key) == 0
        finally:
            runtime_settings_repository.delete_setting(db, "exports")
            redis.delete(key)

    @pytest.mark.parametrize("scopes", [["exports:read"]])
    def test_takes_the_create_scope(self, client: TestClient, auth_token: auth.Token):
        response = self._preview(client, auth_token, index_target="attributes")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


class TestExportAudit(ApiTester):
    def _actions(self, db: Session):
        rows = (
            db.query(audit_log_models.AuditLog)
            .filter(audit_log_models.AuditLog.resource_type == "export")
            .order_by(audit_log_models.AuditLog.id)
            .all()
        )
        return [(row.action, row.metadata_) for row in rows]

    @pytest.mark.parametrize("scopes", [["exports:create", "exports:delete"]])
    def test_changes_are_audited(
        self, client: TestClient, auth_token: auth.Token, db: Session
    ):
        headers = {"Authorization": "Bearer " + auth_token}

        class _FakeResult:
            id = "audit-task-id"

        with patch(
            "app.worker.tasks.run_export.delay", return_value=_FakeResult()
        ), patch("app.repositories.exports.delete_export_artifact"), patch(
            "app.repositories.exports._register_export_schedule",
            return_value="export-schedule",
        ), patch(
            "app.repositories.exports._unregister_export_schedule"
        ):
            created = client.post(
                "/exports/",
                json={
                    "name": "Audited",
                    "query": "type:ip-dst",
                    "index_target": "attributes",
                    "format": "csv",
                },
                headers=headers,
            ).json()
            export_id = created["id"]
            client.patch(
                f"/exports/{export_id}",
                json={"name": "Audited (domains)", "query": "type:domain"},
                headers=headers,
            )
            # Nothing changes: nothing recorded.
            client.patch(
                f"/exports/{export_id}", json={"query": "type:domain"}, headers=headers
            )
            client.patch(
                f"/exports/{export_id}/schedule",
                json={"schedule_enabled": False},
                headers=headers,
            )
            deleted = client.delete(f"/exports/{export_id}", headers=headers)
        assert deleted.status_code == status.HTTP_204_NO_CONTENT

        actions = self._actions(db)
        assert [action for action, _ in actions] == [
            "export.created",
            "export.updated",
            "export.schedule_updated",
            "export.deleted",
        ]
        created_meta = actions[0][1]
        assert (created_meta["name"], created_meta["query"]) == (
            "Audited",
            "type:ip-dst",
        )
        assert actions[1][1]["changes"] == {
            "name": {"from": "Audited", "to": "Audited (domains)"},
            "query": {"from": "type:ip-dst", "to": "type:domain"},
        }
        assert actions[1][1]["rerun"] is True
        assert actions[2][1]["schedule_enabled"] is False
        assert actions[3][1]["query"] == "type:domain"
        assert all(
            row.resource_id == export_id
            for row in db.query(audit_log_models.AuditLog).filter(
                audit_log_models.AuditLog.resource_type == "export"
            )
        )
