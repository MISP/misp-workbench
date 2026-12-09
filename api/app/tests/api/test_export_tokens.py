"""Exports fetched by security tools at /export/{token}, as firewalls fetch
an EDL: the token in the URL is the only credential, for one export only."""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import auth
from app.models import audit_log as audit_log_models
from app.models import export as export_models
from app.models import organisation as organisation_models
from app.models import role as role_models
from app.models import user as user_models
from app.repositories import exports as exports_repository
from app.routers.exports import RedactTokens
from app.tests.api.test_export_feeds import (
    IP_1,
    IP_2,
    _attribute,
    _index,
    _ndjson,
    _past_this_second,
    _update,
)
from app.tests.api_tester import ApiTester

MANAGE = ["exports:read", "exports:create"]


def test_tokens_are_kept_out_of_access_logs():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("192.0.2.1:5000", "GET", "/export/exp_secret-Value_1?since=5", "1.1", 200),
        None,
    )
    RedactTokens().filter(record)
    assert "secret" not in record.getMessage()
    assert "/export/<token>?since=5" in record.getMessage()


class TestExportTokens(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup):
        _index(
            _attribute(IP_1, "ip-dst", "198.51.100.1"),
            _attribute(IP_2, "ip-dst", "198.51.100.2"),
        )
        _past_this_second()
        yield

    @pytest.fixture(scope="class", autouse=True)
    def owner_can_read_exports(self, db: Session, api_tester_user):
        # A token reads with its owner's rights, which come from their role,
        # not from the test's JWT scopes.
        role = role_models.Role(id=41, name="export tokens owner", scopes=["exports:*"])
        db.add(role)
        db.commit()
        original_role = api_tester_user.role_id
        api_tester_user.role_id = role.id
        db.commit()
        yield
        api_tester_user.role_id = original_role
        db.commit()
        db.delete(role)
        db.commit()

    @pytest.fixture
    def other_user_token(self, db: Session):
        org = organisation_models.Organisation(
            name="export tokens other organisation",
            date_created="2020-01-01 01:01:01",
            date_modified="2020-01-01 01:01:01",
            type="test",
            sector="test",
            nationality="test",
            created_by=1,
            local=True,
            uuid="3c0d5e2f-6a7b-4c8d-9e0f-1a2b3c4d5e6f",
        )
        db.add(org)
        db.commit()
        user = user_models.User(
            org_id=org.id, role_id=3, email="export-other@org.test", hashed_password="x"
        )
        db.add(user)
        db.commit()
        yield auth.create_access_token(
            data={"sub": user.email, "scopes": MANAGE},
            expires_delta=timedelta(hours=1),
        )
        db.delete(user)
        db.delete(org)
        db.commit()

    def _export(self, db: Session, user, **fields) -> export_models.Export:
        db_export = export_models.Export(
            user_id=user.id,
            name=fields.pop("name", "for the proxy"),
            query="type:ip-dst",
            index_target="attributes",
            status="queued",
            created_at=datetime.now(timezone.utc),
            **fields,
        )
        db.add(db_export)
        db.commit()
        db.refresh(db_export)
        return db_export

    def _run(self, db: Session, db_export):
        exports_repository.run_export(db, db_export.id)
        db.refresh(db_export)
        assert db_export.status == "completed", db_export.error
        return db_export

    def _audited(self, db: Session, action: str) -> list:
        return (
            db.query(audit_log_models.AuditLog)
            .filter(audit_log_models.AuditLog.action == action)
            .all()
        )

    @pytest.mark.parametrize("scopes", [MANAGE + ["exports:delete"]])
    def test_fetch_an_export_with_its_token(
        self,
        client: TestClient,
        auth_token: auth.Token,
        db: Session,
        api_tester_user,
        other_user_token,
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        db_export = self._export(db, api_tester_user, format="text")

        created = client.post(
            f"/exports/{db_export.id}/tokens",
            json={"name": "proxy-01"},
            headers=headers,
        )
        assert created.status_code == status.HTTP_201_CREATED, created.text
        value = created.json()["token"]
        path = created.json()["path"]
        assert path == f"/export/{value}"
        assert value.startswith("exp_")
        stored = db.get(export_models.ExportToken, created.json()["id"])
        assert value not in (stored.token_hash, stored.prefix)
        listed = client.get(f"/exports/{db_export.id}/tokens", headers=headers).json()
        assert [t["name"] for t in listed] == ["proxy-01"]
        assert "token" not in listed[0]

        # Nothing to serve before the first run.
        not_yet = client.get(path)
        assert not_yet.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert not_yet.headers["retry-after"] == "60"

        self._run(db, db_export)
        fetched = client.get(path)
        assert fetched.status_code == status.HTTP_200_OK
        assert sorted(fetched.text.split()) == ["198.51.100.1", "198.51.100.2"]
        assert fetched.headers["etag"] == f'"{db_export.checksum}"'
        unchanged = client.get(path, headers={"If-None-Match": fetched.headers["etag"]})
        assert unchanged.status_code == status.HTTP_304_NOT_MODIFIED
        assert client.get(path, params={"since": 1}).status_code == 409

        # A re-run keeps serving the previous file until it's replaced.
        exports_repository.requeue_export(db, db_export.id, api_tester_user.id)
        assert client.get(path).status_code == status.HTTP_200_OK

        db.refresh(stored)
        assert stored.use_count == 5
        assert stored.last_used_at is not None
        fetches = self._audited(db, "export.fetched")
        assert sorted(a.metadata_["status"] for a in fetches) == [
            200,
            200,
            304,
            409,
            503,
        ]
        assert {a.actor_type for a in fetches} == {"export_token"}
        assert {a.actor_credential_id for a in fetches} == {stored.id}

        # The token opens this export and nothing else.
        as_bearer = {"Authorization": "Bearer " + value}
        assert client.get("/exports/", headers=as_bearer).status_code == 401
        assert (
            client.get(
                f"/exports/{db_export.id}/download", headers=as_bearer
            ).status_code
            == 401
        )
        assert client.get("/export/exp_not-a-token").status_code == 404
        assert client.get("/export/edl_not-an-export-token").status_code == 404

        # Exports are their owner's: another user can't manage its tokens.
        other = {"Authorization": "Bearer " + other_user_token}
        assert (
            client.get(f"/exports/{db_export.id}/tokens", headers=other).status_code
            == 404
        )
        assert (
            client.post(
                f"/exports/{db_export.id}/tokens", json={"name": "x"}, headers=other
            ).status_code
            == 404
        )

        # Revoked: gone at once, and the refusal is audited.
        revoked = client.delete(
            f"/exports/{db_export.id}/tokens/{stored.id}", headers=headers
        )
        assert revoked.status_code == status.HTTP_204_NO_CONTENT
        assert client.get(path).status_code == status.HTTP_404_NOT_FOUND
        assert [
            a.metadata_["reason"] for a in self._audited(db, "export.fetch_refused")
        ] == ["revoked"]
        assert {a.action for a in self._audited(db, "export.token_created")} == {
            "export.token_created"
        }
        assert len(self._audited(db, "export.token_revoked")) == 1

        # Limited to addresses the test client isn't at; expired.
        limited = client.post(
            f"/exports/{db_export.id}/tokens",
            json={"name": "only-from", "allowed_ips": ["192.0.2.0/24"]},
            headers=headers,
        ).json()
        assert client.get(limited["path"]).status_code == status.HTTP_403_FORBIDDEN
        expired = client.post(
            f"/exports/{db_export.id}/tokens", json={"name": "expired"}, headers=headers
        ).json()
        db.get(export_models.ExportToken, expired["id"]).expires_at = datetime.now(
            timezone.utc
        ) - timedelta(minutes=1)
        db.commit()
        assert client.get(expired["path"]).status_code == status.HTTP_404_NOT_FOUND

        # Deleting the export takes its tokens with it.
        deleted = client.delete(f"/exports/{db_export.id}", headers=headers)
        assert deleted.status_code == status.HTTP_204_NO_CONTENT
        assert client.get(limited["path"]).status_code == status.HTTP_404_NOT_FOUND
        assert (
            db.query(export_models.ExportToken)
            .filter(export_models.ExportToken.export_id == db_export.id)
            .count()
            == 0
        )

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_incremental_export_by_token(
        self, client: TestClient, auth_token: auth.Token, db: Session, api_tester_user
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        feed = self._export(
            db, api_tester_user, name="incremental", format="ndjson", incremental=True
        )
        path = client.post(
            f"/exports/{feed.id}/tokens", json={"name": "siem"}, headers=headers
        ).json()["path"]
        assert client.get(path).status_code == status.HTTP_503_SERVICE_UNAVAILABLE

        feed = self._run(db, feed)
        full = client.get(path)
        assert full.status_code == status.HTTP_200_OK
        assert full.headers["x-feed-type"] == "full"
        assert sorted(_ndjson(full)) == sorted([IP_1, IP_2])
        cursor = int(full.headers["x-feed-cursor"])
        assert (
            client.get(path, params={"since": cursor}).status_code
            == status.HTTP_304_NOT_MODIFIED
        )

        _past_this_second()
        _update(IP_1, {"comment": "changed"})
        feed = self._run(db, feed)
        delta = client.get(path, params={"since": cursor})
        assert delta.status_code == status.HTTP_200_OK
        assert delta.headers["x-feed-type"] == "delta"
        assert list(_ndjson(delta)) == [IP_1]

        # A cursor older than any retained delta: start over, audited too.
        gone = client.get(path, params={"since": 1})
        assert gone.status_code == status.HTTP_410_GONE
        assert 410 in [
            a.metadata_["status"]
            for a in self._audited(db, "export.fetched")
            if a.resource_id == feed.id
        ]

    @pytest.mark.parametrize("scopes", [["exports:create"]])
    def test_minting_a_token_takes_reading_the_export(
        self, client: TestClient, auth_token: auth.Token, db: Session, api_tester_user
    ):
        # Without exports:read, a token would be a way around it.
        db_export = self._export(db, api_tester_user, name="no read")
        headers = {"Authorization": "Bearer " + auth_token}
        for response in (
            client.post(
                f"/exports/{db_export.id}/tokens", json={"name": "x"}, headers=headers
            ),
            client.get(f"/exports/{db_export.id}/tokens", headers=headers),
        ):
            assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert exports_repository.tokens_of(db, db_export) == []

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_a_token_stops_with_its_owners_access(
        self, client: TestClient, auth_token: auth.Token, db: Session, api_tester_user
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        db_export = self._run(
            db, self._export(db, api_tester_user, name="owner", format="text")
        )
        path = client.post(
            f"/exports/{db_export.id}/tokens", json={"name": "ids"}, headers=headers
        ).json()["path"]
        assert client.get(path).status_code == status.HTTP_200_OK

        # Owner disabled: refused, and back once re-enabled.
        api_tester_user.disabled = True
        db.commit()
        try:
            assert client.get(path).status_code == status.HTTP_404_NOT_FOUND
        finally:
            api_tester_user.disabled = False
            db.commit()
        assert client.get(path).status_code == status.HTTP_200_OK

        # Owner's role without exports:read.
        no_read = role_models.Role(
            id=42,
            name="export tokens no read",
            scopes=["exports:create"],
        )
        db.add(no_read)
        db.commit()
        original_role = api_tester_user.role_id
        api_tester_user.role_id = no_read.id
        db.commit()
        try:
            assert client.get(path).status_code == status.HTTP_404_NOT_FOUND
        finally:
            api_tester_user.role_id = original_role
            db.commit()
            db.delete(no_read)
            db.commit()
        assert client.get(path).status_code == status.HTTP_200_OK

        reasons = [
            a.metadata_["reason"]
            for a in self._audited(db, "export.fetch_refused")
            if a.resource_id == db_export.id
        ]
        assert sorted(reasons) == ["owner_disabled", "owner_scope"]
